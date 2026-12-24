"""HTTP and WebSocket API. Local only, one random token per session."""
from __future__ import annotations

import asyncio
import contextlib
import csv
import hmac
import io
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import Body, FastAPI, File, Form, HTTPException, Query, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from . import audio, book, caps, catalog, montage, script, subtitles, system, textproc, transfer
from .core import APP_NAME, APP_VERSION, CATEGORIES, CATEGORY_LABELS, Config, Store, log, new_id, now
from .downloads import UA, resolve_files, safe_extract
from .engine import EngineError
from .events import bus
from .studio import ACTIVE, DEFAULT_SETTINGS, Studio

COOKIE = "lavs_session"
VOICE_FIELDS = {"name", "description", "personality", "language", "languages", "accent", "engine", "model_id", "preset_speaker", "params", "lexicon",
                "presets", "tags", "category", "favorite", "archived", "seeds", "type"}
VOICE_TYPES = ("designed", "cloned", "imported", "preset")
AUDIO_EXT = {".wav", ".flac", ".mp3", ".m4a", ".ogg", ".opus", ".aac"}


class Guard:
    """Checks Host, session cookie and Origin on every HTTP and WebSocket request."""

    def __init__(self, app: Any, token: str) -> None:
        self.app, self.token = app, token

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        h = {k.decode("latin1").lower(): v.decode("latin1") for k, v in scope["headers"]}
        host = h.get("host", "")
        ok = host.rsplit(":", 1)[0] in ("127.0.0.1", "localhost")
        if ok and scope["path"] != "/auth":
            jar = SimpleCookie()
            try:
                jar.load(h.get("cookie", ""))
            except Exception:
                pass
            given = jar[COOKIE].value if COOKIE in jar else h.get("x-lavs-token", "")
            ok = hmac.compare_digest(given.encode(), self.token.encode())
            origin = h.get("origin")
            if ok and origin and (scope["type"] == "websocket" or scope["method"] not in ("GET", "HEAD")):
                ok = origin == f"http://{host}"
        if ok:
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            await receive()
            await send({"type": "websocket.close", "code": 4403})
        else:
            await JSONResponse({"detail": "Not authorised"}, 403)(scope, receive, send)


class State:
    cfg: Config
    studio: Studio | None = None
    problem: str = ""


S = State()
OPENING = threading.Lock()


def studio() -> Studio:
    if S.studio is None:
        raise HTTPException(409, "Choose a data folder first.")
    return S.studio


def fail(msg: str, code: int = 400) -> HTTPException:
    return HTTPException(code, msg)


def inside(path: str) -> Path:
    """Only files in the studio's own folders and in the folders of its projects are served."""
    p = Path(path).resolve()
    if not any(p.is_relative_to(S.cfg.dir(c).resolve()) for c in CATEGORIES if c not in ("models", "runtime")) and not (
            S.studio and any(p.is_relative_to(Path(r["folder"]).resolve()) for r in S.studio.db.all("SELECT folder FROM projects"))):
        raise fail("That file is outside the studio folders.", 403)
    if not p.is_file():
        raise fail("The audio file is missing. It may have been moved or deleted.", 404)
    return p


def gen(id_: str) -> dict[str, Any]:
    g = studio().db.one("SELECT * FROM generations WHERE id=?", (id_,))
    if not g:
        raise fail("This recording no longer exists.", 404)
    return g


def open_studio() -> None:
    """Never raises: the interface has to start in every case, so it can explain what is wrong."""
    with OPENING:
        S.problem = ""
        if S.studio is None and S.cfg.configured and Path(S.cfg.root.anchor).exists():
            try:
                S.studio = Studio(S.cfg)
            except sqlite3.DatabaseError as e:
                S.problem = f"The library database is damaged ({e}). Rename {S.cfg.root / 'studio.db'}, start again, and restore a backup in Settings."
            except (OSError, RuntimeError) as e:
                S.problem = str(e)


@asynccontextmanager
async def lifespan(_: FastAPI):
    open_studio()
    pulse = asyncio.create_task(_pulse())
    yield
    pulse.cancel()
    if S.studio:
        await run_in_threadpool(S.studio.close)
        S.studio = None


async def _pulse() -> None:
    while True:
        if bus.queues:
            try:
                bus.emit("stats", await run_in_threadpool(system.live_stats))
            except Exception:
                log.exception("status probe failed")
        await asyncio.sleep(2)


