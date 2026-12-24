"""Inference worker: one isolated audio.cpp server process per loaded model and configuration."""
from __future__ import annotations

import base64
import collections
import http.client
import json
import re
import secrets
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import system
from .catalog import BY_ID, KINDS, QWEN_LANGUAGES
from .core import log
from .textproc import estimate_seconds

OOM = re.compile(r"out of memory|failed to allocate|insufficient_memory|ErrorOutOfMemory|unable to allocate|not enough memory|alloc.{0,20}failed", re.I)
FRAMES_PER_SECOND = {"qwen": 12.5, "drama3": 21.54}


class EngineError(RuntimeError):
    def __init__(self, message: str, kind: str = "engine") -> None:
        super().__init__(message)
        self.kind = kind


class Cancelled(Exception):
    pass


def auto_cpu_layers(model: dict[str, Any], total_mb: float | None) -> int:
    """audio.cpp's documented starting points for 16 and 24 GB cards. Everything below 16 GB is untested upstream."""
    pkg = BY_ID.get(model["detail"].get("package") or "", {})
    layers = pkg.get("cpu_layers", {"16": 24, "24": 4})
    gb = (total_mb or 0) / 1024
    if gb >= 31:
        return 0
    if gb >= 23:
        return layers["24"]
    if gb >= 15:
        return layers["16"]
    return min(40, layers["16"] + (10 if gb >= 11 else 16))


