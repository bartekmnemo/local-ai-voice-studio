"""Consent-gated, resumable, checksum-verified component downloads."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable

from . import catalog, system
from .core import log, new_id

UA = {"User-Agent": "local-voice-app"}
CHUNK = 1 << 20


class Stop(Exception):
    pass


def resolve_files(component: dict[str, Any]) -> list[dict[str, Any]]:
    """File list with sizes. For Hugging Face snapshots the list is read from the official API when the user asks."""
    if "hf" not in component:
        return component["files"]
    repo, rev = component["hf"]["repo"], component["hf"]["revision"]
    with urllib.request.urlopen(urllib.request.Request(f"https://huggingface.co/api/models/{repo}/revision/{rev}?blobs=true", headers=UA), timeout=20) as r:
        info = json.load(r)
    return [{"name": s["rfilename"], "size": s["size"], "sha256": (s.get("lfs") or {}).get("sha256"),
             "url": f"https://huggingface.co/{repo}/resolve/{info['sha']}/{s['rfilename']}"}
            for s in info["siblings"] if s["rfilename"] in ("config.json", "model.bin", "tokenizer.json", "vocabulary.json", "vocabulary.txt", "preprocessor_config.json")]


def safe_extract(archive: Path, target: Path, check: Callable[[], None]) -> None:
    root = target.resolve()
    with zipfile.ZipFile(archive) as z:
        if sum(i.file_size for i in z.infolist()) > 20_000_000_000:
            raise ValueError("The archive is unreasonably large.")
        for i in z.infolist():
            out = (root / i.filename).resolve()
            if not out.is_relative_to(root):
                raise ValueError("The archive contains an unsafe path.")
            check()
            if i.is_dir():
                out.mkdir(parents=True, exist_ok=True)
                continue
            out.parent.mkdir(parents=True, exist_ok=True)
            with z.open(i) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst, CHUNK)


class Downloads:
    def __init__(self, emit: Callable[[str, Any], None], done: Callable[[dict[str, Any], Path], None]) -> None:
        self.emit, self.done = emit, done
        self.items: dict[str, dict[str, Any]] = {}
        self.flags: dict[str, str] = {}
        self.lock = threading.Lock()

    def list(self) -> list[dict[str, Any]]:
        return [dict(v) for v in self.items.values()]

    def start(self, component_id: str, folder: Path) -> dict[str, Any]:
        comp = catalog.BY_ID[component_id]
        with self.lock:
            for d in self.items.values():
                if d["component"] == component_id and d["status"] in ("downloading", "verifying", "installing", "queued"):
                    raise ValueError("This component is already downloading.")
            files = resolve_files(comp)
            total = sum(f["size"] for f in files) or comp.get("approx_size", 0)
            folder.mkdir(parents=True, exist_ok=True)
            present = sum(p.stat().st_size for f in files for p in (folder / f["name"], folder / (f["name"] + ".part")) if p.exists())
            need = (total - present) * (2.4 if any(f.get("unzip") for f in files) else 1.02)
            free = shutil.disk_usage(folder).free
            if free < need:
                raise ValueError(f"Not enough space: this needs {need / 1e9:.1f} GB and {free / 1e9:.1f} GB is free on that drive.")
            id_ = new_id()
            self.items[id_] = {"id": id_, "component": component_id, "label": comp["label"], "folder": str(folder), "total": total, "done": 0,
                               "speed": 0.0, "eta": None, "status": "queued", "file": "", "error": None, "started": time.time(), "names": [f["name"] for f in files]}
        threading.Thread(target=self._run, args=(id_, comp, files, folder), daemon=True).start()
        return dict(self.items[id_])

    def control(self, id_: str, action: str) -> dict[str, Any]:
        item = self.items[id_]
        if action == "resume":
            if item["status"] in ("paused", "failed"):
                del self.items[id_]
                self.flags.pop(id_, None)
                return self.start(item["component"], Path(item["folder"]))
        elif action in ("pause", "cancel"):
            if item["status"] in ("paused", "failed") and action == "cancel":
                self._discard(item)
                self._put(id_, status="cancelled")
            else:
                self.flags[id_] = action
        elif action == "dismiss" and item["status"] in ("completed", "cancelled", "failed"):
            del self.items[id_]
            self.emit("downloads", self.list())
        return dict(self.items.get(id_, item))

    def stop_all(self) -> None:
        for i, d in self.items.items():
            if d["status"] in ("queued", "downloading", "verifying", "installing"):
                self.flags[i] = "pause"

    def _put(self, id_: str, **kw: Any) -> None:
        if id_ in self.items:
            self.items[id_].update(kw)
            self.emit("downloads", self.list())

    def _check(self, id_: str) -> None:
        if id_ in self.flags:
            raise Stop(self.flags[id_])

    def _wait(self, id_: str) -> None:
        """One file at a time: side by side, a fast server starves the slow ones until they time out."""
        while any(d["status"] in ("queued", "downloading", "verifying") for d in list(self.items.values())[:list(self.items).index(id_)]):
            self._check(id_)
            time.sleep(0.2)
        self._check(id_)

    def _discard(self, item: dict[str, Any]) -> None:
        # Only this component's own partial files: other downloads may share the folder.
        for name in item["names"]:
            (Path(item["folder"]) / (name + ".part")).unlink(missing_ok=True)

    def _run(self, id_: str, comp: dict[str, Any], files: list[dict[str, Any]], folder: Path) -> None:
        try:
            self._wait(id_)
            base = 0
            for f in files:
                self._fetch(id_, f, folder, base)
                base += f["size"]
            if comp.get("pip"):
                self._pip(id_, comp, folder)
            for f in files:
                if f.get("unzip"):
                    self._put(id_, status="installing", file=f["name"], speed=0, eta=None)
                    safe_extract(folder / f["name"], folder, lambda: self._check(id_))
            for f in files:
                if f.get("unzip"):
                    (folder / f["name"]).unlink(missing_ok=True)
            self.done(comp, folder)
            self._put(id_, status="completed", done=self.items[id_]["total"], speed=0, eta=None, file="")
            log.info("component installed", extra={"data": {"component": comp["id"], "folder": str(folder)}})
        except Stop as s:
            cancel = str(s) == "cancel"
            if cancel:
                self._discard(self.items[id_])
            self._put(id_, status="cancelled" if cancel else "paused", speed=0, eta=None)
        except Exception as e:  # shown to the user, and resumable
            log.exception("download failed")
            self._put(id_, status="failed", error=str(e) or type(e).__name__, speed=0, eta=None)

    def _fetch(self, id_: str, f: dict[str, Any], folder: Path, base: int) -> None:
        final, part = folder / f["name"], folder / (f["name"] + ".part")
        final.parent.mkdir(parents=True, exist_ok=True)
        if final.exists() and final.stat().st_size == f["size"]:
            self._put(id_, status="verifying", file=f["name"], done=base)
            if not f.get("sha256") or self._hash(id_, final, base).hexdigest() == f["sha256"]:
                return
            raise ValueError(f"{f['name']} already exists but its checksum is wrong. Move or rename that file, then retry.")
        if final.exists():
            raise ValueError(f"A different {f['name']} already exists in that folder. It was left untouched. Choose another folder.")
        for attempt in range(6):
            self._check(id_)
            have = part.stat().st_size if part.exists() else 0
            if have > f["size"]:
                part.unlink()
                have = 0
            digest = hashlib.sha256()
            if have:
                self._put(id_, status="verifying", file=f["name"], done=base)
                digest = self._hash(id_, part, base)
            try:
                if have < f["size"]:
                    self._stream(id_, f, part, have, base, digest)
                break
            except (urllib.error.URLError, OSError, TimeoutError) as e:
                if isinstance(e, urllib.error.HTTPError) and e.code in (401, 403, 404):
                    raise
                if attempt == 5:
                    raise
                for _ in range(2 ** attempt * 2):
                    self._check(id_)
                    time.sleep(0.5)
        if part.stat().st_size != f["size"]:
            raise ValueError(f"{f['name']} has the wrong size after download.")
        if f.get("sha256") and digest.hexdigest() != f["sha256"]:
            part.unlink()
            raise ValueError(f"The checksum of {f['name']} did not match, so the file was removed. Retry the download.")
        os.replace(part, final)

    def _hash(self, id_: str, path: Path, base: int) -> "hashlib._Hash":
        h, n, last = hashlib.sha256(), 0, 0.0
        with open(path, "rb") as fh:
            while b := fh.read(CHUNK * 4):
                h.update(b)
                n += len(b)
                self._check(id_)
                if time.monotonic() - last > 0.4:
                    last = time.monotonic()
                    self._put(id_, done=base + n)
        return h

    def _stream(self, id_: str, f: dict[str, Any], part: Path, have: int, base: int, digest: Any) -> None:
        headers = dict(UA)
        if have:
            headers["Range"] = f"bytes={have}-"
        with urllib.request.urlopen(urllib.request.Request(f["url"], headers=headers), timeout=30) as r:
            if have and r.status != 206:
                part.unlink()
                raise OSError("The server cannot resume, so the file starts again.")
            window = [(time.monotonic(), have)]
            with open(part, "ab" if have else "wb") as out:
                self._put(id_, status="downloading", file=f["name"], done=base + have)
                while b := r.read(CHUNK):
                    out.write(b)
                    digest.update(b)
                    have += len(b)
                    self._check(id_)
                    t = time.monotonic()
                    if t - window[-1][0] > 0.4:
                        window = [w for w in window if t - w[0] < 8] + [(t, have)]
                        speed = (have - window[0][1]) / max(t - window[0][0], 1e-3)
                        left = self.items[id_]["total"] - base - have
                        self._put(id_, done=base + have, speed=speed, eta=left / speed if speed > 0 else None)
        if have < f["size"]:
            raise OSError("The connection closed early.")

    def _pip(self, id_: str, comp: dict[str, Any], folder: Path) -> None:
        """Installs into its own folder. The app's Python and any global Python stay unchanged."""
        self._put(id_, status="installing", file=comp["pip"][0])
        cmd = [sys.executable, "-I", "-m", "pip", "install", "--no-input", "--disable-pip-version-check", "--only-binary=:all:", "--upgrade", "--target", str(folder), *comp["pip"]]
        p = system.spawn(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        tail: list[str] = []

        def pump() -> None:
            assert p.stdout
            for raw in p.stdout:
                line = raw.decode("utf-8", "replace").strip()
                if line:
                    tail.append(line)
                    self._put(id_, file=line[:90])
        t = threading.Thread(target=pump, daemon=True)
        t.start()
        while p.poll() is None:
            if id_ in self.flags:
                p.kill()
                raise Stop(self.flags[id_])
            time.sleep(0.2)
        t.join(5)
        if p.returncode:
            raise RuntimeError("pip failed: " + " ".join(tail[-4:])[-500:])