def create(token: str, frontend: Path | None) -> FastAPI:
    S.cfg = Config()
    app = FastAPI(title=APP_NAME, version=APP_VERSION, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(Guard, token=token)

    @app.exception_handler(EngineError)
    @app.exception_handler(audio.AudioError)
    @app.exception_handler(textproc.TextError)
    @app.exception_handler(ValueError)
    async def user_error(_: Any, e: Exception) -> JSONResponse:
        return JSONResponse({"detail": str(e), "kind": getattr(e, "kind", "input")}, 400)

    @app.exception_handler(KeyError)
    async def missing(_: Any, e: KeyError) -> JSONResponse:
        return JSONResponse({"detail": "This item no longer exists."}, 404)

    @app.exception_handler(Exception)
    async def crash(_: Any, e: Exception) -> JSONResponse:
        log.error("request failed: %s", e, exc_info=e)
        return JSONResponse({"detail": f"Something went wrong: {e}"}, 500)

    @app.get("/auth")
    def auth(t: str = "") -> Any:
        if not hmac.compare_digest(t.encode(), token.encode()):
            raise fail("Not authorised", 403)
        r = RedirectResponse("/", 303)
        r.set_cookie(COOKIE, token, httponly=True, samesite="strict")
        return r

    @app.websocket("/ws")
    async def ws(sock: WebSocket) -> None:
        await sock.accept()
        q = bus.attach()
        try:
            if S.studio:
                await sock.send_json({"type": "engine", "data": S.studio.engine.state})
                await sock.send_json({"type": "downloads", "data": S.studio.downloads.list()})

            async def reader() -> None:
                with contextlib.suppress(WebSocketDisconnect, RuntimeError):
                    while True:
                        await sock.receive_text()
            task = asyncio.create_task(reader())
            while not task.done():
                try:
                    await sock.send_json(await asyncio.wait_for(q.get(), 5))
                except asyncio.TimeoutError:
                    pass
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            bus.detach(q)

    # ---- setup, settings, status ----
    @app.get("/api/bootstrap")
    def bootstrap() -> Any:
        open_studio()  # a reconnected drive or a closed second copy is picked up on "Try again"
        lost = S.cfg.configured and S.studio is None
        return {"version": APP_VERSION, "configured": S.studio is not None, "root": str(S.cfg.root) if S.cfg.configured else None, "root_missing": lost and not S.problem, "problem": S.problem,
                "default_root": str(root := S.cfg.default_root()), "found_library": (root / "studio.db").is_file(), "settings": S.studio.settings() if S.studio else DEFAULT_SETTINGS, "capabilities": caps.registry(),
                "catalog": {"kinds": catalog.KINDS, "languages": catalog.QWEN_LANGUAGES, "speakers": catalog.PRESET_SPEAKERS, "qwen_params": catalog.QWEN_PARAMS,
                            "drama_params": catalog.DRAMA_PARAMS, "session_params": catalog.SESSION_PARAMS, "unavailable": catalog.UNAVAILABLE},
                "export": {"formats": audio.FORMATS, "presets": audio.PRESETS}}

    @app.post("/api/setup")
    def setup(b: dict = Body(...)) -> Any:
        if S.studio:
            raise fail("The data folder is already set. Use the storage page to move folders.")
        root = Path(str(b.get("root", "")).strip())
        if not root.is_absolute():
            raise fail("Choose a full folder path, including the drive.")
        try:
            S.cfg.set_root(root)
        except OSError as e:
            raise fail(f"This folder cannot be written to: {e}")
        open_studio()
        if S.problem:
            raise fail(S.problem)
        return {"ok": True}

    @app.get("/api/hardware")
    def hw() -> Any:
        return system.hardware()

    @app.put("/api/settings")
    def put_settings(b: dict = Body(...)) -> Any:
        for k, v in b.items():
            if not re.fullmatch(r"[a-z_.0-9]{1,60}", k):
                raise fail("Unknown setting.")
            studio().db.set_setting(k, v)
        return studio().settings()

    # ---- models ----
    @app.get("/api/models")
    def models() -> Any:
        s = studio()
        comps = [{**c, "size": catalog.size_of(c), "files": [f["name"] for f in c["files"]],
                  "default_folder": str(s.cfg.dir("models" if c["group"] in ("model", "stt-model") else "runtime") / c["folder"])} for c in catalog.COMPONENTS]
        inst, active = s.installs(), {k: (s.active(k) or {}).get("id") for k in ("engine", "ffmpeg", "whisper", *catalog.KINDS)}
        if not active["engine"]:  # the recommended engine depends on the graphics card
            nvidia = bool(system.gpus())
            for c in comps:
                if c["group"] == "engine":
                    c["recommended"] = (c["id"] == "engine-cuda") == nvidia
        return {"components": comps, "installs": inst, "active": active,
                "stt_ready": bool(s.stt()["runtime"]), "scan_folders": s.setting("scan_folders"), "scanning": s.scanning, "downloads": s.downloads.list()}

    @app.get("/api/environments")
    def envs() -> Any:
        return {"python": system.python_environments(), "variables": {k: os.environ[k] for k in ("HF_HOME", "HF_HUB_CACHE", "CUDA_PATH", "CONDA_PREFIX") if os.environ.get(k)}}

    @app.post("/api/models/scan")
    def scan(b: dict = Body({})) -> Any:
        s, extra = studio(), []
        if b.get("folder"):
            p = Path(b["folder"])
            if not p.is_dir():
                raise fail("That folder does not exist.")
            if p.parent == p:
                raise fail("Choose a folder, not a whole drive.")
            extra = [(p, 6)]
            if b.get("remember", True):
                s.db.set_setting("scan_folders", sorted({*s.setting("scan_folders"), str(p)}))
        found = s.scan(extra, only_extra=bool(extra))
        return {"found": found}

    @app.post("/api/models/add")
    def add_model(b: dict = Body(...)) -> Any:
        p = Path(b["path"])
        if p.is_dir():
            e = next((x for x in (system.inspect_checkpoint(p), system.inspect_whisper(p)) if x), None)
            for n, f in (("audiocpp_server.exe", system.inspect_engine), ("ffmpeg.exe", system.inspect_ffmpeg)):
                if not e and (p / n).exists():
                    e = f(p / n)
        elif p.is_file():
            n = p.name.lower()
            e = system.inspect_engine(p) if n == "audiocpp_server.exe" else system.inspect_ffmpeg(p) if n == "ffmpeg.exe" else system.inspect_gguf(p) if n.endswith(".gguf") else None
        else:
            raise fail("That path does not exist.")
        if not e:
            raise fail("Nothing this app can use was found there. It accepts audio.cpp, FFmpeg, Qwen3-TTS and Drama 3 files.")
        r = studio().register(e)
        studio().apply_ffmpeg()
        bus.emit("models", None)
        return r

    @app.post("/api/models/{id_}/activate")
    def activate(id_: str) -> Any:
        s = studio()
        r = s.install(id_)
        if r["status"] not in ("ready", "unverified"):
            raise fail("This item is not usable, so it cannot be selected.")
        s.db.set_setting(f"active.{r['component']}", id_)
        s.apply_ffmpeg()
        bus.emit("models", None)
        return {"ok": True}

    @app.post("/api/models/{id_}/test")
    def loadtest(id_: str, b: dict = Body({})) -> Any:
        r = studio().install(id_)
        if r["component"] not in catalog.KINDS:
            e = (system.inspect_engine if r["component"] == "engine" else system.inspect_ffmpeg if r["component"] == "ffmpeg" else lambda p: system.inspect_whisper(p.parent if p.is_file() else p))(Path(r["path"]))
            return studio().register(e or {**r, "status": "failed", "detail": {**r["detail"], "message": "The files are no longer complete."}})
        if r["status"] == "incompatible":
            raise fail(r["detail"]["message"])
        return studio().enqueue("loadtest", {"install_id": id_, **b}, f"Load test: {r['detail'].get('name')}")

    @app.post("/api/models/{id_}/verify")
    async def verify(id_: str) -> Any:
        r = studio().install(id_)
        comp = catalog.BY_ID.get(r["detail"].get("package") or "")
        if not comp or not Path(r["path"]).is_file():
            raise fail("No published checksum is known for this item.")

        def digest() -> str:
            import hashlib
            with open(r["path"], "rb") as f:
                return hashlib.file_digest(f, "sha256").hexdigest()
        ok = await run_in_threadpool(digest) == comp["files"][0]["sha256"]
        return {"ok": ok, "message": "The checksum matches the published file." if ok else "The checksum differs from the published file. It may be damaged or another revision."}

    @app.delete("/api/models/{id_}")
    def forget(id_: str, delete_files: bool = False) -> Any:
        s = studio()
        r = s.install(id_)
        if delete_files:
            p = Path(r["path"])
            if not r["managed"] or r["component"] not in catalog.KINDS or not p.is_file() or not p.resolve().is_relative_to(s.cfg.dir("models").resolve()):
                raise fail("Only model files downloaded by this app can be deleted here.")
            s.engine.stop()
            p.unlink()
        s.db.run("DELETE FROM installs WHERE id=?", (id_,))
        s.apply_ffmpeg()
        bus.emit("models", None)
        return {"ok": True}

    @app.post("/api/engine/unload")
    def unload() -> Any:
        s = studio()
        if s.current:
            raise fail("A job is running. Cancel it first.")
        s.engine.stop()
        return {"ok": True}

    @app.post("/api/downloads/plan")
    def plan(b: dict = Body(...)) -> Any:
        c = catalog.BY_ID[b["component"]]
        s = studio()
        folder = Path(b.get("folder") or s.cfg.dir("models" if c["group"] in ("model", "stt-model") else "runtime") / c["folder"])
        if not folder.is_absolute():
            raise fail("Choose a full folder path, including the drive.")
        try:
            files = resolve_files(c)
        except OSError as e:
            raise fail(f"The file list could not be read. Check the internet connection. ({e})")
        total = sum(f["size"] for f in files) or c.get("approx_size", 0)
        anchor = next((p for p in (folder, *folder.parents) if p.exists()), None)
        if anchor is None:
            raise fail("That drive does not exist.")
        return {"component": c["id"], "label": c["label"], "repo": c["repo"], "license": c["license"], "folder": str(folder), "total": total, "approximate": bool(c.get("approx_size")),
                "disk_needed": int(total * (2.4 if any(f.get("unzip") for f in files) else 1.02)), "free": shutil.disk_usage(anchor).free,
                "present": sum(p.stat().st_size for f in files for p in (folder / f["name"], folder / (f["name"] + ".part")) if p.is_file()),
                "files": [{"name": f["name"], "size": f["size"], "url": f["url"], "sha256": f.get("sha256")} for f in files], "pip": c.get("pip")}

    @app.post("/api/downloads")
    def download(b: dict = Body(...)) -> Any:
        if b.get("consent") is not True:
            raise fail("The download needs your confirmation first.")
        if b["component"] not in catalog.BY_ID:
            raise fail("Unknown component.")
        return studio().downloads.start(b["component"], Path(b["folder"]))

    @app.post("/api/downloads/{id_}/{action}")
    def dl_control(id_: str, action: str) -> Any:
        return studio().downloads.control(id_, action)

    # ---- voices ----
    @app.get("/api/voices")
    def voices() -> Any:
        s = studio()
        rows, refs = s.db.all("SELECT * FROM voices ORDER BY favorite DESC, updated DESC"), s.db.all("SELECT * FROM voice_refs ORDER BY is_master DESC, created")
        for v in rows:
            v["refs"] = [{**r, "path": str(s.ref_path(r))} for r in refs if r["voice_id"] == v["id"]]
        return rows

    def clean_voice(b: dict[str, Any]) -> dict[str, Any]:
        v = {k: b[k] for k in VOICE_FIELDS if k in b}
        if "name" in v:
            v["name"] = str(v["name"]).strip()[:120]
            if not v["name"]:
                raise fail("Give the voice a name.")
        if "type" in v and v["type"] not in VOICE_TYPES:
            raise fail("Unknown voice type.")
        return v

    @app.post("/api/voices")
    def create_voice(b: dict = Body(...)) -> Any:
        """Body: voice fields plus an optional source ({generation_id} or {upload, transcript})."""
        s, id_ = studio(), new_id()
        v = clean_voice({"type": "designed", **b})
        src = b.get("source") or {}
        g = gen(src["generation_id"]) if src.get("generation_id") else None
        prov = {"app": APP_VERSION, "created": now()}
        if g:
            prov |= {"generation": g["id"], "engine": g["engine"], "model": g["model_file"], "seed": g["seed"], "description": g["params"].get("description", "")}
        elif src.get("upload"):
            prov |= {"source_file": src.get("filename", ""), "consent": bool(b.get("consent"))}
            if not b.get("consent"):
                raise fail("Confirm that you have the right to use this voice.")
        s.db.insert("voices", {"id": id_, "language": "auto", **v, "provenance": prov, "created": now(), "updated": now()})
        try:
            if g:
                s.add_ref(id_, inside(g["file"]), transcript=textproc.spoken(g["clean_text"]), language=g["params"].get("language"), seed=g["seed"], params=g["params"].get("params"),
                          model=g["model_file"], description=g["params"].get("description", ""))
            elif src.get("upload"):
                s.add_ref(id_, inside(src["upload"]), transcript=src.get("transcript", ""), language=v.get("language"))
        except Exception:
            s.db.run("DELETE FROM voices WHERE id=?", (id_,))
            shutil.rmtree(s.voice_dir(id_), ignore_errors=True)
            raise
        bus.emit("voices", None)
        return s.voice(id_)

    @app.patch("/api/voices/{id_}")
    def edit_voice(id_: str, b: dict = Body(...)) -> Any:
        s = studio()
        s.voice(id_)
        v = clean_voice(b)
        if set(v) - {"favorite", "seeds"}:
            s.snapshot(id_)
        s.db.update("voices", id_, {**v, "updated": now()})
        bus.emit("voices", None)
        return s.voice(id_)

    @app.delete("/api/voices/{id_}")
    def delete_voice(id_: str) -> Any:
        s = studio()
        s.voice(id_)
        s.db.run("DELETE FROM voices WHERE id=?", (id_,))
        shutil.rmtree(s.voice_dir(id_), ignore_errors=True)
        bus.emit("voices", None)
        return {"ok": True}

    @app.post("/api/voices/{id_}/duplicate")
    def duplicate(id_: str) -> Any:
        s = studio()
        v, nid = s.voice(id_), new_id()
        refs = v.pop("refs")
        if s.voice_dir(id_).exists():
            shutil.copytree(s.voice_dir(id_), s.voice_dir(nid))
        s.db.insert("voices", {**v, "id": nid, "name": f"{v['name']} (copy)", "favorite": 0, "archived": int(v["archived"]), "created": now(), "updated": now()})
        for r in refs:
            s.db.insert("voice_refs", {**r, "id": new_id(), "voice_id": nid, "is_master": int(r["is_master"])})
        bus.emit("voices", None)
        return s.voice(nid)

    @app.get("/api/voices/{id_}/versions")
    def versions(id_: str) -> Any:
        return studio().db.all("SELECT * FROM voice_versions WHERE voice_id=? ORDER BY created DESC", (id_,))

    @app.post("/api/voices/{id_}/versions/{vid}/restore")
    def restore_version(id_: str, vid: str) -> Any:
        s = studio()
        r = s.db.one("SELECT * FROM voice_versions WHERE id=? AND voice_id=?", (vid, id_))
        if not r:
            raise KeyError(vid)
        s.snapshot(id_)
        s.db.update("voices", id_, {**{k: (int(v) if isinstance(v, bool) else v) for k, v in r["snapshot"].items() if k in VOICE_FIELDS}, "updated": now()})
        bus.emit("voices", None)
        return s.voice(id_)

    @app.post("/api/voices/{id_}/avatar")
    async def avatar(id_: str, file: UploadFile = File(...)) -> Any:
        s = studio()
        s.voice(id_)
        raw = await file.read(6_000_000)
        ext = ".png" if raw[:8] == b"\x89PNG\r\n\x1a\n" else ".jpg" if raw[:3] == b"\xff\xd8\xff" else ".webp" if raw[8:12] == b"WEBP" else None
        if not ext or len(raw) >= 6_000_000:
            raise fail("Use a PNG, JPEG or WebP image under 6 MB.")
        d = s.voice_dir(id_)
        d.mkdir(parents=True, exist_ok=True)
        for old in d.glob("avatar-*"):
            old.unlink()
        name = f"avatar-{new_id()[:6]}{ext}"
        (d / name).write_bytes(raw)
        s.db.update("voices", id_, {"avatar": name, "updated": now()})
        bus.emit("voices", None)
        return s.voice(id_)

    @app.get("/api/voices/{id_}/avatar")
    def get_avatar(id_: str) -> Any:
        v = studio().voice(id_)
        if not v["avatar"]:
            raise fail("No avatar", 404)
        return FileResponse(inside(str(studio().voice_dir(id_) / v["avatar"])))

    @app.post("/api/voices/{id_}/refs")
    def add_ref(id_: str, b: dict = Body(...)) -> Any:
        s = studio()
        v = s.voice(id_)
        meta = {k: b.get(k) for k in ("language", "style", "notes")}
        kind = "expressive" if b.get("kind") == "expressive" else "clean"
        if b.get("generation_id"):
            g = gen(b["generation_id"])
            if g["voice_id"] and g["voice_id"] != id_:
                raise fail(f"This recording belongs to “{g['voice_name']}”. References from different speakers are never mixed.")
            if g["kind"] == "design" and v["refs"] and not b.get("confirm_identity"):
                raise fail("A separately designed recording may have a different speaker identity. Confirm that you want to add it.")
            if g["kind"] == "dialogue":
                raise fail("A dialogue contains several speakers, so it cannot be a reference.")
            r = s.add_ref(id_, inside(g["file"]), transcript=b.get("transcript") or textproc.spoken(g["clean_text"]), kind=kind, seed=g["seed"], params=g["params"].get("params"),
                          model=g["model_file"], description=v["description"], **{**meta, "style": meta["style"] or g["params"].get("style"), "language": meta["language"] or g["params"].get("language")})
        else:
            r = s.add_ref(id_, inside(b["upload"]), transcript=b.get("transcript", ""), kind=kind, **meta)
        bus.emit("voices", None)
        return r

    @app.patch("/api/refs/{id_}")
    def edit_ref(id_: str, b: dict = Body(...)) -> Any:
        s = studio()
        r = s.db.one("SELECT * FROM voice_refs WHERE id=?", (id_,))
        if not r:
            raise KeyError(id_)
        v = {k: b[k] for k in ("transcript", "language", "style", "notes", "kind") if k in b}
        with s.db.tx():
            if b.get("is_master"):
                if v.get("kind", r["kind"]) != "clean":
                    raise fail("The master reference must be a clean recording.")
                s.db.run("UPDATE voice_refs SET is_master=0 WHERE voice_id=?", (r["voice_id"],))
                v["is_master"] = 1
            elif v.get("kind") == "expressive":
                v["is_master"] = 0
            s.db.update("voice_refs", id_, v)
        bus.emit("voices", None)
        return s.voice(r["voice_id"])

    @app.delete("/api/refs/{id_}")
    def delete_ref(id_: str) -> Any:
        s = studio()
        r = s.db.one("SELECT * FROM voice_refs WHERE id=?", (id_,))
        if not r:
            raise KeyError(id_)
        s.db.run("DELETE FROM voice_refs WHERE id=?", (id_,))
        s.ref_path(r).unlink(missing_ok=True)
        if r["is_master"]:
            nxt = s.db.one("SELECT id FROM voice_refs WHERE voice_id=? AND kind='clean' ORDER BY created LIMIT 1", (r["voice_id"],))
            if nxt:
                s.db.update("voice_refs", nxt["id"], {"is_master": 1})
        bus.emit("voices", None)
        return {"ok": True}

    @app.post("/api/voices/{id_}/pack")
    def export_pack(id_: str, b: dict = Body(...)) -> Any:
        s = studio()
        v = s.voice(id_)
        target = audio.unique(Path(b.get("folder") or s.cfg.dir("exports")) / f"{audio.safe_name(v['name'], 'voice')}.voicepack.zip")
        target.parent.mkdir(parents=True, exist_ok=True)
        man = {"format": "lavs-voice-pack", "version": 1, "exported": now(), "app": APP_VERSION, "voice": {k: v[k] for k in (*sorted(VOICE_FIELDS), "avatar", "provenance", "created")},
               "refs": [{k: r[k] for k in r if k not in ("id", "voice_id")} for r in v["refs"]]}
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("manifest.json", json.dumps(man, ensure_ascii=False, indent=2))
            for r in v["refs"]:
                z.write(s.ref_path(r), f"references/{r['file']}")
            if v["avatar"] and (s.voice_dir(id_) / v["avatar"]).exists():
                z.write(s.voice_dir(id_) / v["avatar"], f"avatar/{v['avatar']}")
        return {"file": str(target), "size": target.stat().st_size}

    @app.post("/api/voices/import")
    def import_pack(b: dict = Body(...)) -> Any:
        s, id_ = studio(), new_id()
        src = inside(b["upload"])
        with tempfile.TemporaryDirectory(dir=s.cfg.dir("cache")) as tmp:
            try:
                with zipfile.ZipFile(src) as z:
                    if len(z.infolist()) > 500 or sum(i.file_size for i in z.infolist()) > 2_000_000_000:
                        raise fail("This voice pack is unreasonably large.")
                safe_extract(src, Path(tmp), lambda: None)
                man = json.loads((Path(tmp) / "manifest.json").read_text("utf-8"))
                if man["format"] != "lavs-voice-pack" or man["version"] != 1:
                    raise KeyError
                v = clean_voice(man["voice"])
                refs = man["refs"]
            except (zipfile.BadZipFile, OSError, KeyError, TypeError, json.JSONDecodeError):
                raise fail("This is not a voice pack made by this app.")
            prov = {**(man["voice"].get("provenance") or {}), "imported": now()}
            s.db.insert("voices", {**{k: (int(x) if isinstance(x, bool) else x) for k, x in v.items()}, "id": id_, "provenance": prov, "created": now(), "updated": now()})
            try:
                for r in refs:
                    f = (Path(tmp) / "references" / Path(str(r["file"])).name)
                    row = s.add_ref(id_, f, transcript=r.get("transcript", ""), kind="expressive" if r.get("kind") == "expressive" else "clean",
                                    **{k: r.get(k) for k in ("language", "style", "seed", "params", "model", "description", "notes")})
                    if r.get("is_master"):
                        s.db.run("UPDATE voice_refs SET is_master=(id=?) WHERE voice_id=?", (row["id"], id_))
                av = Path(tmp) / "avatar" / Path(str(man["voice"].get("avatar") or "none")).name
                if av.is_file() and av.suffix in (".png", ".jpg", ".webp"):
                    s.voice_dir(id_).mkdir(parents=True, exist_ok=True)
                    shutil.copy(av, s.voice_dir(id_) / av.name)
                    s.db.update("voices", id_, {"avatar": av.name})
            except Exception:
                s.db.run("DELETE FROM voices WHERE id=?", (id_,))
                shutil.rmtree(s.voice_dir(id_), ignore_errors=True)
                raise
        bus.emit("voices", None)
        return s.voice(id_)

    # ---- uploads and media ----
    @app.post("/api/upload")
    async def upload(file: UploadFile = File(...), purpose: str = Form("audio")) -> Any:
        name = Path(file.filename or "file").name
        ext = Path(name).suffix.lower()
        if purpose == "audio" and ext not in AUDIO_EXT:
            raise fail("Use a WAV, FLAC, MP3, M4A or OGG file.")
        if purpose == "pack" and ext != ".zip":
            raise fail("Voice packs are .zip files.")
        d = studio().cfg.dir("cache") / "uploads"
        d.mkdir(parents=True, exist_ok=True)
        p, size = d / f"{new_id()}{ext}", 0
        with open(p, "wb") as out:
            while chunk := await file.read(1 << 20):
                size += len(chunk)
                if size > 2_000_000_000:
                    break
                out.write(chunk)
        if size > 2_000_000_000 or not size:
            p.unlink()
            raise fail("The file is empty or larger than 2 GB.")
        info: dict[str, Any] = {}
        if purpose == "audio":
            try:
                info = await run_in_threadpool(audio.ffprobe, p)
            except audio.AudioError:
                p.unlink(missing_ok=True)
                raise
        return {"path": str(p), "name": name, "size": size, **info}

    @app.post("/api/transcribe")
    def transcribe(b: dict = Body(...)) -> Any:
        return studio().transcribe(inside(b["path"]), b.get("language", "auto"))

    @app.get("/api/media")
    def media(path: str = Query(...)) -> Any:
        return FileResponse(inside(path), headers={"Cache-Control": "no-cache"})

    @app.get("/api/peaks")
    def peaks(path: str = Query(...)) -> Any:
        return audio.peaks(inside(path), studio().cfg.dir("cache"))

    @app.get("/api/specs")
    def specs(path: str = Query(...)) -> Any:
        return audio.describe(inside(path))

    # ---- script preview ----
    @app.post("/api/preview")
    def preview(b: dict = Body(...)) -> Any:
        s = studio()
        if b.get("mode") == "design":
            built = textproc.build(b.get("text") or "", engine="qwen", limit=8000, raw=bool(b.get("raw")))
            return {**built, "instruct": "\n".join(x for x in ((b.get("description") or "").strip(), (b.get("performance") or "").strip()) if x)}
        if b.get("mode") == "native":
            text, _, cast, notes = s.native_scene(b, [x for x in b["lines"] if (x.get("text") or "").strip() and x.get("voice_id")])
            return {"text": text, "cast": cast, "warnings": notes}
        return s.tts_plan(b)

    @app.get("/api/estimate")
    def estimate(seconds: float, language: str = "en", rate: float = 1.0) -> Any:
        return {"characters": textproc.text_length_for(seconds, language, rate)}

    # ---- jobs ----
    JOB_TYPES = {"design", "tts", "dialogue", "segment", "reference", "script"}

    @app.get("/api/jobs")
    def jobs(limit: int = 300) -> Any:
        s = studio()
        rows = s.db.all(f"SELECT * FROM jobs WHERE status IN ('pending',{','.join('?' * len(ACTIVE))}) ORDER BY batch, position", ACTIVE)
        rows += s.db.all("SELECT * FROM jobs WHERE status IN ('completed','failed','cancelled') ORDER BY finished DESC LIMIT ?", (limit,))
        return {"jobs": rows, "paused": s.setting("queue_paused"), "current": s.current, "stop_after": s.stop_after}

    def add_job(b: dict[str, Any], batch: bool) -> dict[str, Any]:
        t, p = b.get("type"), b.get("payload")
        if t not in JOB_TYPES or not isinstance(p, dict):
            raise fail("Unknown job type.")
        if t == "tts":
            studio().tts_plan(p)
        if t == "script":
            studio().script_lines(str(p.get("script_id")))
        title = b.get("title") or re.sub(r"\s+", " ", str(p.get("text") or p.get("description") or p.get("name") or t))[:90]
        return studio().enqueue(t, p, title, batch)

    @app.post("/api/jobs")
    def create_job(b: dict = Body(...)) -> Any:
        return add_job(b, bool(b.get("batch")))

    @app.post("/api/jobs/batch")
    def create_batch(b: dict = Body(...)) -> Any:
        made, errors = [], []
        for i, j in enumerate(b.get("jobs", [])[:5000]):
            try:
                made.append(add_job(j, True)["id"])
            except (ValueError, EngineError, HTTPException, KeyError) as e:
                errors.append({"index": i, "error": getattr(e, "detail", None) or str(e)})
        return {"created": made, "errors": errors}

    @app.post("/api/jobs/parse")
    async def parse(file: UploadFile = File(...)) -> Any:
        """Reads TXT, CSV or JSON task lists for review. Nothing is queued yet."""
        raw = (await file.read(20_000_000)).decode("utf-8-sig", "replace")
        ext = Path(file.filename or "").suffix.lower()
        if ext == ".txt":
            rows = [{"text": x.strip()} for x in (re.split(r"\n\s*\n", raw) if re.search(r"\n\s*\n", raw) else raw.splitlines()) if x.strip()]
        elif ext == ".csv":
            try:
                dialect = csv.Sniffer().sniff(raw[:4000], ",;\t|")
            except csv.Error:
                dialect = csv.excel
            rows = [{(k or "").strip().lower(): (v or "").strip() for k, v in r.items() if isinstance(v, str)} for r in csv.DictReader(io.StringIO(raw), dialect=dialect)]
        elif ext == ".json":
            try:
                data = json.loads(raw)
            except json.JSONDecodeError as e:
                raise fail(f"The JSON file could not be read: {e}")
            rows = data if isinstance(data, list) else data.get("tasks", [])
            rows = [{"text": r} if isinstance(r, str) else r for r in rows if isinstance(r, (str, dict))]
        else:
            raise fail("Use a TXT, CSV or JSON file.")
        names = {v["name"].lower(): v["id"] for v in studio().db.all("SELECT id,name FROM voices WHERE archived=0")}
        out = []
        for r in rows:
            if str(r.get("text", "")).strip():
                v = str(r.get("voice", "")).strip()
                out.append({"text": str(r["text"]).strip(), "voice": v, "voice_id": names.get(v.lower()), "engine": r.get("engine", ""), "language": r.get("language") or "auto",
                            "instruct": r.get("instruct", ""), "seed": int(r["seed"]) if str(r.get("seed", "")).isdigit() else None,
                            "candidates": int(r["candidates"]) if str(r.get("candidates", "")).isdigit() else 1})
        if not out:
            raise fail("No tasks were found. A CSV file needs a “text” column.")
        return {"tasks": out}

    @app.post("/api/jobs/clear")
    def clear_jobs() -> Any:
        studio().db.run("DELETE FROM jobs WHERE status IN ('completed','cancelled')")
        bus.emit("queue", {})
        return {"ok": True}

    @app.post("/api/jobs/order")
    def order(b: dict = Body(...)) -> Any:
        s = studio()
        with s.db.tx():
            for i, id_ in enumerate(b["ids"]):
                s.db.run("UPDATE jobs SET position=? WHERE id=? AND status='pending'", (i + 1, id_))
        bus.emit("queue", {})
        return {"ok": True}

    @app.post("/api/queue")
    def queue(b: dict = Body(...)) -> Any:
        s = studio()
        if "paused" in b:
            s.db.set_setting("queue_paused", bool(b["paused"]))
            s.stop_after = False
        if b.get("stop_after"):
            if s.current:
                s.stop_after = True
            else:
                s.db.set_setting("queue_paused", True)
        s.wake.set()
        bus.emit("queue", {})
        return {"paused": s.setting("queue_paused"), "stop_after": s.stop_after}

    @app.post("/api/jobs/{id_}/cancel")
    def cancel_job(id_: str) -> Any:
        studio().cancel(id_)
        return {"ok": True}

    @app.post("/api/jobs/{id_}/retry")
    def retry(id_: str, b: dict = Body({})) -> Any:
        s = studio()
        j = s.job(id_)
        if j["status"] not in ("failed", "cancelled"):
            raise fail("Only failed or cancelled jobs can be retried.")
        n = s.enqueue(j["type"], {**j["payload"], **{k: True for k in ("reduced", "force") if b.get(k)}}, j["title"], j["batch"])
        s.db.run("DELETE FROM jobs WHERE id=?", (id_,))
        bus.emit("queue", {})
        return n

    @app.delete("/api/jobs/{id_}")
    def remove_job(id_: str) -> Any:
        s = studio()
        if s.job(id_)["status"] in ACTIVE:
            raise fail("Cancel the running job first.")
        s.db.run("DELETE FROM jobs WHERE id=?", (id_,))
        bus.emit("queue", {})
        return {"ok": True}

    # ---- history ----
    @app.get("/api/generations")
    def generations(q: str = "", kind: str = "", voice: str = "", project: str = "", engine: str = "", favorite: bool = False, ids: str = "", limit: int = 100, offset: int = 0) -> Any:
        w, a = ["1=1"], []
        for cond, val in (("kind=?", kind), ("voice_id=?", voice), ("project_id=?", project), ("instr(engine,?)", engine)):
            if val:
                w.append(cond)
                a.append(val)
        if favorite:
            w.append("favorite=1")
        if not (kind or ids or favorite or q or project):
            w.append("kind!='line'")  # hundreds of script lines would bury everything else
        if ids:
            lst = ids.split(",")[:500]
            w.append(f"id IN ({','.join('?' * len(lst))})")
            a += lst
        if q:
            w.append("(clean_text LIKE ? ESCAPE '!' OR voice_name LIKE ? ESCAPE '!' OR params LIKE ? ESCAPE '!')")
            like = "%" + re.sub(r"([!%_])", r"!\1", q) + "%"
            a += [like] * 3
        sql = " FROM generations WHERE " + " AND ".join(w)
        db = studio().db
        rows = db.all("SELECT *" + sql + " ORDER BY created DESC, rowid DESC LIMIT ? OFFSET ?", [*a, min(limit, 500), offset])
        for r in rows:
            r["missing"] = not (r["file"] and os.path.exists(r["file"]))
        return {"items": rows, "total": db.one("SELECT COUNT(*) n" + sql, a)["n"]}

    @app.patch("/api/generations/{id_}")
    def edit_generation(id_: str, b: dict = Body(...)) -> Any:
        gen(id_)
        studio().db.update("generations", id_, {k: b[k] for k in ("favorite", "notes", "project_id") if k in b})
        return gen(id_)

    @app.delete("/api/generations/{id_}")
    def delete_generation(id_: str) -> Any:
        g = gen(id_)
        files = {g["file"], *(t["file"] for s in g["segments"] for t in s.get("takes", []))}
        for f in files:
            if f:
                try:
                    inside(f).unlink()
                except HTTPException:
                    pass
        studio().db.run("DELETE FROM generations WHERE id=?", (id_,))
        return {"ok": True}

    @app.post("/api/generations/{id_}/take")
    def use_take(id_: str, b: dict = Body(...)) -> Any:
        g = gen(id_)
        r = g["segments"][int(b["index"])]
        t = r["takes"][int(b["take"])]
        inside(t["file"])
        old = r["text"]
        r |= {"file": t["file"], "seed": t["seed"], "duration": t["duration"], "text": t.get("text") or old}
        studio()._retext(g, g["segments"], int(b["index"]), old)
        return studio().rejoin(g, g["segments"])

    @app.post("/api/generations/{id_}/timing")
    def timing(id_: str, b: dict = Body(...)) -> Any:
        """Change pauses between parts without generating anything again."""
        g = gen(id_)
        if not g["segments"]:
            raise fail("This recording was made in one piece, so its timing is fixed.")
        for i, v in (b.get("pauses") or {}).items():
            for k in ("pause_before", "pause_after"):
                if k in v:
                    g["segments"][int(i)][k] = max(0.0, min(60000.0, float(v[k])))
        return studio().rejoin(g, g["segments"])

    # ---- export ----
    def out_name(template: str, g: dict[str, Any], i: int) -> str:
        t = time.localtime(g["created"])
        text = " ".join(textproc.spoken(g["clean_text"]).split()[:6])
        vals = {"voice": g["voice_name"] or g["kind"], "date": time.strftime("%Y-%m-%d", t), "time": time.strftime("%H-%M-%S", t), "engine": g["engine"] or "", "seed": str(g["seed"] or ""),
                "text": text, "index": f"{i + 1:03d}", "kind": g["kind"]}
        return audio.safe_name(re.sub(r"\{(\w+)\}", lambda m: vals.get(m.group(1), ""), template or "{voice} {date} {time}"))

    @app.post("/api/export")
    def export(b: dict = Body(...)) -> Any:
        """Body: generation_ids or a rendered path, options, optional folder, name and subtitles."""
        s = studio()
        o = b.get("options") or {}
        folder = Path(b.get("folder") or s.cfg.dir("exports"))
        if not folder.is_absolute():
            raise fail("Choose a full folder path.")
        gens = [gen(i) for i in b.get("generation_ids") or []]
        items = [(inside(g["file"]), out_name(o.get("template", ""), g, n)) for n, g in enumerate(gens)]
        if b.get("path"):
            items.append((inside(b["path"]), audio.safe_name(b.get("name") or "edited audio")))
        if not items:
            raise fail("Nothing was selected for export.")
        ext = audio.FORMATS.get(o.get("format", "wav"), {"ext": "wav"})["ext"]
        files: list[Any] = [audio.export(src, audio.unique(folder / f"{audio.safe_name(b['name']) if b.get('name') and len(items) == 1 else name}.{ext}"), o) for src, name in items]
        if b.get("subtitles"):
            files += [p for f, g, (src, _) in zip(files[:], gens, items) for p in subtitles.save(audio.unique(Path(f["file"]).with_suffix(".srt")), subtitles.of_recording(g, src))]
        return {"files": files}

    @app.post("/api/generations/{id_}/export-dialogue")
    def export_dialogue(id_: str, b: dict = Body(...)) -> Any:
        s, g = studio(), gen(id_)
        o, rows = b.get("options") or {"format": "wav"}, g["segments"]
        folder = audio.unique(Path(b.get("folder") or s.cfg.dir("exports")) / audio.safe_name(b.get("name") or f"Dialogue {time.strftime('%Y-%m-%d %H-%M', time.localtime(g['created']))}"))
        ext = audio.FORMATS[o.get("format", "wav")]["ext"]
        made = [audio.export(inside(g["file"]), folder / f"Full dialogue.{ext}", o)["file"]]
        (folder / "Transcript.txt").write_text(g["clean_text"] + "\n", "utf-8")
        made.append(str(folder / "Transcript.txt"))
        if rows:
            made += subtitles.save(folder / "Subtitles.srt", subtitles.of_recording(g, inside(g["file"])), names=True)
            mark = [{"line": i + 1, "speaker": r["voice_name"], "text": r["clean"], "start": r["start"], "end": r["end"], "seed": r["seed"]} for i, r in enumerate(rows)]
            (folder / "Timing.json").write_text(json.dumps({"duration": g["duration"], "lines": mark}, ensure_ascii=False, indent=2), "utf-8")
            made.append(str(folder / "Timing.json"))
            if b.get("lines", True):
                for i, r in enumerate(rows):
                    made.append(audio.export(inside(r["file"]), folder / "Lines" / f"{i + 1:03d} {audio.safe_name(r['voice_name'])}.{ext}", o)["file"])
            if b.get("stems", True):
                import numpy as np
                full, sr = audio.load(inside(g["file"]))
                for vid in dict.fromkeys(r["voice_id"] for r in rows):
                    stem = np.zeros((len(full), 1), np.float32)
                    for r in (x for x in rows if x["voice_id"] == vid):
                        d, dsr = audio.load(inside(r["file"]))
                        d, at = audio.resample(d.mean(axis=1, keepdims=True), dsr, sr), round(r["start"] * sr)
                        d = d[:max(0, len(stem) - at)]
                        stem[at:at + len(d)] += d
                    name = next(r["voice_name"] for r in rows if r["voice_id"] == vid)
                    tmp = s.cfg.dir("cache") / f"stem-{new_id()}.wav"
                    try:
                        audio.save(tmp, stem, sr, "FLOAT")
                        # Per-stem loudness changes would break the mix, so stems keep their original level.
                        made.append(audio.export(tmp, audio.unique(folder / "Stems" / f"{audio.safe_name(name)}.{ext}"), {k: v for k, v in o.items() if k not in ("lufs", "peak_db")})["file"])
                    finally:
                        tmp.unlink(missing_ok=True)
        return {"folder": str(folder), "files": made, "separate": bool(rows)}

    # ---- scripts ----
    @app.post("/api/script/parse")
    async def parse_script(file: UploadFile = File(...), options: str = Form("{}")) -> Any:
        """Reads a script for review. Nothing is saved or recorded yet."""
        o = json.loads(options)
        raw = await file.read(50_000_001)
        if len(raw) > 50_000_000:
            raise fail("This file is too large to read.")
        return await run_in_threadpool(script.parse, raw, Path(file.filename or "").name, o.get("columns"), str(o.get("sheet") or ""), max(1.0, min(240.0, float(o.get("fps") or 25))))

    @app.get("/api/script/{id_}/recordings")
    def script_recordings(id_: str) -> Any:
        rows = studio().db.all("SELECT * FROM generations WHERE group_id=? AND kind='line' ORDER BY created, rowid", (id_,))
        for r in rows:
            r["missing"] = not (r["file"] and os.path.exists(r["file"]))
        return rows

    @app.post("/api/script/{id_}/fit")
    def fit_script(id_: str) -> Any:
        """Fits finished recordings to the lengths that the script asks for now."""
        return {"count": len(studio().fit_script(id_))}

    @app.post("/api/script/export")
    def export_script(b: dict = Body(...)) -> Any:
        """Body: items (recording id, file name, character, text, start), options, and optionally one joined file, with or without the times and subtitles."""
        s, o, items = studio(), b.get("options") or {"format": "wav"}, b.get("items") or []
        if not items:
            raise fail("Nothing was selected for export.")
        base = Path(b.get("folder") or s.cfg.dir("exports"))
        if not base.is_absolute():
            raise fail("Choose a full folder path.")
        folder, ext, used, work = audio.unique(base / audio.safe_name(b.get("name") or "Script")), audio.FORMATS[o.get("format", "wav")]["ext"], set(), []
        for x in items:
            sub = audio.safe_name(x.get("who") or "-") if b.get("by_character") else ""
            name = n = re.sub(r"(?i)\.(wav|mp3|ogg|flac|m4a|opus)$", "", audio.safe_name(x["name"]))
            k = 2
            while (sub.lower(), n.lower()) in used:
                n, k = f"{name} ({k})", k + 1
            used.add((sub.lower(), n.lower()))
            work.append((inside(gen(x["id"])["file"]), folder / sub / f"{n}.{ext}"))
        with ThreadPoolExecutor(4) as pool:
            made = list(pool.map(lambda w: audio.export(w[0], w[1], o), work))
        files = [m["file"] for m in made]
        with open(folder / "Script.csv", "w", encoding="utf-8-sig", newline="") as f:
            out = csv.writer(f, delimiter=system.list_separator())
            timed = any(x.get("start") is not None for x in items)
            out.writerow(["File", "Character", "Text", "Seconds", *(["Start"] if timed else [])])
            for x, m in zip(items, made):
                out.writerow([str(Path(m["file"]).relative_to(folder)), x.get("who") or "", textproc.spoken(x.get("text") or ""), round(m["duration"], 2), *([x.get("start") if x.get("start") is not None else ""] if timed else [])])
        files.append(str(folder / "Script.csv"))
        if b.get("whole"):
            tmp = s.cfg.dir("cache") / f"script-{new_id()}.wav"
            try:
                gap = max(0.0, min(10000.0, float(b.get("gap_ms") or 0)))
                if b.get("timed"):
                    data, sr, spans = audio.place([{"file": str(w[0]), "start": min(86400.0, max(0.0, float(x["start"]))) if x.get("start") is not None else None} for w, x in zip(work, items)], gap)
                else:
                    data, sr, spans = audio.assemble([{"file": str(w[0])} for w in work], gap_ms=gap)
                audio.save(tmp, data, sr)
                files.insert(0, audio.export(tmp, audio.unique(folder / f"{audio.safe_name(b.get('name') or 'Script')}.{ext}"), o)["file"])
                if b.get("subtitles"):
                    with ThreadPoolExecutor(4) as pool:
                        found = pool.map(lambda w: subtitles.of_recording(gen(w[0]["id"]), w[1][0], w[2][0], w[0].get("who") or ""), zip(items, work, spans))
                        files += subtitles.save(audio.unique(Path(files[0]).with_suffix(".srt")), [c for part in found for c in part], names=b["subtitles"] == "names")
            finally:
                tmp.unlink(missing_ok=True)
        return {"folder": str(folder), "files": files, "count": len(work)}

    # ---- books ----
    @app.post("/api/book/parse")
    async def parse_book(file: UploadFile = File(...)) -> Any:
        """Reads a book for review. Nothing is saved or recorded yet."""
        raw = await file.read(200_000_001)
        if len(raw) > 200_000_000:
            raise fail("This file is too large to read.")
        return await run_in_threadpool(book.parse, raw, Path(file.filename or "").name)

    @app.post("/api/book/speech")
    def book_speech(b: dict = Body(...)) -> Any:
        """Separates what characters say from the narration. The page decides what to do with the result."""
        return book.speech(b.get("lines") or [])

    @app.post("/api/book/{id_}/cover")
    async def book_cover(id_: str, file: UploadFile = File(...)) -> Any:
        """Keeps a cover as a JPEG of a sensible size. Players expect that."""
        if not re.fullmatch(r"[a-z0-9-]{4,40}", id_):
            raise fail("Unknown document.")
        raw = await file.read(30_000_001)
        if len(raw) > 30_000_000:
            raise fail("This picture is too large.")
        target = studio().cfg.dir("projects") / "covers" / f"{id_}-{new_id()[:6]}.jpg"

        def convert() -> None:
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                audio.ff(["-i", "-", "-frames:v", "1", "-vf", "scale='min(1600,iw)':'min(1600,ih)':force_original_aspect_ratio=decrease,format=yuvj420p", "-q:v", "2", str(target)], raw, 60)
            except audio.AudioError as e:
                target.unlink(missing_ok=True)
                raise fail("This picture could not be read. Use a JPG or PNG file.") from e
        await run_in_threadpool(convert)
        return {"path": str(target)}

    saving: dict[str, dict[str, Any]] = {}

    @app.post("/api/book/{id_}/export")
    def export_book(id_: str, b: dict = Body(...)) -> Any:
        """Starts saving a book. It takes minutes, so the page asks for the progress."""
        s, o = studio(), b.get("options") or {}
        if any(x["status"] == "saving" for x in saving.values()):
            raise fail("A book is already being saved.", 409)
        parts = s.book_parts(id_, b.get("chapters") or [])
        if not parts:
            raise fail("Nothing was selected for export.")
        base = Path(b.get("folder") or s.cfg.dir("exports"))
        if not base.is_absolute():
            raise fail("Choose a full folder path.")
        cover = inside(b["cover"]) if b.get("cover") else None
        edited = s.edited_chapters(id_)
        for c in parts:
            if c["id"] in edited:
                c["mix"] = lambda e=edited[c["id"]]: montage.mix(s.timeline(e)[0], s.cfg.dir("cache"))
        run, stop = {"status": "saving", "done": 0, "total": len(parts), "files": [], "error": None}, threading.Event()
        saving.clear()
        saving[id_] = {**run, "stop": stop}

        def work() -> None:
            me = saving[id_]
            system.awake(True)
            try:
                files = book.export(parts, base, str(b.get("name") or "Audiobook")[:120], o, b.get("meta") or {}, cover, lambda n: me.update(done=n), stop)
                me.update(files=files, status="cancelled" if stop.is_set() and not files else "done")
            except Exception as e:
                log.exception("saving a book failed")
                me.update(status="failed", error=str(e) or type(e).__name__)
            finally:
                system.awake(False)
        threading.Thread(target=work, daemon=True, name="book-export").start()
        return run

    @app.get("/api/book/{id_}/export")
    def export_state(id_: str) -> Any:
        return {k: v for k, v in saving.get(id_, {"status": "none"}).items() if k != "stop"}

    @app.delete("/api/book/{id_}/export")
    def export_stop(id_: str) -> Any:
        if id_ in saving:
            saving[id_]["stop"].set()
        return {"ok": True}

    # ---- timeline ----
    def clean(b: dict) -> dict:
        """The timeline of a page. Only files of the studio can be on it."""
        for c in b.get("clips") or []:
            if Path(c["src"]).exists():
                c["src"] = str(inside(c["src"]))
            for op in c.get("ops") or []:
                if op.get("op") == "insert":
                    op["file"] = str(inside(op["file"]))
        return b

    @app.post("/api/montage/open")
    def montage_open(b: dict = Body(...)) -> Any:
        """Body: id of a saved edit, or origin (kind gen, script or book, id, chapter, name)."""
        s, o = studio(), b.get("origin")
        id_ = b.get("id") or "-".join(["m", o["id"], *([o["chapter"]] if o.get("chapter") else [])])
        if not re.fullmatch(r"[a-z0-9-]{4,40}", id_):
            raise fail("Unknown document.")
        doc, changes, saved = s.timeline(id_, o)
        for c, m in zip(doc["clips"], montage.prepare(doc["clips"], s.cfg.dir("cache"))):
            c.pop("missing", None)
            c.update(m)
            if not m.get("missing"):
                c["b"] = min(c["b"], m["dur"]) if c["a"] < m["dur"] - .005 else m["dur"]
                c["a"] = min(c["a"], c["b"] - .001) if c["b"] > c["a"] else 0
        return {"id": id_, "doc": doc, "changes": changes, "saved": saved}

    @app.post("/api/montage/clips")
    def montage_clips(b: dict = Body(...)) -> Any:
        """Files for clips with their effects applied, in the same order."""
        return montage.prepare(clean({"clips": b["clips"]})["clips"], studio().cfg.dir("cache"))

    @app.post("/api/montage/level")
    def montage_level(b: dict = Body(...)) -> Any:
        with ThreadPoolExecutor(4) as pool:
            return list(pool.map(lambda c: montage.level(inside(c["file"]), float(c["a"]), float(c["b"])), b["clips"]))

    @app.post("/api/montage/mix")
    def montage_mix(b: dict = Body(...)) -> Any:
        """Joins the timeline, or the part from `start` to `end`, into one file. With `keep` it becomes a recording."""
        s = studio()
        doc = clean(b["doc"])
        out = montage.mix(doc, s.cfg.dir("cache"), float(b.get("start") or 0), b.get("end"))
        if not b.get("keep"):
            return {"path": str(out)}
        o = doc.get("origin") or {}
        base = (s.db.one("SELECT * FROM generations WHERE id=?", (o["id"],)) if o.get("kind") == "gen" else None) or {}
        gid, who = new_id(), {t["name"] for t in doc["tracks"] if t["name"]}
        f = s.out_dir(b.get("project_id") or base.get("project_id")) / f"edit-{gid}.wav"
        audio.ff(["-y", "-i", str(out), "-c:a", "pcm_s24le", "-rf64", "auto", str(f)], timeout=3600)
        i = audio.ffprobe(f)
        text = " ".join(c.get("text") or "" for c in sorted(doc["clips"], key=lambda c: c["at"]))[:20000]
        return s._insert_generation(id=gid, kind="edit", engine=base.get("engine") or "", model_id=base.get("model_id") or "", model_file=base.get("model_file") or "", voice_id=base.get("voice_id"),
                                    voice_name=str(b.get("name") or "")[:120] or (next(iter(who)) if len(who) == 1 else ""), clean_text=text, params={"montage": b.get("id"), "from": base.get("id")},
                                    seed=base.get("seed"), file=str(f), duration=i["duration"], sample_rate=i["sample_rate"], project_id=b.get("project_id") or base.get("project_id"))

    @app.post("/api/montage/import")
    def montage_import(b: dict = Body(...)) -> Any:
        """Keeps a sound from the disk for the editor. The uploads folder is emptied from time to time."""
        src = inside(b["upload"])
        f = studio().cfg.dir("projects") / "editor" / f"{new_id()}.wav"
        f.parent.mkdir(parents=True, exist_ok=True)
        audio.ff(["-y", "-i", str(src), "-map", "0:a:0", "-ac", str(min(2, audio.ffprobe(src)["channels"])), "-c:a", "pcm_s24le", "-rf64", "auto", str(f)], timeout=3600)
        src.unlink(missing_ok=True)
        return montage.prepare([{"src": str(f)}], studio().cfg.dir("cache"))[0]

    @app.get("/api/montage/piece")
    def montage_piece(path: str, start: float = 0, seconds: float = 30) -> Response:
        """Raw 16-bit sound for playing the timeline."""
        x, sr = montage.piece(inside(path), start, min(60.0, seconds))
        return Response((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes(), media_type="application/octet-stream", headers={"X-Rate": str(sr), "X-Channels": str(x.shape[1] if x.ndim > 1 else 1)})

    # ---- projects and documents ----
    @app.get("/api/projects")
    def projects() -> Any:
        return studio().db.all("SELECT p.*, (SELECT COUNT(*) FROM generations g WHERE g.project_id=p.id) recordings, (SELECT COUNT(*) FROM documents d WHERE d.project_id=p.id) documents_count "
                               "FROM projects p ORDER BY updated DESC")

    @app.post("/api/projects")
    def create_project(b: dict = Body(...)) -> Any:
        s = studio()
        name = str(b.get("name", "")).strip()[:120]
        if not name:
            raise fail("Give the project a name.")
        folder = audio.unique(Path(b.get("folder") or s.cfg.dir("projects")) / audio.safe_name(name, "project"))
        for d in ("audio", "scripts", "exports"):
            (folder / d).mkdir(parents=True, exist_ok=True)
        row = {"id": new_id(), "name": name, "folder": str(folder), "notes": b.get("notes", ""), "created": now(), "updated": now()}
        s.db.insert("projects", row)
        (folder / "project.json").write_text(json.dumps(row, ensure_ascii=False, indent=2), "utf-8")
        bus.emit("projects", None)
        return row

    @app.patch("/api/projects/{id_}")
    def edit_project(id_: str, b: dict = Body(...)) -> Any:
        s = studio()
        if not s.db.update("projects", id_, {**{k: b[k] for k in ("name", "notes") if k in b and (k != "name" or str(b[k]).strip())}, "updated": now()}):
            raise KeyError(id_)
        p = s.db.one("SELECT * FROM projects WHERE id=?", (id_,))
        if Path(p["folder"]).is_dir():
            (Path(p["folder"]) / "project.json").write_text(json.dumps(p, ensure_ascii=False, indent=2), "utf-8")
        bus.emit("projects", None)
        return p

    @app.delete("/api/projects/{id_}")
    def delete_project(id_: str) -> Any:
        """Removes the project entry. Recordings stay on disk and in the history."""
        s = studio()
        with s.db.tx():
            s.db.run("UPDATE generations SET project_id=NULL WHERE project_id=?", (id_,))
            s.db.run("UPDATE documents SET project_id=NULL WHERE project_id=?", (id_,))
            s.db.run("DELETE FROM projects WHERE id=?", (id_,))
        bus.emit("projects", None)
        return {"ok": True}

    @app.get("/api/documents")
    def documents(kind: str = "", project: str = "", brief: bool = False) -> Any:
        w, a = "1=1", []
        for c, v in (("kind", kind), ("project_id", project)):
            if v:
                w += f" AND {c}=?"
                a.append(v)
        return studio().db.all(f"SELECT {'id,project_id,kind,name,created,updated' if brief else '*'} FROM documents WHERE {w} ORDER BY updated DESC", a)

    @app.get("/api/documents/{id_}")
    def document(id_: str) -> Any:
        d = studio().db.one("SELECT * FROM documents WHERE id=?", (id_,))
        if not d:
            raise KeyError(id_)
        return d

    @app.put("/api/documents/{id_}")
    def put_document(id_: str, b: dict = Body(...)) -> Any:
        s = studio()
        if not re.fullmatch(r"[a-z0-9-]{4,40}", id_) or b.get("kind") not in ("script", "dialogue", "edit", "scenario", "book", "montage"):
            raise fail("Unknown document.")
        if b["kind"] == "montage":
            clean(b.get("data") or {})
        old = s.db.one("SELECT * FROM documents WHERE id=?", (id_,))
        row = {"id": id_, "project_id": b.get("project_id"), "kind": b["kind"], "name": str(b.get("name") or "Untitled")[:120], "data": b.get("data") or {}, "created": old["created"] if old else now(), "updated": now()}
        s.db.insert("documents", row, replace=True)
        pr = s.db.one("SELECT folder FROM projects WHERE id=?", (row["project_id"],)) if row["project_id"] else None
        if pr and Path(pr["folder"]).is_dir():
            d = Path(pr["folder"]) / "scripts"
            d.mkdir(exist_ok=True)
            (d / f"{row['kind']}-{id_}.json").write_text(json.dumps(row, ensure_ascii=False, indent=2), "utf-8")
        return row

    @app.delete("/api/documents/{id_}")
    def delete_document(id_: str, recordings: bool = False) -> Any:
        if recordings:
            for g in studio().db.all("SELECT id FROM generations WHERE group_id=? AND kind='line'", (id_,)):
                delete_generation(g["id"])
            for m in studio().edited_chapters(id_).values():
                delete_document(m)
        old = studio().db.one("SELECT data FROM documents WHERE id=? AND kind='montage'", (id_,))
        studio().db.run("DELETE FROM documents WHERE id=?", (id_,))
        if old:  # sounds added from the disk belong to the edit, unless another edit uses them too
            own = studio().cfg.dir("projects") / "editor"
            used = {c.get("src") for d in studio().db.all("SELECT data FROM documents WHERE kind='montage'") for c in d["data"].get("clips") or []}
            for f in {c.get("src") for c in old["data"].get("clips") or []} - used - {None}:
                if Path(f).parent == own:
                    Path(f).unlink(missing_ok=True)
        return {"ok": True}

    # ---- pronunciation ----
    @app.get("/api/lexicon")
    def lexicon() -> Any:
        return studio().db.all("SELECT * FROM lexicon ORDER BY word COLLATE NOCASE")

    @app.put("/api/lexicon")
    def put_lexicon(b: dict = Body(...)) -> Any:
        word, rep = str(b.get("word", "")).strip(), str(b.get("replacement", "")).strip()
        if not word or not rep:
            raise fail("Enter both the word and how it should sound.")
        studio().db.insert("lexicon", {"id": b.get("id") or new_id(), "word": word, "replacement": rep, "mode": "phoneme" if b.get("mode") == "phoneme" else "respell",
                                       "language": b.get("language", ""), "enabled": int(b.get("enabled", True))}, replace=True)
        return lexicon()

    @app.delete("/api/lexicon/{id_}")
    def del_lexicon(id_: str) -> Any:
        studio().db.run("DELETE FROM lexicon WHERE id=?", (id_,))
        return lexicon()

    # ---- storage ----
    @app.get("/api/storage")
    def storage() -> Any:
        s = studio()
        out = []
        for c in CATEGORIES:
            d = s.cfg.dir(c)
            d.mkdir(parents=True, exist_ok=True)
            out.append({"id": c, "label": CATEGORY_LABELS[c], "path": str(d), "size": system.folder_size(d), "free": shutil.disk_usage(d).free})
        return {"root": str(s.cfg.root), "categories": out, "drives": system.drives()}

    @app.post("/api/storage/move")
    def move(b: dict = Body(...)) -> Any:
        t = Path(b["target"])
        if not t.is_absolute():
            raise fail("Choose a full folder path.")
        return studio().move_dir(b["category"], t)

    @app.post("/api/storage/clear-cache")
    def clear_cache() -> Any:
        s = studio()
        if s.current:
            raise fail("Wait until the running job has finished.")
        s.engine.stop()
        before = system.folder_size(s.cfg.dir("cache"))
        for d in ("peaks", "edits", "uploads"):  # only folders this app fills itself
            shutil.rmtree(s.cfg.dir("cache") / d, ignore_errors=True)
        return {"freed": before - system.folder_size(s.cfg.dir("cache"))}

    # ---- diagnostics, repair, backup, updates ----
    @app.get("/api/diagnostics")
    def diagnostics() -> Any:
        s, checks = studio(), []

        def check(name: str, ok: bool, detail: str, level: str = "error") -> None:
            checks.append({"name": name, "status": "ok" if ok else level, "detail": detail})
        h = system.hardware()
        g = h["gpus"][0] if h["gpus"] else None
        check("Graphics card", bool(g), f"{g['name']}, {g['total_mb'] / 1024:.0f} GB, driver {g['driver']}" if g else "No NVIDIA GPU found. Only the CPU engine can run.", "warning")
        integ = s.db.one("PRAGMA integrity_check")["integrity_check"]
        check("Library database", integ == "ok", "No problems found" if integ == "ok" else integ)
        for c in CATEGORIES:
            d = s.cfg.dir(c)
            if not d.is_dir() or not os.access(d, os.W_OK):
                check(f"Folder: {CATEGORY_LABELS[c]}", False, f"Missing or read-only: {d}")
        eng, fm = s.active("engine"), s.active("ffmpeg")
        if eng:
            live = system.inspect_engine(Path(eng["path"]))
            check("Speech engine", live["status"] == "ready", live["detail"]["message"])
        else:
            check("Speech engine", False, "Not installed. Open Models.")
        check("FFmpeg", bool(fm), system.inspect_ffmpeg(Path(fm["path"]))["detail"]["message"] if fm else "Not installed. Open Models.")
        for k, info in catalog.KINDS.items():
            m = s.active(k)
            check(info["label"], bool(m and m["status"] == "ready"), m["detail"]["message"] if m else "Not installed", "warning")
        lost = [r for r in s.db.all("SELECT voice_id, file FROM voice_refs") if not s.ref_path(r).exists()]
        check("Voice recordings", not lost, "All reference files are present" if not lost else f"{len(lost)} reference files are missing")
        free = shutil.disk_usage(s.cfg.root).free
        check("Disk space", free > 5e9, f"{free / 1e9:.0f} GB free on the data drive", "warning")
        return {"checks": checks, "hardware": h, "version": APP_VERSION, "root": str(s.cfg.root)}

    @app.get("/api/logs")
    def logs(name: str = "studio", lines: int = 300) -> Any:
        f = S.cfg.dir("logs") / {"studio": "studio.log", "engine": "engine.log", "desktop": "desktop.log"}.get(name, "studio.log")
        return PlainTextResponse("\n".join(f.read_text("utf-8", "replace").splitlines()[-min(lines, 3000):]) if f.exists() else "")

    @app.post("/api/repair")
    def repair() -> Any:
        s, done = studio(), []
        if s.current:
            raise fail("Wait until the running job has finished.")
        s.cfg.ensure()
        done.append("Checked and recreated the folder structure")
        s.cleanup_temp()
        s.db.run("REINDEX")
        s.db.run("VACUUM")
        done.append("Rebuilt the library index")
        s.engine.stop()
        s.scan()
        done.append("Re-checked every engine and model")
        return {"done": done}

    @app.get("/api/backups")
    def backups() -> Any:
        d = studio().cfg.dir("backups")
        return [{"name": f.name, "path": str(f), "size": f.stat().st_size, "created": f.stat().st_mtime} for f in sorted(d.glob("*.zip"), key=lambda x: -x.stat().st_mtime)]

    def make_backup(s: Studio, tag: str = "backup", voices_too: bool = True) -> Path:
        out = audio.unique(s.cfg.dir("backups") / f"{tag} {time.strftime('%Y-%m-%d %H-%M-%S')}.zip")
        tmp = s.cfg.dir("cache") / f"backup-{new_id()}.db"
        try:
            s.db.backup_to(tmp)
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as z:
                z.writestr("backup.json", json.dumps({"format": "lavs-backup", "version": 1, "app": APP_VERSION, "created": now(), "voices": voices_too}))
                z.write(tmp, "studio.db")
                if voices_too:
                    root = s.cfg.dir("voices")
                    for f in root.rglob("*"):
                        if f.is_file():
                            z.write(f, "voices/" + f.relative_to(root).as_posix())
        finally:
            tmp.unlink(missing_ok=True)
        return out

    @app.post("/api/backups")
    def backup(b: dict = Body({})) -> Any:
        f = make_backup(studio(), "before update" if b.get("tag") == "before update" else "backup", voices_too=b.get("voices", True))
        return {"path": str(f), "size": f.stat().st_size}

    @app.post("/api/backups/restore")
    def restore(b: dict = Body(...)) -> Any:
        s = studio()
        src = inside(b["path"])
        if s.current:
            raise fail("Wait until the running job has finished.")
        with tempfile.TemporaryDirectory(dir=s.cfg.dir("cache")) as tmp:
            try:
                safe_extract(src, Path(tmp), lambda: None)
                info = json.loads((Path(tmp) / "backup.json").read_text("utf-8"))
                if info.get("format") != "lavs-backup":
                    raise ValueError
                con = sqlite3.connect(Path(tmp) / "studio.db")
                try:
                    if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise ValueError
                finally:
                    con.close()
            except (zipfile.BadZipFile, OSError, ValueError, sqlite3.Error):
                raise fail("This backup is damaged or was not made by this app.")
            safety = make_backup(s, "before restore")
            s.close()
            S.studio = None
            try:
                for ext in ("-wal", "-shm"):
                    Path(str(s.db.file) + ext).unlink(missing_ok=True)
                shutil.copy(Path(tmp) / "studio.db", s.db.file)
                if info.get("voices") and (Path(tmp) / "voices").is_dir():
                    shutil.copytree(Path(tmp) / "voices", s.cfg.dir("voices"), dirs_exist_ok=True)
            finally:
                open_studio()
        return {"ok": True, "safety_backup": str(safety)}

    # ---- moving to another computer ----
    moving: dict[str, Any] = {"status": "none"}

    def move_job(kind: str, f: Any) -> dict[str, Any]:
        """Runs one transfer in the background. The page asks for its progress."""
        if moving["status"] == "working":
            raise fail("The app is already saving or loading a file for moving.", 409)
        stop = threading.Event()
        moving.clear()
        moving.update(status="working", kind=kind, done=0, total=0, result=None, error=None, stop=stop)

        def work() -> None:
            system.awake(True)
            try:
                r = f(lambda done, total: moving.update(done=done, total=total), stop)
                moving.update(result=r, status="done")
            except transfer.Stopped:
                moving.update(status="cancelled")
            except (transfer.TransferError, OSError) as e:
                log.warning("transfer failed: %s", e)
                moving.update(status="failed", error=str(e))
            except Exception as e:
                log.exception("transfer failed")
                moving.update(status="failed", error=str(e) or type(e).__name__)
            finally:
                system.awake(False)
        threading.Thread(target=work, daemon=True, name="transfer").start()
        return transfer_state()

    @app.get("/api/transfer")
    def transfer_state() -> Any:
        return {k: v for k, v in moving.items() if k != "stop"}

    @app.delete("/api/transfer")
    def transfer_stop() -> Any:
        if moving["status"] == "working":
            moving["stop"].set()
        return {"ok": True}

    @app.get("/api/transfer/size")
    def transfer_size() -> Any:
        c = studio().cfg
        return transfer.sizes(studio().db, c.dir("voices"), c.dir("projects"), c.dir("cache"))

    @app.post("/api/transfer/save")
    def transfer_save(b: dict = Body({})) -> Any:
        s = studio()
        folder = Path(b.get("folder") or s.cfg.dir("exports"))
        if not folder.is_absolute():
            raise fail("Choose a full folder path.")
        target = audio.unique(folder / f"Voice Studio {time.strftime('%Y-%m-%d')}.zip")
        return move_job("save", lambda tick, stop: transfer.save(s.db, s.cfg.dir("voices"), s.cfg.dir("projects"), s.cfg.dir("cache"), target, bool(b.get("recordings", True)), tick, stop))

    def transfer_file(b: dict) -> Path:
        p = Path(str(b.get("path") or "").strip().strip('"'))
        if not p.is_absolute():
            raise fail("Choose the file that you saved on the other computer.")
        return p

    @app.post("/api/transfer/peek")
    def transfer_peek(b: dict = Body(...)) -> Any:
        s = studio()
        with tempfile.TemporaryDirectory(dir=s.cfg.dir("cache")) as tmp:
            return transfer.peek(transfer_file(b), s.db, Path(tmp))

    @app.post("/api/transfer/load")
    def transfer_load(b: dict = Body(...)) -> Any:
        s, p = studio(), transfer_file(b)
        if s.current:
            raise fail("Wait until the running job has finished.")

        def run(tick: Any, stop: threading.Event) -> Any:
            safety = str(make_backup(s, "before moving")) if any(transfer.counts(s.db).values()) else None
            with tempfile.TemporaryDirectory(dir=s.cfg.dir("cache")) as tmp:
                r = transfer.load(p, s.db, s.cfg.dir("voices"), s.cfg.dir("projects"), Path(tmp), tick, stop)
            for x in ("voices", "projects"):
                bus.emit(x, None)
            return {**r, "safety_backup": safety}
        return move_job("load", run)

    @app.post("/api/updates/check")
    def updates() -> Any:
        """Contacts GitHub only when the user clicks the button. Nothing is installed here."""
        try:
            with urllib.request.urlopen(urllib.request.Request("https://api.github.com/repos/0xShug0/audio.cpp/releases/latest", headers=UA), timeout=15) as r:
                rel = json.load(r)
        except OSError as e:
            raise fail(f"Could not reach GitHub: {e}")
        cur = studio().active("engine")
        return {"latest": rel["tag_name"].lstrip("v"), "installed": cur["detail"].get("version") if cur else None, "tested": catalog.ENGINE_VERSION, "url": rel["html_url"], "app": APP_VERSION}

    @app.post("/api/diagnostics/bundle")
    def bundle() -> Any:
        s = studio()
        out = audio.unique(s.cfg.dir("exports") / f"Diagnostics {time.strftime('%Y-%m-%d %H-%M')}.zip")
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("report.json", json.dumps(diagnostics(), ensure_ascii=False, indent=2))
            for f in s.cfg.dir("logs").glob("*.log"):
                z.write(f, f.name)
        return {"path": str(out)}

    if frontend and frontend.is_dir():
        app.mount("/assets", StaticFiles(directory=frontend / "assets"), name="assets")

        @app.get("/")
        def index() -> Any:
            return FileResponse(frontend / "index.html", headers={
                "Cache-Control": "no-store",
                "Content-Security-Policy": "default-src 'self'; img-src 'self' blob: data:; media-src 'self' blob:; style-src 'self' 'unsafe-inline'; connect-src 'self' ws://127.0.0.1:* ws://localhost:*; object-src 'none'; frame-ancestors 'none'"})
    return app