class Engine:
    def __init__(self, on_state: Callable[[dict[str, Any]], None], log_dir: Callable[[], Path], work_dir: Callable[[], Path]) -> None:
        self.on_state, self.log_dir, self.work_dir = on_state, log_dir, work_dir
        self.proc: subprocess.Popen | None = None
        self.port = 0
        self.signature: tuple | None = None
        self.state: dict[str, Any] = {"status": "unloaded", "model": None, "kind": None, "progress": None}
        self.tail: collections.deque[str] = collections.deque(maxlen=60)
        self.cancel_event = threading.Event()
        self.last_used = time.monotonic()
        self.busy = False
        self.lock = threading.RLock()
        self.cfg_file: Path | None = None

    def _set(self, **kw: Any) -> None:
        self.state = {**self.state, **kw}
        self.on_state(self.state)

    # -- lifecycle --
    def session_options(self, engine: str, model: dict[str, Any], s: dict[str, Any], reduced: bool, backend: str) -> dict[str, Any]:
        gpu = (system.gpus() or [None])[0]
        if engine == "qwen":
            o: dict[str, Any] = {"qwen3_tts.perf_mode": s.get("perf_mode", "cuda_perf") if backend == "cuda" else "off",
                                 "qwen3_tts.activation_type": s.get("activation_type", "f32"),
                                 "qwen3_tts.mem_saver": bool(s.get("mem_saver")) or reduced}
            if s.get("attention", "preset") != "preset":
                o["qwen3_tts.attention"] = s["attention"]
            return o
        layers = int(s.get("cpu_expert_layers", -1))
        if layers < 0:
            layers = auto_cpu_layers(model, gpu["total_mb"] if gpu else None)
            layers += bool(layers)  # live sound needs 430 MB more, and one layer on the processor gives it back
        if reduced:
            layers = min(40, layers + 8)
        return {"moe_cpu_expert_layers": layers,
                "fish_drama3.context_length": min(int(s.get("context_length", 4096)), 2048) if reduced else int(s.get("context_length", 4096)),
                "fish_drama3.perf_mode": s.get("perf_mode", "cuda_perf") if backend == "cuda" else "off",
                "fish_drama3.codec_backend": s.get("codec_backend", "same")}

    def load(self, exe: dict[str, Any], model: dict[str, Any], session: dict[str, Any], *, reduced: bool = False, force: bool = False) -> None:
        kind = model["component"]
        engine, family = KINDS[kind]["engine"], KINDS[kind]["family"]
        backend = exe["detail"].get("backend", "cpu")
        options = self.session_options(engine, model, session, reduced, backend)
        sig = (exe["path"], model["path"], json.dumps(options, sort_keys=True))
        with self.lock:
            if self.proc and self.proc.poll() is None and self.signature == sig:
                return
            self.stop()
            if backend == "cuda" and not force:
                self._check_vram(engine, model)
            self.tail.clear()
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                self.port = s.getsockname()[1]
            cfg = {"host": "127.0.0.1", "port": self.port, "backend": backend, "threads": max(4, min(12, (system.psutil.cpu_count(logical=False) or 8))),
                   "lazy_load": True, "max_loaded_models": 1, "ui": False,
                   "models": [{"id": "active", "family": family, "path": model["path"], "task": "tts", "mode": "streaming" if engine == "drama3" else "offline", "session_options": options}]}
            self.cfg_file = self.work_dir() / f"engine-{secrets.token_hex(4)}.json"
            self.cfg_file.write_text(json.dumps(cfg, ensure_ascii=False), "utf-8")
            self._set(status="loading", model=model["detail"].get("name"), kind=kind, progress=None, options=options, backend=backend)
            log.info("engine start", extra={"data": {"model": model["path"], "options": options, "backend": backend}})
            exe_path = Path(exe["path"])
            self.proc = system.spawn([str(exe_path), "--config", str(self.cfg_file), "--no-ui", "--log", "--load-progress", "1"],
                                     cwd=str(exe_path.parent), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            self.signature = sig
            threading.Thread(target=self._pump, args=(self.proc,), daemon=True).start()
        end = time.monotonic() + 60
        while time.monotonic() < end:
            self._check_cancel()
            if self.proc is None or self.proc.poll() is not None:
                msg = "\n".join(self.tail)[-900:]
                self.stop()
                raise EngineError(f"The engine closed while starting.\n{msg}")
            try:
                if self._http("GET", "/health", None, 2).get("status") == "ok":
                    return
            except (OSError, ValueError, http.client.HTTPException, EngineError):
                time.sleep(0.1)
        self.stop()
        raise EngineError("The engine did not answer within 60 seconds.", "timeout")

    def _check_vram(self, engine: str, model: dict[str, Any]) -> None:
        gpu = (system.gpus() or [None])[0]
        if not gpu or not gpu["free_mb"]:
            return
        need = 11500 if engine == "drama3" else 2600
        if engine == "drama3" and gpu["total_mb"] < 15000:
            need = 6000
        if gpu["free_mb"] < need:
            raise EngineError(f"Only {gpu['free_mb'] / 1024:.1f} GB of GPU memory is free, and this model needs about {need / 1024:.0f} GB. "
                              "Close other programs that use the GPU, then try again.", "vram")

    def _pump(self, proc: subprocess.Popen) -> None:
        """Reads the engine's own log. Load progress shown in the UI comes from here."""
        assert proc.stdout
        try:
            out = open(self.log_dir() / "engine.log", "w", encoding="utf-8")
        except OSError:
            out = None
        last = 0.0
        for raw in proc.stdout:
            line = raw.decode("utf-8", "replace").rstrip()
            if "CUDA Graph id" in line or "CUDA graph warmup" in line or "SERVER_HTTP_DEBUG" in line:
                continue
            m = re.search(r"upload_progress (\S+)", line)
            if m:
                if self.proc is proc and (time.monotonic() - last > 0.15 or m.group(1) == "1"):
                    last = time.monotonic()
                    try:
                        value = float(m.group(1))
                        self._set(progress=value, status="ready" if value >= 1 else "loading")
                    except ValueError:
                        pass
                continue
            if "[TRACE" not in line and "[TIMING" not in line:
                self.tail.append(line)
            if out:
                out.write(line + "\n")
                out.flush()
        if out:
            out.close()

    def stop(self) -> None:
        with self.lock:
            p, self.proc, self.signature = self.proc, None, None
            if p and p.poll() is None:
                p.kill()
                try:
                    p.wait(10)
                except subprocess.TimeoutExpired:
                    log.error("engine process did not exit", extra={"data": {"pid": p.pid}})
            if self.cfg_file:
                self.cfg_file.unlink(missing_ok=True)
                self.cfg_file = None
            if self.state["status"] != "unloaded":
                self._set(status="unloaded", model=None, kind=None, progress=None)

    def cancel(self) -> None:
        """The engine has no abort call, so cancelling ends its process and frees the GPU at once."""
        self.cancel_event.set()
        self.stop()

    def _check_cancel(self) -> None:
        if self.cancel_event.is_set():
            raise Cancelled()

    # -- requests --
    def _http(self, method: str, path: str, body: Any, timeout: float) -> dict[str, Any]:
        con = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            con.request(method, path, None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8"),
                        {"Content-Type": "application/json"})
            r = con.getresponse()
            raw = r.read()
        finally:
            con.close()
        try:
            data = json.loads(raw)
        except ValueError:
            data = {}
        if r.status != 200:
            msg = (data.get("error") or {}).get("message") or raw[:400].decode("utf-8", "replace") or f"HTTP {r.status}"
            raise EngineError(msg, "oom" if OOM.search(msg + "\n".join(list(self.tail)[-15:])) else "engine")
        return data

    def _live(self, request: dict[str, Any], on_audio: Callable[[bytes], None], timeout: float) -> dict[str, Any] | None:
        """Hands over sound while it is still being made. None when this engine build cannot do that."""
        con = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            con.request("POST", "/v1/tasks/stream", json.dumps({"model": "active", "stream_format": "sse", "request": request}, ensure_ascii=False).encode("utf-8"),
                        {"Content-Type": "application/json"})
            r = con.getresponse()
            if r.status != 200 or "event-stream" not in (r.getheader("Content-Type") or ""):
                return None
            for line in r:
                if not line.startswith(b"data: {"):
                    continue
                d = json.loads(line[6:])
                if d.get("type") == "error":
                    msg = (d.get("error") or {}).get("message") or "The engine reported an error."
                    raise EngineError(msg, "oom" if OOM.search(msg + "\n".join(list(self.tail)[-15:])) else "engine")
                if d.get("type") == "task.stream.done":
                    return d.get("result") or {}
                if (d.get("event") or {}).get("audio"):
                    if self.state["status"] != "ready":
                        self._set(status="ready", progress=1.0)
                    on_audio(base64.b64decode(d["event"]["audio"]))
            raise http.client.HTTPException("The live sound ended early.")
        finally:
            con.close()

    def synthesize(self, request: dict[str, Any], timeout: float = 1800, on_audio: Callable[[bytes], None] | None = None) -> tuple[bytes, dict[str, Any]]:
        self._check_cancel()
        self.busy = True
        try:
            data = self._live(request, on_audio, timeout) if on_audio else None
            data = data or self._http("POST", "/v1/tasks/run", {"model": "active", "request": request}, timeout)
        except (OSError, http.client.HTTPException) as e:
            self._check_cancel()
            alive = self.proc is not None and self.proc.poll() is None
            tail = "\n".join(list(self.tail)[-12:])
            self.stop()
            if isinstance(e, TimeoutError):
                raise EngineError(f"No result after {timeout / 60:.0f} minutes, so the engine was stopped.", "timeout") from e
            kind = "oom" if OOM.search(tail) else "crash"
            raise EngineError(("The engine stopped responding." if alive else "The engine crashed.") + f"\n{tail[-700:]}", kind) from e
        finally:
            self.busy = False
            self.last_used = time.monotonic()
        self._check_cancel()
        if self.state["status"] != "ready":
            self._set(status="ready", progress=1.0)
        if not data.get("audio"):
            raise EngineError("The engine returned no audio.")
        meta = (data.get("custom_schema_output") or {}).get("data") or {}
        return base64.b64decode(data["audio"]), {"sample_rate": data.get("sample_rate"), "reached_limit": bool(meta.get("reached_limit")),
                                                 "timing": data.get("timing") or meta}


# ---- Request builders: only options present in the verified model contracts. ----
def frame_budget(engine: str, text: str, instruct_slow: bool = True) -> int:
    """Upper bound tied to script length, so an unsupported language cannot run away for minutes."""
    seconds = max(6.0, estimate_seconds(text) * (3.2 if instruct_slow else 2.5) + 4)
    cap = {"qwen": 8192, "drama3": 2048}[engine]
    return min(cap, int(seconds * FRAMES_PER_SECOND[engine]))


def qwen_request(kind: str, text: str, params: dict[str, Any], *, seed: int, language: str = "auto", instruct: str = "",
                 speaker: str = "", ref: dict[str, Any] | None = None) -> dict[str, Any]:
    if language not in QWEN_LANGUAGES:
        raise EngineError(f"Qwen3-TTS does not support the language code “{language}”. It supports: "
                          + ", ".join(v for k, v in QWEN_LANGUAGES.items() if k != "auto") + ". Drama 3 covers more languages.", "input")
    o: dict[str, Any] = {k: params[k] for k in ("temperature", "top_p", "top_k", "repetition_penalty", "do_sample", "subtalker_do_sample",
                                                "subtalker_temperature", "subtalker_top_k", "subtalker_top_p") if params.get(k) is not None}
    o["language"] = language
    req: dict[str, Any] = {"text": text, "seed": seed, "options": o}
    if kind == "qwen_design":
        o["instruct"] = instruct
    elif kind == "qwen_custom":
        if not speaker:
            raise EngineError("Choose one of the preset speakers.", "input")
        o["voice_id"] = speaker
        if instruct:
            o["instruct"] = instruct
    else:
        if not ref:
            raise EngineError("Qwen3-TTS Base needs a reference recording.", "input")
        req["voice_ref"] = ref["path"]
        if (ref.get("transcript") or "").strip():
            o["reference_text"] = ref["transcript"].strip()
        else:
            o["x_vector_only_mode"] = True
    o["max_tokens"] = req["max_tokens"] = params.get("max_tokens") or frame_budget("qwen", text)
    return req


def drama_request(text: str, params: dict[str, Any], *, seed: int, refs: list[dict[str, Any]] | None = None,
                  previous: list[dict[str, str]] | None = None, multi: bool = False) -> dict[str, Any]:
    o: dict[str, Any] = {k: params[k] for k in ("temperature", "top_p", "top_k") if params.get(k) is not None}
    o["text_chunk_size"] = 1200 if not multi else 600
    req: dict[str, Any] = {"text": text, "seed": seed, "options": o,
                           "max_tokens": params.get("max_tokens") or frame_budget("drama3", text)}
    for r in refs or []:
        if not (r.get("transcript") or "").strip():
            raise EngineError("Drama 3 needs the exact transcript of each reference recording. Add it in My voices.", "input")
    if refs and not multi and len(refs) == 1:
        req["voice_ref"] = refs[0]["path"]
        o["reference_text"] = refs[0]["transcript"].strip()
    elif refs:
        o["multi_reference_cond"] = json.dumps([{"text": f"<|speaker:{r.get('speaker', 0)}|> {r['transcript'].strip()}", "audio_path": r["path"]}
                                                for r in refs], ensure_ascii=False)
    if previous:
        o["previous_takes"] = json.dumps(previous, ensure_ascii=False)
    return req
