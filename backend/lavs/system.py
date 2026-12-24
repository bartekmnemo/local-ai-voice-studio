"""Hardware probing, process safety, and read-only detection of engines, models and environments."""
from __future__ import annotations

import contextlib
import csv
import ctypes
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Any, Callable, Iterable

import psutil

from .catalog import BY_FILE
from .core import log


def awake(on: bool) -> None:
    """Keeps Windows from going to sleep while the calling thread works. The screen may still turn off."""
    with contextlib.suppress(AttributeError, OSError):
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001 if on else 0x80000000)

NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def run(cmd: list[str], timeout: float = 20, **kw: Any) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                          creationflags=NO_WINDOW, stdin=subprocess.DEVNULL, **kw)


# ---- Child processes die with the backend, even if it crashes. ----
class _Job:
    def __init__(self) -> None:
        self.handle = None
        if sys.platform != "win32":
            return
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]

        class Basic(ctypes.Structure):
            _fields_ = [("a", ctypes.c_int64), ("b", ctypes.c_int64), ("LimitFlags", wintypes.DWORD), ("c", ctypes.c_size_t),
                        ("d", ctypes.c_size_t), ("e", wintypes.DWORD), ("f", ctypes.c_size_t), ("g", wintypes.DWORD), ("h", wintypes.DWORD)]

        class Extended(ctypes.Structure):
            _fields_ = [("Basic", Basic), ("Io", ctypes.c_uint64 * 6), ("m", ctypes.c_size_t * 4)]
        info = Extended()
        info.Basic.LimitFlags = 0x2000  # kill on job close
        self.handle = k.CreateJobObjectW(None, None)
        if not self.handle or not k.SetInformationJobObject(self.handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            log.warning("job object unavailable", extra={"data": {"error": ctypes.get_last_error()}})
            self.handle = None
        self.k = k

    def adopt(self, proc: subprocess.Popen) -> None:
        if self.handle and not self.k.AssignProcessToJobObject(self.handle, wintypes.HANDLE(int(proc._handle))):  # type: ignore[attr-defined]
            log.warning("could not adopt child process", extra={"data": {"pid": proc.pid}})


_job: _Job | None = None


def spawn(cmd: list[str], **kw: Any) -> subprocess.Popen:
    global _job
    if _job is None:
        _job = _Job()
    p = subprocess.Popen(cmd, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL, **kw)
    _job.adopt(p)
    return p


# ---- Hardware ----
def gpus() -> list[dict[str, Any]]:
    smi = shutil.which("nvidia-smi")
    if not smi:
        return []
    fields = "index,name,memory.total,memory.used,memory.free,utilization.gpu,temperature.gpu,driver_version"
    try:
        r = run([smi, f"--query-gpu={fields}", "--format=csv,noheader,nounits"], timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        return []
    out = []
    for row in csv.reader(r.stdout.splitlines(), skipinitialspace=True):
        if len(row) < 8:
            continue

        def num(v: str) -> float | None:
            try:
                return float(v)
            except ValueError:
                return None
        out.append({"index": int(row[0]), "name": row[1], "total_mb": num(row[2]), "used_mb": num(row[3]), "free_mb": num(row[4]),
                    "util": num(row[5]), "temp": num(row[6]), "driver": row[7]})
    return out


def live_stats() -> dict[str, Any]:
    mem = psutil.virtual_memory()
    g = gpus()
    return {"gpu": g[0] if g else None, "ram": {"total": mem.total, "used": mem.total - mem.available, "free": mem.available},
            "cpu": psutil.cpu_percent()}


def drives() -> list[dict[str, Any]]:
    out = []
    for p in psutil.disk_partitions(all=False):
        try:
            u = psutil.disk_usage(p.mountpoint)
        except OSError:
            continue
        out.append({"mount": p.mountpoint, "total": u.total, "free": u.free, "fixed": "fixed" in p.opts})
    return out


def cpu_name() -> str:
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                return str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
        except OSError:
            pass
    return os.environ.get("PROCESSOR_IDENTIFIER", "Unknown CPU")


def hardware() -> dict[str, Any]:
    mem = psutil.virtual_memory()
    v = sys.getwindowsversion() if sys.platform == "win32" else None  # type: ignore[attr-defined]
    return {"cpu": cpu_name(), "cores": psutil.cpu_count(logical=False), "threads": psutil.cpu_count(), "ram_total": mem.total,
            "ram_free": mem.available, "gpus": gpus(), "drives": drives(),
            "windows": f"Windows {'11' if v and v.build >= 22000 else '10'} (build {v.build})" if v else sys.platform,
            "cuda_toolkit": os.environ.get("CUDA_PATH", ""), "app_python": sys.version.split()[0]}


# ---- GGUF inspection: reads only the header, never the weights. ----
_FMT = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}


def read_gguf(path: Path) -> dict[str, Any]:
    """Returns family, variant and embedded config of an audio.cpp GGUF. Raises ValueError for anything else."""
    with open(path, "rb") as f:
        if f.read(4) != b"GGUF":
            raise ValueError("Not a GGUF file")

        def take(fmt: str) -> tuple:
            size = struct.calcsize("<" + fmt)
            raw = f.read(size)
            if len(raw) != size:
                raise ValueError("The file ends inside its header")
            return struct.unpack("<" + fmt, raw)
        _, tensors, count = take("IQQ")
        if count > 4096:
            raise ValueError("Unreasonable GGUF header")

        def string() -> bytes:
            n, = take("Q")
            if n > 200_000_000:
                raise ValueError("Unreasonable GGUF header")
            return f.read(n)

        def value(t: int) -> Any:
            if t == 8:
                return string().decode("utf-8", "replace")
            if t == 9:
                et, n = take("IQ")
                if et == 8:
                    return [string().decode("utf-8", "replace") for _ in range(n)]
                if et not in _FMT:
                    raise ValueError("Unsupported GGUF array")
                size = struct.calcsize("<" + _FMT[et]) * n
                if size > 300_000_000:
                    raise ValueError("Unreasonable GGUF header")
                raw = f.read(size)
                return raw if et in (0, 1) else list(struct.unpack(f"<{n}{_FMT[et]}", raw))
            return take(_FMT[t])[0]
        kv = {}
        for _ in range(count):
            key = string().decode("utf-8", "replace")
            kv[key] = value(take("I")[0])
    if kv.get("general.architecture") != "audiocpp":
        raise ValueError(f"A GGUF for {kv.get('general.architecture', 'an unknown program')}, not for this app's engine")
    names = kv.get("audiocpp.embedded_files.names") or []
    offsets, blob = kv.get("audiocpp.embedded_files.offsets") or [], kv.get("audiocpp.embedded_files.data") or b""
    config: dict[str, Any] = {}
    if "config.json" in names and isinstance(blob, bytes):
        i = names.index("config.json")
        end = offsets[i + 1] if i + 1 < len(offsets) else len(blob)
        try:
            config = json.loads(bytes(blob[offsets[i]:end]))
        except ValueError:
            config = {}
    return {"family": kv.get("audiocpp.model_spec.family"), "tensors": tensors, "config": config,
            "source": kv.get("general.name", ""), "weight_type": kv.get("audiocpp.weight_type", "")}


def qwen_kind(config: dict[str, Any]) -> str | None:
    return {"voice_design": "qwen_design", "base": "qwen_base", "custom_voice": "qwen_custom"}.get(str(config.get("tts_model_type", "")).lower())


def _entry(kind: str, path: Path, status: str, message: str, **detail: Any) -> dict[str, Any]:
    return {"component": kind, "path": str(path), "status": status, "detail": {"message": message, "name": path.name, **detail}}


def inspect_gguf(path: Path) -> dict[str, Any] | None:
    known = BY_FILE.get(path.name)
    size = path.stat().st_size
    try:
        info = read_gguf(path)
    except (ValueError, OSError, struct.error, MemoryError) as e:
        if known:
            return _entry(known["kind"], path, "partial", f"The file is damaged or incomplete: {e}", size=size, package=known["id"])
        return None
    kind = {"fish_drama3": "drama3"}.get(info["family"]) or (qwen_kind(info["config"]) if info["family"] == "qwen3_tts" else None)
    if not kind:
        return None
    detail = {"size": size, "package": known["id"] if known else None, "size_label": info["config"].get("tts_model_size", ""),
              "source": info["source"], "format": "GGUF"}
    if known and size != known["files"][0]["size"]:
        if size < known["files"][0]["size"]:
            return _entry(kind, path, "partial", "The file is smaller than the published one, so the download did not finish.", **detail)
        detail["note"] = "Size differs from the published file. It may be another revision."
    return _entry(kind, path, "unverified", "Structure checked. Run a load test to confirm it works.", **detail)


def inspect_checkpoint(folder: Path) -> dict[str, Any] | None:
    """Official safetensors folders (config.json plus weights)."""
    try:
        cfg = json.loads((folder / "config.json").read_text("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(cfg, dict):
        return None
    if "FishOmniModel" in (cfg.get("architectures") or []) or cfg.get("model_type") == "fish_omni":
        index = folder / "model.safetensors.index.json"
        missing = 0
        if index.exists():
            try:
                shards = set(json.loads(index.read_text("utf-8"))["weight_map"].values())
                missing = sum(not (folder / s).exists() for s in shards)
            except (ValueError, KeyError, OSError):
                missing = -1
        note = " Some weight files are missing too." if missing else ""
        return _entry("drama3", folder, "incompatible",
                      "Official full-size checkpoint. It needs 48 GB of VRAM on Linux or WSL. This app uses the GGUF version." + note, format="safetensors")
    kind = qwen_kind(cfg)
    if not kind:
        return None
    need = ["model.safetensors", "speech_tokenizer/model.safetensors", "speech_tokenizer/config.json", "generation_config.json",
            "tokenizer_config.json", "vocab.json", "merges.txt"]
    lost = [n for n in need if not (folder / n).exists()]
    detail = {"format": "safetensors", "size": sum((folder / n).stat().st_size for n in need if (folder / n).exists()),
              "size_label": cfg.get("tts_model_size", "")}
    if lost:
        return _entry(kind, folder, "partial", "Missing files: " + ", ".join(lost), **detail)
    return _entry(kind, folder, "unverified", "Structure checked. Run a load test to confirm it works.", **detail)


def inspect_whisper(folder: Path) -> dict[str, Any] | None:
    if not (folder / "model.bin").exists() or not (folder / "config.json").exists():
        return None
    if not any((folder / n).exists() for n in ("vocabulary.json", "vocabulary.txt", "tokenizer.json")):
        return None
    try:
        if (folder / "preprocessor_config.json").exists() or "alignment_heads" in (folder / "config.json").read_text("utf-8"):
            name = next((p.name.split("--")[-1] for p in folder.parents if p.name.startswith("models--")), folder.name)
            return {"component": "whisper", "path": str(folder), "status": "unverified",
                    "detail": {"message": "Structure checked.", "name": name, "size": (folder / "model.bin").stat().st_size}}
    except OSError:
        pass
    return None


def inspect_engine(exe: Path) -> dict[str, Any]:
    d = exe.parent
    has_cuda = (d / "ggml-cuda.dll").exists()
    detail = {"name": d.name, "backend": "cuda" if has_cuda else "cpu"}
    try:
        r = run([str(exe), "--version"], timeout=25, cwd=str(d))
        m = re.search(r"audio\.cpp\s+([\d.]+)", r.stdout)
        if not m:
            return {"component": "engine", "path": str(exe), "status": "failed",
                    "detail": {**detail, "message": "A file that the speech engine needs is missing. Set it up again, or check whether an antivirus removed the file." if r.returncode & 0xFFFFFFFF == 0xC0000135
                               else (r.stderr or r.stdout or f"exit code {r.returncode}")[-400:]}}
        detail["version"] = m.group(1)
        devs = run([str(exe), "--list-devices", "--json"], timeout=40, cwd=str(d))
        found = json.loads(devs.stdout[devs.stdout.index("{"):])["devices"] if "{" in devs.stdout else []
        detail["devices"] = [{"backend": x["backend"], "name": x["description"]} for x in found]
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
        return {"component": "engine", "path": str(exe), "status": "failed", "detail": {**detail, "message": f"It did not start: {e}"}}
    if has_cuda and not any(x["backend"] == "cuda" for x in detail["devices"]):
        return {"component": "engine", "path": str(exe), "status": "incompatible",
                "detail": {**detail, "message": "This build needs an NVIDIA GPU with a current driver, and none was found."}}
    return {"component": "engine", "path": str(exe), "status": "ready", "detail": {**detail, "message": f"Runs. Version {detail['version']}."}}


def inspect_ffmpeg(exe: Path) -> dict[str, Any]:
    try:
        v = run([str(exe), "-hide_banner", "-version"], timeout=15).stdout.splitlines()[0]
        enc = run([str(exe), "-hide_banner", "-encoders"], timeout=15).stdout
        flt = run([str(exe), "-hide_banner", "-filters"], timeout=15).stdout
    except (OSError, IndexError, subprocess.TimeoutExpired) as e:
        return {"component": "ffmpeg", "path": str(exe), "status": "failed", "detail": {"message": f"It did not start: {e}", "name": exe.name}}
    need = [n for n in ("flac", "libmp3lame", "aac", "libopus") if not re.search(rf"\s{n}\s", enc)]
    need += [n for n in ("loudnorm", "ebur128", "afftdn", "atempo") if not re.search(rf"\s{n}\s", flt)]
    probe = exe.with_name("ffprobe.exe" if sys.platform == "win32" else "ffprobe")
    if not probe.exists():
        need.append("ffprobe")
    ver = re.sub(r"^ffmpeg version (\S+).*", r"\1", v)
    detail = {"name": exe.name, "version": ver, "rubberband": " rubberband " in flt}
    if need:
        return {"component": "ffmpeg", "path": str(exe), "status": "incompatible", "detail": {**detail, "message": "This build lacks: " + ", ".join(need)}}
    return {"component": "ffmpeg", "path": str(exe), "status": "ready", "detail": {**detail, "message": f"Runs. Version {ver}."}}


SKIP_DIRS = {"node_modules", ".git", "$recycle.bin", "system volume information", "windows", "__pycache__", ".locks", "blobs"}


def walk(root: Path, depth: int, stop: threading.Event | None = None, budget: float = 45.0) -> Iterable[tuple[Path, list[str]]]:
    """Bounded, link-safe traversal. Yields (folder, file names)."""
    end, stack = time.monotonic() + budget, [(root, 0)]
    while stack:
        if time.monotonic() > end or (stop and stop.is_set()):
            return
        folder, level = stack.pop()
        files = []
        try:
            with os.scandir(folder) as it:
                for e in it:
                    if e.is_dir(follow_symlinks=False):
                        if level < depth and e.name.lower() not in SKIP_DIRS and not e.is_junction():
                            stack.append((Path(e.path), level + 1))
                    else:
                        files.append(e.name)
        except OSError:
            continue
        yield folder, files


def standard_locations(managed: list[Path]) -> list[tuple[Path, int]]:
    out = [(p, 5) for p in managed]
    home = Path.home()
    for var in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE"):
        if os.environ.get(var):
            out.append((Path(os.environ[var]), 6))
    if os.environ.get("HF_HOME"):
        out.append((Path(os.environ["HF_HOME"]) / "hub", 6))
    out.append((home / ".cache" / "huggingface" / "hub", 6))
    if os.environ.get("LAVS_AUDIOCPP_DIR"):
        out.append((Path(os.environ["LAVS_AUDIOCPP_DIR"]), 2))
    seen, uniq = set(), []
    for p, d in out:
        k = os.path.normcase(str(p))
        if k not in seen and p.is_dir():
            seen.add(k)
            uniq.append((p, d))
    return uniq


def scan(locations: list[tuple[Path, int]], progress: Callable[[str], None] | None = None) -> list[dict[str, Any]]:
    found: dict[tuple[str, str], dict[str, Any]] = {}

    def keep(e: dict[str, Any] | None) -> None:
        if e:
            found[(e["component"], os.path.normcase(e["path"]))] = e
    for root, depth in locations:
        if progress:
            progress(str(root))
        for folder, files in walk(root, depth):
            low = {f.lower(): f for f in files}
            for l, f in low.items():
                if l.endswith(".gguf"):
                    try:
                        if (folder / f).stat().st_size > 500_000_000:
                            keep(inspect_gguf(folder / f))
                    except OSError:
                        pass
            if "config.json" in low:
                keep(inspect_checkpoint(folder) or inspect_whisper(folder))
            if "audiocpp_server.exe" in low:
                keep(inspect_engine(folder / low["audiocpp_server.exe"]))
            if "ffmpeg.exe" in low and folder.name.lower() in ("bin", "ffmpeg"):
                keep(inspect_ffmpeg(folder / low["ffmpeg.exe"]))
    exe = shutil.which("ffmpeg")
    if exe:
        keep(inspect_ffmpeg(Path(exe)))
    return list(found.values())


def python_environments() -> list[dict[str, Any]]:
    """Informational only: reads folder metadata and never runs or changes an environment."""
    roots: dict[str, str] = {}
    if sys.platform == "win32":
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Python") as base:
                    for i in range(winreg.QueryInfoKey(base)[0]):
                        company = winreg.EnumKey(base, i)
                        with winreg.OpenKey(base, company) as ck:
                            for j in range(winreg.QueryInfoKey(ck)[0]):
                                try:
                                    path = winreg.QueryValue(ck, winreg.EnumKey(ck, j) + r"\InstallPath")
                                    roots.setdefault(os.path.normcase(path.rstrip("\\")), "Python")
                                except OSError:
                                    pass
            except OSError:
                pass
    try:
        for line in (Path.home() / ".conda" / "environments.txt").read_text("utf-8").splitlines():
            if line.strip():
                roots[os.path.normcase(line.strip())] = "Conda"
    except OSError:
        pass
    if os.environ.get("VIRTUAL_ENV"):
        roots[os.path.normcase(os.environ["VIRTUAL_ENV"])] = "venv"
    out = []
    for path, kind in roots.items():
        p = Path(path)
        if not (p / "python.exe").exists() and not (p / "Scripts" / "python.exe").exists():
            continue
        torch = next((d.name.removeprefix("torch-").removesuffix(".dist-info") for d in (p / "Lib" / "site-packages").glob("torch-*.dist-info")), "")
        ver = next((x.name[6:-4] for x in p.glob("python3??.dll")), "")
        out.append({"path": str(p), "kind": kind, "python": f"{ver[0]}.{ver[1:]}" if ver else "", "torch": torch})
    return out


def folder_size(path: Path) -> int:
    total = 0
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(root, d))]
        for f in files:
            try:
                total += os.stat(os.path.join(root, f), follow_symlinks=False).st_size
            except OSError:
                pass
    return total


def list_separator() -> str:
    """The character Excel expects between CSV columns on this computer: a semicolon in Poland, a comma in the US."""
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\International") as k:
            v = str(winreg.QueryValueEx(k, "sList")[0])
    except OSError:
        return ","
    return v if v in (",", ";", "|", "\t") else ","
