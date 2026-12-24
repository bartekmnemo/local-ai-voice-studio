"""Studio service: component registry, voice references, and the persistent generation queue."""
from __future__ import annotations

import base64
import functools
import io
import json
import math
import os
import random
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

import numpy as np
import soundfile as sf

from . import audio, book, catalog, montage, splice, system, textproc
from .core import APP_VERSION, CATEGORIES, Config, FolderLock, Store, log, new_id, now, setup_logging
from .downloads import Downloads
from .engine import Cancelled, Engine, EngineError, drama_request, qwen_request
from .events import bus

ACTIVE = ("loading", "generating", "processing", "saving")
USABLE = ("ready", "unverified")
DEFAULT_SETTINGS = {
    "session.qwen": {}, "session.drama3": {}, "segment_limit": {"qwen": 600, "drama3": 280}, "idle_unload_min": 10,
    "scan_folders": [], "export": {"format": "wav", "bit_depth": 16, "template": "{voice} {date} {time}"},
    "queue_paused": False, "gap_ms": 120, "ui": {}, "speaking_rate": 1.0, "autoplay": True,
}


class Later(Exception):
    """A long job steps back, so that a single recording started in the meantime does not have to wait for it."""


def line_fit(doc: dict[str, Any], x: dict[str, Any]) -> dict[str, Any] | None:
    """The length that a script line has to keep, if any."""
    secs, top = x.get("secs"), doc.get("fit_max") or 1.25
    if doc.get("fit") == "off" or isinstance(secs, bool) or not isinstance(secs, (int, float)) or not .1 <= secs <= 3600:
        return None
    return {"seconds": round(float(secs), 3), "max": max(1.0, min(2.0, float(top))), "exact": doc.get("fit") == "exact"}


def same_fit(a: dict[str, Any] | None, b: dict[str, Any] | None) -> bool:
    return bool(a) == bool(b) and all((a or {}).get(k) == (b or {}).get(k) for k in ("seconds", "max", "exact"))


class Studio:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        cfg.ensure()
        setup_logging(cfg.dir("logs"))
        self.cleanup_temp()
        self.lock = FolderLock(cfg.root / "studio.lock")
        try:
            self.db = Store(cfg.root / "studio.db", cfg.dir("backups"))
        except BaseException:
            self.lock.release()
            raise
        self.model: dict[str, Any] = {}
        self.engine = Engine(lambda s: bus.emit("engine", s), lambda: cfg.dir("logs"), lambda: cfg.dir("cache"))
        self.downloads = Downloads(bus.emit, self._installed)
        self.db.run("UPDATE jobs SET status='failed', stage='', error='The app closed while this job was running.', error_kind='interrupted', finished=? "
                    f"WHERE status IN ({','.join('?' * len(ACTIVE))})", (now(), *ACTIVE))
        if os.environ.get("LAVS_SAFE_MODE"):
            self.db.set_setting("queue_paused", True)
        self.wake, self.fitting = threading.Event(), threading.Lock()
        self.closing = False
        self.current: str | None = None
        self.stop_after = False
        self.scanning = False
        self.apply_ffmpeg()
        self.thread = threading.Thread(target=self._loop, daemon=True, name="queue")
        self.thread.start()
        log.info("studio started", extra={"data": {"version": APP_VERSION, "root": str(cfg.root)}})

    def cleanup_temp(self) -> None:
        for p in self.cfg.dir("cache").glob("engine-*.json"):
            p.unlink(missing_ok=True)

    def close(self) -> None:
        self.closing = True
        self.downloads.stop_all()
        self.engine.cancel()
        self.wake.set()
        self.thread.join(8)
        self.db.close()
        self.lock.release()
        log.info("studio closed")

    # ---- settings ----
    def setting(self, key: str) -> Any:
        return self.db.setting(key, DEFAULT_SETTINGS.get(key))

    def settings(self) -> dict[str, Any]:
        return {**DEFAULT_SETTINGS, **{r["key"]: json.loads(r["value"]) for r in self.db.all("SELECT * FROM settings")}}

    # ---- components ----
    def register(self, e: dict[str, Any], managed: bool = False) -> dict[str, Any]:
        old = self.db.one("SELECT * FROM installs WHERE component=? AND path=? COLLATE NOCASE", (e["component"], e["path"]))
        detail = dict(e["detail"])
        status = e["status"]
        if old:
            before = json.loads(old["detail"] or "{}")
            # A passed load test stays valid while the file itself is unchanged.
            if status == "unverified" and old["status"] in ("ready", "failed") and before.get("size") == detail.get("size"):
                status, detail = old["status"], {**detail, **{k: before[k] for k in ("message", "tested") if k in before}}
        row = {"id": old["id"] if old else new_id(), "component": e["component"], "path": e["path"], "managed": int(managed or bool(old and old["managed"])),
               "status": status, "detail": json.dumps(detail, ensure_ascii=False), "checked": now()}
        self.db.insert("installs", row, replace=True)
        return self.install(row["id"])

    def install(self, id_: str) -> dict[str, Any]:
        r = self.db.one("SELECT * FROM installs WHERE id=?", (id_,))
        if not r:
            raise KeyError(id_)
        r["detail"] = json.loads(r["detail"] or "{}")
        return r

    def installs(self, component: str | None = None) -> list[dict[str, Any]]:
        rows = self.db.all("SELECT * FROM installs" + (" WHERE component=?" if component else "") + " ORDER BY checked", (component,) if component else ())
        for r in rows:
            r["detail"] = json.loads(r["detail"] or "{}")
        return rows

    def active(self, component: str) -> dict[str, Any] | None:
        rows = [r for r in self.installs(component) if r["status"] in USABLE and Path(r["path"]).exists()]
        chosen = self.setting(f"active.{component}")
        hit = next((r for r in rows if r["id"] == chosen), None)
        if hit:
            return hit

        def rank(r: dict[str, Any]) -> tuple:
            v = tuple(int(x) for x in r["detail"].get("version", "0").split("-")[0].split(".") if x.isdigit()) if component == "engine" else ()
            rec = catalog.BY_ID.get(r["detail"].get("package") or "", {}).get("recommended", False)
            return r["status"] == "ready", r["detail"].get("backend") == "cuda", rec, v
        return max(rows, key=rank, default=None)

    def apply_ffmpeg(self) -> None:
        r = self.active("ffmpeg")
        audio.Tools.ffmpeg = r["path"] if r else ""
        audio.Tools.rubberband = bool(r and r["detail"].get("rubberband"))

    def scan(self, extra: list[tuple[Path, int]] | None = None, only_extra: bool = False) -> list[dict[str, Any]]:
        if self.scanning:
            raise ValueError("A scan is already running.")
        self.scanning = True
        bus.emit("scan", {"running": True, "folder": ""})
        try:
            managed = [self.cfg.dir("runtime"), self.cfg.dir("models")]
            loc = [] if only_extra else system.standard_locations(managed) + [(Path(p), 6) for p in self.setting("scan_folders") if Path(p).is_dir()]
            found = system.scan(loc + (extra or []), lambda p: bus.emit("scan", {"running": True, "folder": p}))
            for e in found:
                self.register(e, any(Path(e["path"]).is_relative_to(m) for m in managed))
            for r in self.installs():
                if not Path(r["path"]).exists():
                    self.db.run("DELETE FROM installs WHERE id=?", (r["id"],))
            self.apply_ffmpeg()
            return found
        finally:
            self.scanning = False
            bus.emit("scan", {"running": False, "folder": ""})
            bus.emit("models", None)

    def _installed(self, comp: dict[str, Any], folder: Path) -> None:
        if comp["group"] == "stt":
            self.db.set_setting("stt_runtime", str(folder))
            bus.emit("models", None)
            return
        found = system.scan([(folder, 4)])
        rows = [self.register(e, True) for e in found if Path(e["path"]).is_relative_to(folder)]
        if not rows:
            raise RuntimeError("The files were downloaded but nothing usable was found in them.")
        self.apply_ffmpeg()
        for r in rows:
            if r["component"] in catalog.KINDS and r["status"] == "unverified" and self.active("engine"):
                self.enqueue("loadtest", {"install_id": r["id"]}, f"Load test: {r['detail'].get('name')}")
        bus.emit("models", None)

    def stt(self) -> dict[str, Any]:
        rt = self.db.setting("stt_runtime", str(self.cfg.dir("runtime") / "stt"))
        return {"runtime": rt if (Path(rt) / "faster_whisper").is_dir() else None, "model": self.active("whisper")}

    # ---- voices ----
    def voice(self, id_: str) -> dict[str, Any]:
        v = self.db.one("SELECT * FROM voices WHERE id=?", (id_,))
        if not v:
            raise KeyError(id_)
        v["refs"] = self.db.all("SELECT * FROM voice_refs WHERE voice_id=? ORDER BY is_master DESC, created", (id_,))
        return v

    def voice_dir(self, id_: str) -> Path:
        return self.cfg.dir("voices") / id_

    def ref_path(self, ref: dict[str, Any]) -> Path:
        return self.voice_dir(ref["voice_id"]) / ref["file"]

    def add_ref(self, voice_id: str, source: Path, *, transcript: str, kind: str = "clean", **meta: Any) -> dict[str, Any]:
        """Stores a mono WAV at the source's own sample rate. The source file is never changed."""
        data, sr = audio.load(source)
        if len(data) < sr * 0.5:
            raise audio.AudioError("The recording is shorter than half a second.")
        if len(data) > sr * 180:
            raise audio.AudioError("Reference recordings can be up to 3 minutes long. 10 to 30 seconds works best.")
        id_ = new_id()
        audio.save(self.voice_dir(voice_id) / f"{id_}.wav", data.mean(axis=1, keepdims=True), sr)
        first = kind == "clean" and not self.db.one("SELECT id FROM voice_refs WHERE voice_id=? AND is_master=1", (voice_id,))
        row = {"id": id_, "voice_id": voice_id, "kind": kind, "is_master": int(first), "file": f"{id_}.wav", "transcript": transcript.strip(),
               "language": meta.get("language") or "auto", "style": meta.get("style") or "neutral", "seed": meta.get("seed"), "params": meta.get("params") or {},
               "model": meta.get("model") or "", "description": meta.get("description") or "", "duration": len(data) / sr, "sample_rate": sr,
               "notes": meta.get("notes") or "", "created": now()}
        self.db.insert("voice_refs", row)
        self.db.update("voices", voice_id, {"updated": now()})
        return row

    def snapshot(self, voice_id: str) -> None:
        self.db.insert("voice_versions", {"id": new_id(), "voice_id": voice_id, "snapshot": self.voice(voice_id), "created": now()})
        self.db.run("DELETE FROM voice_versions WHERE voice_id=? AND id NOT IN (SELECT id FROM voice_versions WHERE voice_id=? ORDER BY created DESC LIMIT 30)",
                    (voice_id, voice_id))

    def conditioning(self, voice_id: str, use_all: bool = False, ref_id: str | None = None) -> list[dict[str, Any]]:
        """References for cloning. All of them belong to this one voice; other speakers are never mixed in."""
        v = self.voice(voice_id)
        refs = [r for r in v["refs"] if r["id"] == ref_id] if ref_id else [r for r in v["refs"] if r["kind"] == "clean"]
        if ref_id and not refs:
            raise EngineError(f"The chosen clip is no longer part of “{v['name']}”. Choose another mood.", "input")
        if not refs:
            raise EngineError(f"“{v['name']}” has no main recording yet. Add one in My voices.", "input")
        if not use_all:
            refs = [next((r for r in refs if r["is_master"]), refs[0])]
        return [{"path": str(self.ref_path(r)), "transcript": r["transcript"], "id": r["id"]} for r in refs]

    def lexicon(self, voice_id: str | None) -> list[dict[str, Any]]:
        own = self.voice(voice_id)["lexicon"] if voice_id else []
        words = {e["word"].lower() for e in own if e.get("enabled", True)}
        return own + [e for e in self.db.all("SELECT * FROM lexicon WHERE enabled=1") if e["word"].lower() not in words]

    # ---- queue ----
    def enqueue(self, type_: str, payload: dict[str, Any], title: str, batch: bool = False) -> dict[str, Any]:
        pos = (self.db.one("SELECT MAX(position) p FROM jobs") or {}).get("p") or 0
        row = {"id": new_id(), "type": type_, "title": title[:160], "payload": payload, "status": "pending", "stage": "", "progress": None,
               "position": pos + 1, "batch": int(batch), "created": now()}
        self.db.insert("jobs", row)
        self._job_event(row["id"])
        self.wake.set()
        return self.job(row["id"])

    def job(self, id_: str) -> dict[str, Any]:
        r = self.db.one("SELECT * FROM jobs WHERE id=?", (id_,))
        if not r:
            raise KeyError(id_)
        return r

    def _job_event(self, id_: str) -> None:
        try:
            bus.emit("job", self.job(id_))
        except KeyError:
            pass

    def set_job(self, id_: str, **kw: Any) -> None:
        self.db.update("jobs", id_, kw)
        self._job_event(id_)

    def cancel(self, id_: str) -> None:
        with self.db.lock:
            j = self.job(id_)
            if j["status"] == "pending":
                self.set_job(id_, status="cancelled", finished=now())
                return
            running = self.current == id_
        if running:
            self.engine.cancel()

    def _next(self) -> dict[str, Any] | None:
        paused = self.setting("queue_paused")
        with self.db.lock:
            j = self.db.one("SELECT * FROM jobs WHERE status='pending'" + (" AND batch=0" if paused else "") + " ORDER BY batch, position LIMIT 1")
            if j:
                self.current = j["id"]
                self.engine.cancel_event.clear()
                self.db.update("jobs", j["id"], {"status": "loading", "started": now(), "stage": "Starting", "progress": None, "error": None, "error_kind": None})
            return j

    def _loop(self) -> None:
        while not self.closing:
            try:
                j = self._next()
            except Exception:
                if self.closing:
                    return
                log.exception("queue read failed")
                time.sleep(1)
                continue
            if not j:
                self.wake.wait(1.5)
                self.wake.clear()
                idle = self.setting("idle_unload_min") if not self.closing else 0
                if idle and self.engine.proc and time.monotonic() - self.engine.last_used > idle * 60:
                    self.engine.stop()
                continue
            self._job_event(j["id"])
            system.awake(True)
            try:
                result = getattr(self, f"_do_{j['type']}")(j["id"], j["payload"])
                self.set_job(j["id"], status="completed", stage="", progress=1.0, result=result, finished=now())
            except Later:
                self.db.update("jobs", j["id"], {"status": "pending", "stage": "", "position": (self.db.one("SELECT MAX(position) p FROM jobs") or {})["p"] + 1})
                self._job_event(j["id"])
            except Cancelled:
                if self.closing and not j["payload"].get("book"):  # a book remembers its place and goes on when the user asks
                    self.db.update("jobs", j["id"], {"status": "pending", "stage": "", "progress": None})
                else:
                    self.set_job(j["id"], status="cancelled", stage="", finished=now())
            except Exception as e:
                kind = getattr(e, "kind", "input" if isinstance(e, (textproc.TextError, audio.AudioError, KeyError)) else "internal")
                (log.warning if kind in ("input", "vram") else log.exception)("job failed: %s", e)
                msg = "This item no longer exists." if isinstance(e, KeyError) else str(e) or type(e).__name__
                self.set_job(j["id"], status="failed", stage="", error=msg, error_kind=kind, finished=now())
            finally:
                system.awake(False)
                self.current = None
                if self.stop_after:
                    self.stop_after = False
                    self.db.set_setting("queue_paused", True)
                    bus.emit("queue", {"paused": True})

    # ---- generation helpers ----
    def _proven(self, model: dict[str, Any]) -> None:
        """A real recording is stronger evidence than a load test."""
        if model.get("status") == "unverified":
            model["status"] = "ready"
            model["detail"] |= {"message": "Validated by a real generation.", "tested": now()}
            self.db.run("UPDATE installs SET status='ready', detail=?, checked=? WHERE id=?", (json.dumps(model["detail"], ensure_ascii=False), now(), model["id"]))
            bus.emit("models", None)

    def _load(self, job: str, kind: str, p: dict[str, Any]) -> dict[str, Any]:
        exe, model = self.active("engine"), None
        if p.get("model_install"):
            model = next((m for m in self.installs(kind) if m["id"] == p["model_install"] and m["status"] in USABLE), None)
        model = model or self.active(kind)
        if not exe:
            raise EngineError("The speech engine is not installed yet. Open Models to select or install it.", "setup")
        if not model:
            raise EngineError(f"{catalog.KINDS[kind]['label']} is not installed yet. Open Models to select or install it.", "setup")
        eng = catalog.KINDS[kind]["engine"]
        self.set_job(job, status="loading", stage=f"Loading {catalog.KINDS[kind]['label']}")
        self.engine.load(exe, model, {**(self.setting(f"session.{eng}") or {}), **(p.get("session") or {})}, reduced=bool(p.get("reduced")), force=bool(p.get("force")))
        self.model = model
        return model

    def out_dir(self, project_id: str | None) -> Path:
        pr = self.db.one("SELECT * FROM projects WHERE id=?", (project_id,)) if project_id else None
        d = Path(pr["folder"]) / "audio" if pr else self.cfg.dir("projects") / "_unsorted" / "audio"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _take(self, folder: Path, name: str, wav: bytes) -> tuple[Path, float, int]:
        f = folder / name
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f.name + ".tmp")
        tmp.write_bytes(wav)
        os.replace(tmp, f)
        data, sr = audio.load(f)
        if not len(data) or float(np.abs(data).max()) < 1e-5:
            raise EngineError("The model produced silence. Try another seed.", "engine")
        self._proven(self.model)
        return f, len(data) / sr, sr

    def _request(self, kind: str, text: str, p: dict[str, Any], seed: int, refs: list[dict[str, Any]] | None, previous: list[dict[str, str]] | None = None) -> dict[str, Any]:
        params = p.get("params") or {}
        if kind == "drama3":
            return drama_request(text, params, seed=seed, refs=refs, previous=previous)
        return qwen_request(kind, text, params, seed=seed, language=p.get("language") or "auto", instruct=p.get("instruct") or "",
                            speaker=p.get("speaker") or "", ref=refs[0] if refs else None)

    @staticmethod
    def _seed(p: dict[str, Any], i: int = 0) -> int:
        s = p.get("seed")
        return (int(s) + i) % 2**31 if s is not None else random.SystemRandom().randrange(2**31)

    def _insert_generation(self, **g: Any) -> dict[str, Any]:
        row = {"id": new_id(), "created": now(), **g}
        self.db.insert("generations", row)
        out = self.db.one("SELECT * FROM generations WHERE id=?", (row["id"],))
        bus.emit("generation", out)
        return out  # type: ignore[return-value]

    # ---- job types ----
    def _do_design(self, job: str, p: dict[str, Any]) -> dict[str, Any]:
        text = (p.get("text") or "").strip()
        built = textproc.build(text, engine="qwen", language=p.get("language", "auto"), limit=8000, raw=bool(p.get("raw")))
        spoken = " ".join(s["text"] for s in built["segments"])
        identity, performance = (p.get("description") or "").strip(), (p.get("performance") or "").strip()
        if not identity:
            raise EngineError("Describe the voice first.", "input")
        instruct = identity + (f"\n{performance}" if performance else "")
        model = self._load(job, "qwen_design", p)
        n, ids, group = max(1, min(12, int(p.get("candidates") or 1))), [], new_id()
        for i in range(n):
            seed = self._seed(p, i)
            self.set_job(job, status="generating", stage=f"Version {i + 1} of {n}", progress=i / n)
            t = time.monotonic()
            wav, meta = self.engine.synthesize(self._request("qwen_design", spoken, {**p, "instruct": instruct}, seed, None))
            f, dur, sr = self._take(self.out_dir(p.get("project_id")), f"design-{group}-{i + 1}.wav", wav)
            g = self._insert_generation(kind="design", job_id=job, group_id=group, engine="qwen", model_id="qwen_design", model_file=model["detail"].get("name", ""),
                                        voice_name="", clean_text=text, model_input=json.dumps({"text": spoken, "instruct": instruct}, ensure_ascii=False),
                                        params={"params": p.get("params") or {}, "language": p.get("language", "auto"), "description": identity, "performance": performance,
                                                "session": self.engine.state.get("options"), "reached_limit": meta["reached_limit"]},
                                        seed=seed, file=str(f), duration=dur, sample_rate=sr, project_id=p.get("project_id"), elapsed=time.monotonic() - t)
            ids.append(g["id"])
        return {"generations": ids}

    def tts_plan(self, p: dict[str, Any]) -> dict[str, Any]:
        """The exact model input. The preview in the UI and the real run both use this."""
        kind = p["kind"]
        if kind not in catalog.KINDS or kind == "qwen_design":
            raise EngineError("Choose a speech model.", "input")
        eng = catalog.KINDS[kind]["engine"]
        limit = int(p.get("limit") or self.setting("segment_limit")[eng])
        lex = [] if p.get("skip_lexicon") else self.lexicon(p.get("voice_id"))
        plan = textproc.build(p.get("text") or "", engine=eng, language=p.get("language") or "auto", lexicon=lex, limit=max(60, min(4000, limit)), raw=bool(p.get("raw")))
        if kind == "qwen_base" and (p.get("instruct") or "").strip():
            plan["warnings"].append("The Qwen3 cloning model has no instruction input, so the performance direction is not used.")
        if eng == "qwen" and (p.get("language") or "auto") == "auto":
            plan["warnings"].append("Qwen3-TTS officially supports 10 languages: " + ", ".join(v for k, v in catalog.QWEN_LANGUAGES.items() if k != "auto") + ".")
        plan["instruct"] = p.get("instruct") or "" if kind == "qwen_custom" else ""
        return plan

    def _live(self, job: str, wav: bytes, silence_ms: float, about: float) -> None:
        """Sends a piece of the recording to the window, which can play it before the whole is ready."""
        data, sr = sf.read(io.BytesIO(wav), dtype="int16", always_2d=True)
        bus.emit("live", {"job": job, "sr": sr, "silence": silence_ms / 1000, "about": round(about, 1), "pcm": base64.b64encode(data[:, 0].tobytes()).decode()})

    def _do_tts(self, job: str, p: dict[str, Any]) -> dict[str, Any]:
        kind = p["kind"]
        plan = self.tts_plan(p)
        refs = None if kind == "qwen_custom" else self.conditioning(p["voice_id"], bool(p.get("all_refs")) and kind == "drama3", p.get("ref_id"))
        if kind != "qwen_custom":
            self._request(kind, "check", p, 0, refs)  # reject bad input before a slow model load
        name = self.voice(p["voice_id"])["name"] if p.get("voice_id") else next((s["label"] for s in catalog.PRESET_SPEAKERS if s["id"] == p.get("speaker")), "")
        model = self._load(job, kind, p)
        n, ids, group = max(1, min(8, int(p.get("candidates") or 1))), [], new_id()
        voiced = sum(bool(s["text"]) for s in plan["segments"])
        for c in range(n):
            ids.append(self._say(job, p, plan, refs, model, name, self._seed(p, c), group, live=bool(p.get("live")) and c == 0,  # only the first version is played while it is made
                                 stage=lambda done, c=c: {"progress": (c * voiced + done) / (n * voiced),
                                                          "stage": (f"Version {c + 1} of {n}, " if n > 1 else "") + f"part {done + 1} of {voiced}"},
                                 joining=lambda c=c: {"stage": "Joining the parts", "progress": (c + 1) / n})["id"])
        return {"generations": ids}

    def _say(self, job: str, p: dict[str, Any], plan: dict[str, Any], refs: list[dict[str, Any]] | None, model: dict[str, Any], name: str, seed: int, group: str, *,
             stage: Callable[[int], dict[str, Any]], joining: Callable[[], dict[str, Any]], live: bool = False, out: str = "tts") -> dict[str, Any]:
        """One recording of a text, part by part."""
        kind, segs = p["kind"], plan["segments"]
        voiced = sum(bool(s["text"]) for s in segs)
        gap = 0.0 if p.get("crossfade_ms") else float(self.setting("gap_ms") if p.get("gap_ms") is None else p["gap_ms"])
        about = sum(textproc.estimate_seconds(s["text"]) + (s["pause_after"] + gap) / 1000 for s in segs)
        t, done, gid = time.monotonic(), 0, new_id()
        folder, rows, prev, silence = self.out_dir(p.get("project_id")), [], None, 0.0
        if p.get("fit"):
            rows, seed = self._timed(job, p, segs, refs, seed, folder / "parts", gid, lambda: self.set_job(job, status="generating", **stage(0)))
            segs = []
        for i, s in enumerate(segs):
            row = {"text": s["text"], "pause_after": s["pause_after"], "seed": seed, "file": None, "takes": []}
            silence += segs[i - 1]["pause_after"] + gap if i else 0
            if s["text"]:
                self.set_job(job, status="generating", **stage(done))
                before = [silence]

                def hear(piece: bytes, before: list[float] = before) -> None:
                    self._live(job, piece, before[0], about)
                    before[0] = 0.0
                wav, meta = self.engine.synthesize(self._request(kind, s["text"], p, seed, refs, [prev] if prev and p.get("continuity") else None),
                                                   **({"on_audio": hear} if live and kind == "drama3" else {}))
                if live and kind != "drama3" and voiced > 1:
                    hear(wav)  # Qwen is much faster than speech, so whole parts are quick enough
                silence = 0.0
                f, dur, sr = self._take(folder / "parts", f"{gid}-{i:03d}-0.wav", wav)
                row |= {"file": str(f), "duration": dur, "sample_rate": sr, "reached_limit": meta["reached_limit"],
                        "takes": [{"file": str(f), "seed": seed, "duration": dur}]}
                if kind == "drama3":
                    prev = {"text": s["text"], "audio_path": str(f)}
                done += 1
            rows.append(row)
        self.set_job(job, status="processing", **joining())
        return self._finish_tts(job, gid, group, kind, model, name, p, plan, rows, seed, time.monotonic() - t, out)

    def _timed(self, job: str, p: dict[str, Any], segs: list[dict[str, Any]], refs: list[dict[str, Any]] | None, seed: int, folder: Path, gid: str,
               tell: Callable[[], None]) -> tuple[list[dict[str, Any]], int]:
        """A line that has to last a given time. If the first take is far off, Drama 3 is asked for another pace, and the closest take stays."""
        fit, best = p["fit"], None
        for k in range(3):
            hint = "" if not best or p["kind"] != "drama3" else ("[speaking quickly] ", "[speaking very fast, in a hurry] ")[k - 1] if best[0] > 0 else "[speaking slowly] "
            rows, prev, s_ = [], None, (seed + k * 7919) % 2**31
            for i, s in enumerate(segs):
                row = {"text": s["text"], "pause_after": s["pause_after"], "seed": s_, "file": None, "takes": []}
                if s["text"]:
                    tell()
                    wav, meta = self.engine.synthesize(self._request(p["kind"], hint + s["text"], p, s_, refs, [prev] if prev and p.get("continuity") else None))
                    f, dur, sr = self._take(folder, f"{gid}-{i:03d}-{k}.wav", wav)
                    row |= {"file": str(f), "duration": dur, "sample_rate": sr, "reached_limit": meta["reached_limit"], "takes": [{"file": str(f), "seed": s_, "duration": dur}]}
                    prev = {"text": s["text"], "audio_path": str(f)} if p["kind"] == "drama3" else None
                rows.append(row)
            data, sr = self._join(rows, {**p, "fit": None})
            a, b = audio.speech_span(data, sr)
            off = math.log((b - a) / sr / fit["seconds"])
            if off < 0 and not fit["exact"]:
                off = 0.0  # shorter than its place is fine
            old, best = best, (off, rows, s_) if not best or abs(off) < abs(best[0]) else best
            for r in (rows if best is old else old[1] if old else []):
                if r["file"]:
                    Path(r["file"]).unlink(missing_ok=True)
            limit = math.log(fit["max"])
            if -.1 <= best[0] <= min(.12, limit) or (k and best[0] < -.35) or best[0] > limit + .3:  # another take cannot bridge a big gap
                break
        return best[1], best[2]  # type: ignore[index]

    def _finish_tts(self, job: str, gid: str, group: str, kind: str, model: dict[str, Any], name: str, p: dict[str, Any], plan: dict[str, Any],
                    rows: list[dict[str, Any]], seed: int, elapsed: float, out: str = "tts") -> dict[str, Any]:
        data, sr = self._join(rows, p)
        self.set_job(job, status="saving", stage="Saving")
        f = self.out_dir(p.get("project_id")) / f"speech-{gid}.wav"
        audio.save(f, data, sr)
        keep = {k: p.get(k) for k in ("voice_id", "speaker", "kind", "language", "instruct", "params", "session", "limit", "gap_ms", "crossfade_ms", "continuity", "all_refs",
                                      "ref_id", "raw", "skip_lexicon", "text", "candidates", "seed", "project_id", "line_id", "fit") if p.get(k) is not None}
        return self._insert_generation(id=gid, kind=out, job_id=job, group_id=group, engine=catalog.KINDS[kind]["engine"], model_id=kind,
                                       model_file=model["detail"].get("name", ""), voice_id=p.get("voice_id"), voice_name=name, clean_text=p["text"],
                                       model_input=json.dumps({"segments": [r["text"] for r in rows], "instruct": plan["instruct"]}, ensure_ascii=False),
                                       params={**keep, "session_used": self.engine.state.get("options"), "warnings": plan["warnings"]}, seed=seed, file=str(f),
                                       duration=len(data) / sr, sample_rate=sr, segments=rows, project_id=p.get("project_id"), elapsed=elapsed)

    def _join(self, rows: list[dict[str, Any]], p: dict[str, Any]) -> tuple[np.ndarray, int]:
        gap, xf = p.get("gap_ms"), float(p.get("crossfade_ms") or 0)
        data, sr, spans = audio.assemble(rows, crossfade_ms=xf, gap_ms=0 if xf else float(self.setting("gap_ms") if gap is None else gap))
        for r, (a, b) in zip(rows, spans):
            r["start"], r["end"] = round(a, 4), round(b, 4)
        if f := p.get("fit"):
            data, info = audio.fit(data, sr, f["seconds"], f["max"], f["exact"])
            f |= info
            for r in rows:
                r["start"], r["end"] = (round(min(len(data) / sr, max(0.0, (r[k] - info["cut"]) / info["ratio"])), 4) for k in ("start", "end"))
        return data, sr

    def fit_script(self, script_id: str) -> list[dict[str, Any]]:
        """Brings finished recordings to the lengths that the script asks for now. Nothing is recorded again."""
        with self.fitting:
            doc, lines = self.script_lines(script_id)
            newest, every = self._script_done(script_id)
            todo = []
            for x in lines:
                g = self._chosen(x, newest, every)
                if g and not same_fit(g["params"].get("fit"), x["fit"]):
                    todo.append((g["id"], x["fit"]))

            def one(w: tuple[str, dict[str, Any] | None]) -> dict[str, Any] | None:
                g = self.db.one("SELECT * FROM generations WHERE id=?", (w[0],))
                try:
                    return self.rejoin({**g, "params": {**g["params"], "fit": w[1]}}, g["segments"]) if g else None
                except (audio.AudioError, OSError) as e:
                    log.warning("line not fitted: %s", e)
                    return None
            with ThreadPoolExecutor(4) as pool:
                return [g for g in pool.map(one, todo) if g]

    def _do_segment(self, job: str, p: dict[str, Any]) -> dict[str, Any]:
        """Regenerate a single part or dialogue line. All earlier takes are kept."""
        g = self.db.one("SELECT * FROM generations WHERE id=?", (p["generation_id"],))
        if not g:
            raise KeyError("generation")
        rows, i, gp = g["segments"], int(p["index"]), g["params"]
        if not 0 <= i < len(rows) or not rows[i]["text"]:
            raise EngineError("That part cannot be regenerated.", "input")
        r = rows[i]
        q = {**gp, **(r.get("line") or {}), "reduced": p.get("reduced"), "force": p.get("force")}
        kind, seed = q["kind"], int(p["seed"]) if p.get("seed") is not None else random.SystemRandom().randrange(2**31)
        old, text = r["text"], (p.get("text") or "").strip() or r["text"]
        refs = None if kind == "qwen_custom" else self.conditioning(q["voice_id"], bool(q.get("all_refs")) and kind == "drama3", q.get("ref_id"))
        if p.get("fix"):
            return self._fix(job, g, rows, i, q, kind, seed, refs, p["fix"])
        prev = None
        if kind == "drama3" and gp.get("continuity") and i and rows[i - 1].get("file"):
            prev = [{"text": rows[i - 1]["text"], "audio_path": rows[i - 1]["file"]}]
        self._load(job, kind, q)
        self.set_job(job, status="generating", stage=f"Part {i + 1}", progress=None)
        wav, meta = self.engine.synthesize(self._request(kind, text, q, seed, refs, prev))
        f, dur, sr = self._take(self.out_dir(g["project_id"]) / "parts", f"{g['id']}-{i:03d}-{new_id()[:6]}.wav", wav)
        r["takes"] = [{"text": old, **t} for t in r.get("takes", [])]
        r |= {"text": text, "file": str(f), "duration": dur, "sample_rate": sr, "seed": seed, "reached_limit": meta["reached_limit"],
              "takes": [*r["takes"], {"file": str(f), "seed": seed, "duration": dur, "text": text}]}
        self._retext(g, rows, i, old)
        done = self.rejoin(g, rows)
        return {"generations": [done["id"]], "at": rows[i]["start"]}

    def _retext(self, g: dict[str, Any], rows: list[dict[str, Any]], i: int, old: str) -> None:
        """Transcripts, subtitles and search must follow the edited words."""
        text = rows[i]["text"]
        if text == old:
            return
        shown = rows[i].get("clean")
        rows[i]["clean"] = text
        whole = "\n".join(f"{x['voice_name']}: {x['clean']}" for x in rows) if g["kind"] == "dialogue" else \
            next((g["clean_text"].replace(o, text, 1) for o in (old, shown) if o and o in g["clean_text"]), None) or \
            " ".join(x.get("clean") or x["text"] for x in rows if x["text"])
        self.db.update("generations", g["id"], {"clean_text": whole})
        g["clean_text"] = whole

    def _fix(self, job: str, g: dict[str, Any], rows: list[dict[str, Any]], i: int, q: dict[str, Any], kind: str, seed: int,
             refs: list[dict[str, Any]] | None, fix: dict[str, Any]) -> dict[str, Any]:
        """Says one spot again and puts it into the recording. The rest of the recording keeps its exact sound."""
        r = rows[i]
        plan = splice.plan(r["text"], int(fix["start"]), int(fix["end"]), str(fix.get("text") or ""))
        x, sr = audio.load(Path(r["file"]))
        self._load(job, kind, q)
        eng = catalog.KINDS[kind]["engine"]

        def say(text: str, refs_: list[dict[str, Any]] | None, prev: list[dict[str, str]] | None = None, s: int = seed) -> tuple[np.ndarray, int]:
            wav, _ = self.engine.synthesize(self._request(kind, text, q, s, refs_, prev))
            y, ysr = sf.read(io.BytesIO(wav), dtype="float32", always_2d=True)
            return audio.resample(y.mean(axis=1, keepdims=True), ysr, sr), sr
        steps = [s for s in ("before", "after") if plan[s]]
        near: dict[str, tuple[np.ndarray, int] | None] = {"before": None, "after": None}
        for k, s in enumerate(steps):
            self.set_job(job, status="generating", stage="Finding the word", progress=k / (len(steps) + 1))
            for attempt in range(2):
                y = say(plan[s], refs, s=(seed + attempt * 7919) % 2**31)
                if len(y[0]) / sr < 2.2 * textproc.estimate_seconds(plan[s]) + 1.5:  # a runaway helper would only mislead
                    near[s] = y
                    break
        self.set_job(job, status="generating", stage="Saying it again", progress=len(steps) / (len(steps) + 1))
        # A changed word is spoken in the manner of the old recording. The same word is not, or its mistake would come back.
        changed, long_enough = plan["changed"], len(x) / sr > 3
        prev = [{"text": r["text"], "audio_path": r["file"]}] if changed and eng == "drama3" and len(x) / sr < 30 else None
        mine = [{"path": r["file"], "transcript": textproc.spoken(r["text"]), "id": "take"}] if changed and kind == "qwen_base" and long_enough and len(x) / sr < 30 else refs
        new = say(plan["say"], mine, prev)
        out, (a, b) = splice.repair((x, sr), new, near["before"], near["after"], plan)
        f = self.out_dir(g["project_id"]) / "parts" / f"{g['id']}-{i:03d}-{new_id()[:6]}.wav"
        audio.save(f, out, sr)
        old = r["text"]
        r["takes"] = [{"text": old, **t} for t in r.get("takes", [])]
        r |= {"text": plan["text"], "file": str(f), "duration": len(out) / sr, "seed": seed,
              "takes": [*r["takes"], {"file": str(f), "seed": seed, "duration": len(out) / sr, "text": plan["text"], "fix": [round(a, 3), round(b, 3)]}]}
        self._retext(g, rows, i, old)
        done = self.rejoin(g, rows)
        rate = (done["params"].get("fit") or {}).get("ratio") or 1.0
        a, b = rows[i]["start"] + a / rate, rows[i]["start"] + b / rate
        return {"generations": [done["id"]], "at": round(max(rows[i]["start"], a - 1.5), 3), "fixed": [round(a, 3), round(b, 3)]}

    def rejoin(self, g: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
        data, sr = self._join(rows, g["params"])
        f = Path(g["file"])
        new = f.with_name(f"{g['kind'] if g['kind'] not in ('tts', 'line') else 'speech'}-{g['id']}-{new_id()[:6]}.wav")
        audio.save(new, data, sr)
        self.db.update("generations", g["id"], {"segments": rows, "file": str(new), "duration": len(data) / sr, "sample_rate": sr, "params": g["params"]})
        out = self.db.one("SELECT * FROM generations WHERE id=?", (g["id"],))
        bus.emit("generation", out)
        return out  # type: ignore[return-value]

    def _do_dialogue(self, job: str, p: dict[str, Any]) -> dict[str, Any]:
        lines = [x for x in p["lines"] if (x.get("text") or "").strip()]
        if not lines:
            raise EngineError("Add at least one line with text.", "input")
        for i, x in enumerate(lines):
            if not x.get("voice_id"):
                raise EngineError(f"Line {i + 1} has no speaker.", "input")
        return self._dialogue_native(job, p, lines) if p.get("method") == "native" else self._dialogue_lines(job, p, lines)

    def _dialogue_lines(self, job: str, p: dict[str, Any], lines: list[dict[str, Any]]) -> dict[str, Any]:
        plans = []
        for i, x in enumerate(lines):
            v = self.voice(x["voice_id"])
            kind = x.get("kind") or ("qwen_custom" if v["type"] == "preset" else p.get("kind") or "drama3")
            q = {"kind": kind, "voice_id": x["voice_id"], "speaker": v["preset_speaker"], "text": x["text"], "language": x.get("language") or p.get("language") or "auto",
                 "instruct": x.get("instruct") or "", "params": {**(p.get("params") or {}).get(catalog.KINDS.get(kind, {}).get("engine", ""), {}), **(x.get("params") or {})},
                 "limit": 1200 if kind == "drama3" else 4000}
            try:
                plan = self.tts_plan(q)
                refs = None if kind == "qwen_custom" else self.conditioning(x["voice_id"], ref_id=x.get("ref_id"))
                self._request(kind, "check", q, 0, refs)
            except (EngineError, textproc.TextError) as e:
                raise EngineError(f"Line {i + 1}: {e}", "input") from e
            plans.append((x, v, q, plan, refs))
        t, gid, folder, rows, done = time.monotonic(), new_id(), self.out_dir(p.get("project_id")), [None] * len(plans), 0
        order = sorted(range(len(plans)), key=lambda i: (plans[i][2]["kind"], i))  # one model load per engine
        used, seed0 = {}, self._seed(p)
        for i in order:
            x, v, q, plan, refs = plans[i]
            used[q["kind"]] = self._load(job, q["kind"], {**p, "session": None})["detail"].get("name", "")
            seed = int(x["seed"]) if x.get("seed") is not None else seed0
            self.set_job(job, status="generating", stage=f"Line {done + 1} of {len(plans)}", progress=done / len(plans))
            takes, limit_hit = [], False
            for k, s in enumerate(plan["segments"]):
                if s["text"]:
                    wav, meta = self.engine.synthesize(self._request(q["kind"], s["text"], q, seed, refs))
                    limit_hit |= meta["reached_limit"]
                    takes.append({"file": str(self._take(folder / "parts", f"{gid}-{i:03d}-{k}-raw.wav", wav)[0]), "pause_after": s["pause_after"]})
                elif takes:
                    takes[-1]["pause_after"] += s["pause_after"]
            data, sr, _ = audio.assemble(takes)
            f = folder / "parts" / f"{gid}-{i:03d}-0.wav"
            audio.save(f, data, sr)
            rows[i] = {"text": " ".join(s["text"] for s in plan["segments"] if s["text"]), "clean": x["text"], "line_id": x.get("id"), "voice_id": v["id"], "voice_name": v["name"],
                       "file": str(f), "duration": len(data) / sr, "sample_rate": sr, "seed": seed, "reached_limit": limit_hit,
                       "pause_before": float(x.get("pause_before") or 0), "pause_after": float(x.get("pause_after") or 0),
                       "line": {**{k: q[k] for k in ("kind", "voice_id", "speaker", "language", "instruct", "params")}, "ref_id": x.get("ref_id")}, "takes": [{"file": str(f), "seed": seed, "duration": len(data) / sr}]}
            done += 1
        self.set_job(job, status="processing", stage="Building the timeline", progress=1.0)
        data, sr = self._join(rows, p)  # type: ignore[arg-type]
        f = folder / f"dialogue-{gid}.wav"
        audio.save(f, data, sr)
        g = self._insert_generation(id=gid, kind="dialogue", job_id=job, engine="+".join(sorted({catalog.KINDS[k]["engine"] for k in used})), model_id="+".join(used),
                                    model_file=", ".join(used.values()), voice_name=", ".join(dict.fromkeys(r["voice_name"] for r in rows)),  # type: ignore[index]
                                    clean_text="\n".join(f"{r['voice_name']}: {r['clean']}" for r in rows), params={"method": "lines", "gap_ms": p.get("gap_ms"), "document_id": p.get("document_id")},  # type: ignore[index]
                                    seed=seed0, file=str(f), duration=len(data) / sr, sample_rate=sr, segments=rows, project_id=p.get("project_id"), elapsed=time.monotonic() - t)
        return {"generations": [g["id"]]}

    # ---- scripts ----
    def script_lines(self, script_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """The saved script or book, with the voice and mood of the character filled in for every line."""
        d = self.db.one("SELECT * FROM documents WHERE id=? AND kind IN ('scenario','book')", (script_id,))
        if not d:
            raise EngineError("This script no longer exists.", "input")
        doc = {**d["data"], "project_id": d["project_id"]}
        cast = {c["name"].lower(): c for c in doc.get("cast") or []}
        out, lines, reader = [], doc.get("lines") or [], {}
        if d["kind"] == "book":  # the narrator reads for every character without a voice of its own
            part = {c["id"]: i for i, c in enumerate(doc.get("chapters") or []) if not c.get("skip")}
            lines, reader = [{**x, "part": part[x["ch"]]} for x in lines if x.get("ch") in part], cast.get("") or {}
        for x in lines:
            c = cast.get(x["who"].lower()) or {}
            c = c if c.get("voice_id") else reader
            out.append({**x, "fit": line_fit(doc, x), "voice_id": c.get("voice_id"), "ref_id": None if x.get("ref_id") == "-" else x.get("ref_id") or c.get("ref_id")})  # "-" is the normal mood
        return doc, out

    def _script_done(self, script_id: str) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
        """The newest recording of every line, and all of them by id."""
        rows = self.db.all("SELECT id,job_id,voice_id,clean_text,params,created FROM generations WHERE group_id=? AND kind='line' ORDER BY created, rowid", (script_id,))
        return {r["params"].get("line_id"): r for r in rows}, {r["id"]: r for r in rows}

    @staticmethod
    def _chosen(x: dict[str, Any], newest: dict[str, dict[str, Any]], every: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
        """The recording that a line uses: the newest, unless the user went back to an earlier one after it was made."""
        g = newest.get(x["id"])
        return every.get(x.get("use"), g) if g and g["created"] <= (x.get("use_at") or 0) else g

    def _do_script(self, job: str, p: dict[str, Any]) -> dict[str, Any]:
        """Records the lines of a script one after another. Every line is saved at once, so a stopped job loses nothing.

        `lines` limits the job to some lines, `chapters` to parts of a book, and `seconds` to about that much new sound. `again` records them even if they are ready."""
        sid, only, parts, before = p["script_id"], None if p.get("lines") is None else set(p["lines"]), p.get("chapters"), self.job(job)["result"] or {}
        limit, unit, said = float(p.get("seconds") or 0), "Passage" if p.get("book") else "Line", 0.0
        failed: dict[str, str] = {e["line"]: e["error"] for e in before.get("errors", [])}
        made: list[str] = list(before.get("generations", []))
        for g in made if limit else ():
            said += (self.db.one("SELECT duration FROM generations WHERE id=?", (g,)) or {"duration": 0})["duration"]
        speaks = functools.lru_cache(None)(lambda text: bool(textproc.spoken(text)))  # a book asks thousands of times
        while not limit or said < limit:
            doc, lines = self.script_lines(sid)  # read again every time, so edits made meanwhile count
            newest, every = self._script_done(sid)

            def ready(x: dict[str, Any]) -> bool:
                g = newest.get(x["id"])
                if not g or (p.get("again") and g["job_id"] != job):
                    return False
                if g["job_id"] != job:
                    g = self._chosen(x, newest, every) or g
                return bool(p.get("again") or g["voice_id"] == x["voice_id"] and g["params"].get("ref_id") == x["ref_id"]
                            and x["text"] in (g["params"].get("text"), g["clean_text"]))
            wanted = [x for x in lines if x["voice_id"] and speaks(x["text"]) and (only is None or x["id"] in only) and (parts is None or x.get("ch") in parts)]
            todo = [x for x in wanted if x["id"] not in failed and not ready(x)]
            if not todo:
                break
            if len(wanted) > 1 and self.db.one("SELECT 1 one FROM jobs WHERE status='pending' AND batch=0 AND (type!='script' OR json_array_length(payload,'$.lines')=1) LIMIT 1"):
                self.set_job(job, result={"errors": [{"line": k, "error": e} for k, e in failed.items()], "generations": made})
                raise Later
            kinds, by_voice = {}, {}
            for x in todo:
                if (v := x["voice_id"]) not in by_voice:
                    try:
                        by_voice[v] = self.line_kind(v, doc.get("kind") or "drama3"), ""
                    except (EngineError, KeyError) as e:
                        by_voice[v] = None, str(e) if isinstance(e, EngineError) else "This voice no longer exists."
                kind, error = by_voice[v]
                if kind:
                    kinds[x["id"]] = kind
                else:
                    failed[x["id"]] = error
            todo = [x for x in todo if x["id"] in kinds]
            if not todo:
                continue
            # One model at a time: lines for the loaded one come first. A book is recorded chapter by chapter.
            loaded = self.engine.state.get("kind")
            x = min(todo, key=lambda y: (y.get("part", 0), kinds[y["id"]] != loaded, kinds[y["id"]]))
            kind, v = kinds[x["id"]], self.voice(x["voice_id"])
            q = {"kind": kind, "voice_id": x["voice_id"], "speaker": v["preset_speaker"], "ref_id": x["ref_id"], "text": x["text"], "language": doc.get("language") or "auto", "continuity": True,
                 "params": {**(v["params"] if catalog.KINDS[kind]["engine"] == catalog.KINDS.get(v["engine"] or kind, {}).get("engine") else {}), **((doc.get("params") or {}).get(catalog.KINDS[kind]["engine"]) or {})},
                 "project_id": doc.get("project_id"), "line_id": x["id"], "fit": x["fit"], "reduced": p.get("reduced"), "force": p.get("force")}
            done = len(wanted) - len(todo)
            state = {"now": x["id"], "errors": [{"line": k, "error": e} for k, e in failed.items()], "generations": made}
            try:
                plan = self.tts_plan(q)
                refs = None if kind == "qwen_custom" else self.conditioning(x["voice_id"], ref_id=x["ref_id"])
                self._request(kind, "check", q, 0, refs)
                model = self._load(job, kind, q)
                step = {"stage": f"{unit} {done + 1} of {len(wanted)}", "progress": min(1.0, said / limit) if limit else done / len(wanted)}
                self.set_job(job, result=state)
                g = self._say(job, q, plan, refs, model, v["name"], self._seed({"seed": doc.get("seed")}), sid, stage=lambda _: step, joining=lambda: step, live=bool(p.get("live")) and not x["fit"], out="line")
                made.append(g["id"])
                said += g["duration"]
            except (EngineError, textproc.TextError, audio.AudioError, FileNotFoundError) as e:
                if getattr(e, "kind", "input") not in ("input", "engine"):
                    self.set_job(job, result=state)
                    raise  # no memory, no model or a crash would hit every line
                log.warning("script line failed: %s", e)
                failed[x["id"]] = str(e)
                if len(failed) >= 5 and not made:
                    raise EngineError(str(e), getattr(e, "kind", "input")) from e
        if failed and not made and len(failed) == len(wanted) == 1:
            raise EngineError(next(iter(failed.values())), "input")
        return {"generations": made, "errors": [{"line": k, "error": e} for k, e in failed.items()]}

    def book_parts(self, book_id: str, chapters: list[str]) -> list[dict[str, Any]]:
        """Finished recordings of the chosen chapters in reading order, with the silence before each of them."""
        doc, lines = self.script_lines(book_id)
        newest, every = self._script_done(book_id)
        files = {r["id"]: r for r in self.db.all("SELECT id,file,duration FROM generations WHERE group_id=? AND kind='line'", (book_id,))}
        out = []
        for c in doc.get("chapters") or []:
            if c["id"] not in chapters:
                continue
            row: list[dict[str, Any]] = []
            last = None
            for x in (x for x in lines if x["ch"] == c["id"]):
                g = self._chosen(x, newest, every)
                if g and x["voice_id"] and os.path.exists(files[g["id"]]["file"]):
                    row.append({"file": files[g["id"]]["file"], "dur": files[g["id"]]["duration"], "pause_before": book.silence(x, last, float(doc.get("gap_ms") or 0)), "g": g["id"], "line": x["id"], "who": x["who"], "text": textproc.spoken(x["text"])})
                    last = x
            if row:
                out.append({"id": c["id"], "title": c.get("title") or "", "files": row})
        return out

    # ---- timeline editor ----
    def timeline_parts(self, origin: dict[str, Any]) -> list[dict[str, Any]]:
        """Recordings that a book chapter or a script consists of now, in order."""
        if origin["kind"] == "book":
            found = self.book_parts(origin["id"], [origin["chapter"]])
            return [{**f, "pause": f["pause_before"] / 1000} for f in found[0]["files"]] if found else []
        doc, lines = self.script_lines(origin["id"])
        newest, every = self._script_done(origin["id"])
        files = {r["id"]: r for r in self.db.all("SELECT id,file,duration FROM generations WHERE group_id=? AND kind='line'", (origin["id"],))}
        out = []
        for x in lines:
            g = self._chosen(x, newest, every)
            if g and x["voice_id"] and os.path.exists(files[g["id"]]["file"]):
                out.append({"file": files[g["id"]]["file"], "dur": files[g["id"]]["duration"], "at": x.get("start"), "pause": float(doc.get("gap_ms") or 0) / 1000 if out else 0, "g": g["id"], "line": x["id"], "who": x["who"], "text": textproc.spoken(x["text"])})
        return out

    def timeline(self, id_: str, origin: dict[str, Any] | None = None) -> tuple[dict[str, Any], dict[str, int], bool]:
        """A saved timeline, or a new one laid out from its recordings. Returns the timeline, what changed since it was saved, and whether it was saved before."""
        row = self.db.one("SELECT * FROM documents WHERE id=? AND kind='montage'", (id_,))
        doc = {**row["data"], "name": row["name"]} if row else {}
        origin = doc.get("origin") or origin
        changes = {"changed": 0, "added": 0, "removed": 0}
        if origin and origin["kind"] in ("book", "script"):
            try:
                parts = self.timeline_parts(origin)
            except EngineError:
                if not row:
                    raise
                parts = None  # the book was deleted, but the edit is still here
            if row and parts:
                changes = montage.sync(doc, parts, follow=all(p.get("at") is None for p in parts))
            elif not row:
                if not parts:
                    raise EngineError("Record something first, then edit it here.", "input")
                doc = {**montage.lay(parts, origin.get("name") or ""), "origin": origin}
        elif origin and not row:
            g = self.db.one("SELECT * FROM generations WHERE id=?", (origin["id"],))
            if not g:
                raise EngineError("This recording no longer exists.", "input")
            said = [s for s in g["segments"] if s.get("text") and s.get("end", 0) > s.get("start", 0)] if g["kind"] == "dialogue" else []
            whole = {"file": g["file"], "dur": g["duration"], "who": g["voice_name"], "text": g["clean_text"], "g": g["id"], "at": 0}
            doc = {**montage.lay([{**whole, "a": s["start"], "dur": s["end"] - s["start"], "at": s["start"], "who": s.get("voice_name") or "", "text": s.get("clean") or s["text"]} for s in said] if len(said) > 1 else [whole],
                                 g["voice_name"] or g["clean_text"][:60]), "origin": origin}
        elif not row:
            raise EngineError("This edit no longer exists.", "input")
        for c in doc["clips"]:  # fixing a word gives a recording a new file
            if c.get("g") and not c.get("line") and not os.path.exists(c["src"]):
                g = self.db.one("SELECT file FROM generations WHERE id=?", (c["g"],))
                c["src"] = g["file"] if g else c["src"]
        return doc, changes, bool(row)

    def edited_chapters(self, book_id: str) -> dict[str, str]:
        """Chapters with an edit on the timeline, and its id."""
        start = f"m-{book_id}-"
        return {r["id"][len(start):]: r["id"] for r in self.db.all("SELECT id FROM documents WHERE kind='montage' AND substr(id,1,?)=?", (len(start), start))}

    def line_kind(self, voice_id: str, wish: str) -> str:
        """The chosen model, or the one that fits when this voice cannot use it."""
        v = self.voice(voice_id)
        if v["type"] == "preset":
            return "qwen_custom"
        m = next((r for r in v["refs"] if r["is_master"]), None)
        return "qwen_base" if wish == "drama3" and m and not (m["transcript"] or "").strip() else wish

    def native_scene(self, p: dict[str, Any], lines: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]], dict[str, int], list[str]]:
        cast: dict[str, int] = {}
        refs, text, notes = [], "", []
        for x in lines:
            if x["voice_id"] not in cast:
                if len(cast) == 16:
                    raise EngineError("Drama 3 supports up to 16 speakers in one scene.", "input")
                cast[x["voice_id"]] = len(cast)
                refs.append({**self.conditioning(x["voice_id"])[0], "speaker": cast[x["voice_id"]]})
            plan = self.tts_plan({"kind": "drama3", "voice_id": x["voice_id"], "text": x["text"], "limit": 4000})
            text += f"<|speaker:{cast[x['voice_id']]}|>" + " ".join(s["text"] for s in plan["segments"] if s["text"])
            if x.get("pause_before") or x.get("pause_after") or any(s["pause_after"] for s in plan["segments"]):
                notes.append("Exact pauses do not apply to a native scene. The model decides the timing.")
        if len(cast) > 3:
            notes.append("The official server keeps scenes to three speakers per part. Larger casts may be less reliable.")
        return text, refs, cast, list(dict.fromkeys(notes))

    def _dialogue_native(self, job: str, p: dict[str, Any], lines: list[dict[str, Any]]) -> dict[str, Any]:
        text, refs, _, notes = self.native_scene(p, lines)
        params = (p.get("params") or {}).get("drama3") or {}
        seed = self._seed(p)
        req = drama_request(text, params, seed=seed, refs=refs, multi=True)
        model = self._load(job, "drama3", {**p, "session": None})
        self.set_job(job, status="generating", stage="Performing the whole scene", progress=None)
        t = time.monotonic()
        wav, meta = self.engine.synthesize(req)
        gid = new_id()
        f, dur, sr = self._take(self.out_dir(p.get("project_id")), f"dialogue-{gid}.wav", wav)
        names = list(dict.fromkeys(self.voice(x["voice_id"])["name"] for x in lines))
        g = self._insert_generation(id=gid, kind="dialogue", job_id=job, engine="drama3", model_id="drama3", model_file=model["detail"].get("name", ""), voice_name=", ".join(names),
                                    clean_text="\n".join(f"{self.voice(x['voice_id'])['name']}: {x['text']}" for x in lines), model_input=json.dumps({"text": text}, ensure_ascii=False),
                                    params={"method": "native", "warnings": notes, "params": params, "reached_limit": meta["reached_limit"], "document_id": p.get("document_id")},
                                    seed=seed, file=str(f), duration=dur, sample_rate=sr, project_id=p.get("project_id"), elapsed=time.monotonic() - t)
        return {"generations": [g["id"]]}

    def _do_reference(self, job: str, p: dict[str, Any]) -> dict[str, Any]:
        """Generate reference clips for a voice from its own master recording. Results wait for the user's approval."""
        kind, scripts = p.get("kind") or "qwen_base", p["scripts"]
        refs = self.conditioning(p["voice_id"])
        v = self.voice(p["voice_id"])
        for s in scripts:
            textproc.build(s["text"], engine=catalog.KINDS[kind]["engine"], limit=8000)
        model, ids = self._load(job, kind, p), []
        for i, s in enumerate(scripts):
            self.set_job(job, status="generating", stage=f"Clip {i + 1} of {len(scripts)}", progress=i / len(scripts))
            seed, t = self._seed(p, i), time.monotonic()
            built = textproc.build(s["text"], engine=catalog.KINDS[kind]["engine"], limit=8000)
            text = " ".join(x["text"] for x in built["segments"])
            wav, meta = self.engine.synthesize(self._request(kind, text, p, seed, refs))
            gid = new_id()
            f, dur, sr = self._take(self.out_dir(None), f"reference-{gid}.wav", wav)
            ids.append(self._insert_generation(id=gid, kind="reference", job_id=job, engine=catalog.KINDS[kind]["engine"], model_id=kind, model_file=model["detail"].get("name", ""),
                                               voice_id=v["id"], voice_name=v["name"], clean_text=textproc.spoken(s["text"]), model_input=json.dumps({"text": text}, ensure_ascii=False),
                                               params={"style": s.get("style", "neutral"), "language": p.get("language", "auto"), "params": p.get("params") or {}, "reached_limit": meta["reached_limit"]},
                                               seed=seed, file=str(f), duration=dur, sample_rate=sr, elapsed=time.monotonic() - t)["id"])
        return {"generations": ids}

    def _do_loadtest(self, job: str, p: dict[str, Any]) -> dict[str, Any]:
        """Really loads the weights and synthesizes a moment of audio, then records the outcome."""
        m = self.install(p["install_id"])
        kind, eng, exe = m["component"], catalog.KINDS[m["component"]]["engine"], self.active("engine")
        if not exe:
            raise EngineError("Install or select the speech engine first.", "setup")
        self.set_job(job, status="loading", stage=f"Loading {m['detail'].get('name')}")
        tone = self.cfg.dir("cache") / "load-test.wav"
        t0 = time.monotonic()
        try:
            self.engine.load(exe, m, self.setting(f"session.{eng}") or {}, force=bool(p.get("force")))
            ref = None
            if kind == "qwen_base":  # any signal will do, because only loading and decoding are tested
                x = np.arange(24000 * 2) / 24000
                audio.save(tone, (0.2 * np.sign(np.sin(2 * np.pi * 140 * x)) * np.abs(np.sin(2 * np.pi * 3 * x))).astype(np.float32)[:, None], 24000)
                ref = [{"path": str(tone), "transcript": ""}]
            q = {"instruct": "A clear, neutral adult voice.", "speaker": "ryan", "params": {"max_tokens": 40}}
            wav, _ = self.engine.synthesize(self._request(kind, "This is a load test.", q, 1, ref))
            if len(wav) < 5000:
                raise EngineError("The model loaded but returned almost no audio.")
        except (EngineError, OSError) as e:
            if getattr(e, "kind", "") not in ("vram", "oom", "setup"):
                m["detail"]["message"] = f"The load test failed: {str(e)[:300]}"
                self.db.run("UPDATE installs SET status='failed', detail=?, checked=? WHERE id=?", (json.dumps(m["detail"], ensure_ascii=False), now(), m["id"]))
                bus.emit("models", None)
            raise
        finally:
            tone.unlink(missing_ok=True)
        m["detail"] |= {"message": f"Load test passed in {time.monotonic() - t0:.0f} s.", "tested": now()}
        self.db.run("UPDATE installs SET status='ready', detail=?, checked=? WHERE id=?", (json.dumps(m["detail"], ensure_ascii=False), now(), m["id"]))
        bus.emit("models", None)
        return {"install_id": m["id"]}

    # ---- helpers outside the GPU queue ----
    def transcribe(self, file: Path, language: str) -> dict[str, Any]:
        s = self.stt()
        if not s["runtime"] or not s["model"]:
            raise EngineError("Speech-to-text is optional and not set up yet. Install it on the Models page.", "setup")
        r = system.run([sys.executable, "-I", str(Path(__file__).with_name("stt_worker.py")), s["runtime"], s["model"]["path"], str(file), language or "auto"], timeout=900)
        if r.returncode:
            raise EngineError("Transcription failed: " + r.stderr.strip()[-400:])
        return json.loads(r.stdout.strip().splitlines()[-1])

    def move_dir(self, category: str, target: Path) -> dict[str, Any]:
        """Copy, verify, switch. The old folder stays until the user removes it."""
        if category not in CATEGORIES:
            raise ValueError("Unknown category.")
        if self.current or any(d["status"] in ("queued", "downloading", "verifying", "installing") for d in self.downloads.items.values()):
            raise ValueError("Wait until running jobs and downloads have finished.")
        old, target = self.cfg.dir(category).resolve(), target.resolve()
        if target == old or target.is_relative_to(old) or old.is_relative_to(target):
            raise ValueError("Choose a folder outside the current one.")
        if target.exists() and any(target.iterdir()):
            raise ValueError("Choose an empty or new folder.")
        size = system.folder_size(old)
        target.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(target).free < size * 1.02:
            raise ValueError("There is not enough free space on that drive.")
        self.engine.stop()
        shutil.copytree(old, target, dirs_exist_ok=True)
        if system.folder_size(target) != size and category != "logs":
            raise ValueError("The copy does not match the original, so nothing was changed.")
        with self.db.tx():
            for table, col in (("generations", "file"), ("installs", "path"), ("projects", "folder")):
                self.db.run(f"UPDATE {table} SET {col}=? || substr({col}, ?) WHERE substr({col},1,?)=? COLLATE NOCASE",
                            (str(target), len(str(old)) + 1, len(str(old)) + 1, str(old) + os.sep))
            a, b = json.dumps(str(old) + os.sep, ensure_ascii=False)[1:-1], json.dumps(str(target) + os.sep, ensure_ascii=False)[1:-1]
            self.db.run("UPDATE generations SET segments=replace(segments, ?, ?)", (a, b))
            self.db.run("UPDATE documents SET data=replace(data, ?, ?)", (a, b))
        self.cfg.set_dir(category, target)
        if category == "logs":
            setup_logging(target)
        self.apply_ffmpeg()
        log.info("folder moved", extra={"data": {"category": category, "from": str(old), "to": str(target)}})
        return {"old": str(old), "new": str(target), "size": size}
