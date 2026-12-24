"""Real audio work: decoding, measuring, non-destructive edits, assembly and FFmpeg encoding."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from . import system


class AudioError(RuntimeError):
    pass


class Tools:
    ffmpeg: str = ""
    rubberband: bool = False

    @classmethod
    def need(cls) -> str:
        if not cls.ffmpeg:
            raise AudioError("FFmpeg is not set up yet. Open Models to select or install it.")
        return cls.ffmpeg

    @classmethod
    def probe(cls) -> str:
        p = Path(cls.need())
        return str(p.with_name("ffprobe" + p.suffix))


def ff(args: list[str], data: bytes | None = None, timeout: float = 900) -> subprocess.CompletedProcess:
    cmd = [Tools.need(), "-hide_banner", "-nostdin" if data is None else "-y", *args]
    kw: dict[str, Any] = {"input": data} if data is not None else {"stdin": subprocess.DEVNULL}
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=timeout, creationflags=system.NO_WINDOW, **kw)
    except subprocess.TimeoutExpired as e:
        raise AudioError("FFmpeg took too long and was stopped.") from e
    if r.returncode:
        raise AudioError("FFmpeg failed: " + r.stderr.decode("utf-8", "replace").strip()[-500:])
    return r


def ffprobe(path: Path) -> dict[str, Any]:
    r = system.run([Tools.probe(), "-v", "error", "-show_format", "-show_streams", "-select_streams", "a:0", "-of", "json", str(path)], timeout=60)
    try:
        info = json.loads(r.stdout)
        stream = info["streams"][0]
    except (ValueError, KeyError, IndexError) as e:
        raise AudioError("This file contains no readable audio.") from e
    return {"codec": stream.get("codec_name"), "sample_rate": int(stream.get("sample_rate") or 0), "channels": int(stream.get("channels") or 0),
            "bit_rate": int(stream.get("bit_rate") or info["format"].get("bit_rate") or 0),
            "bit_depth": int(stream.get("bits_per_raw_sample") or stream.get("bits_per_sample") or 0) or None,
            "duration": float(stream.get("duration") or info["format"].get("duration") or 0), "container": info["format"].get("format_name")}


def load(path: Path) -> tuple[np.ndarray, int]:
    """Float32 samples shaped (frames, channels)."""
    try:
        data, sr = sf.read(str(path), dtype="float32", always_2d=True)
        return data, sr
    except (sf.LibsndfileError, RuntimeError):
        meta = ffprobe(path)
        raw = ff(["-i", str(path), "-map", "0:a:0", "-f", "f32le", "-"]).stdout
        return np.frombuffer(raw, np.float32).reshape(-1, max(1, meta["channels"])).copy(), meta["sample_rate"]


def save(path: Path, data: np.ndarray, sr: int, subtype: str = "PCM_16") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    if subtype != "FLOAT":
        data = np.clip(data, -1.0, 1.0)
    sf.write(str(tmp), data, sr, subtype=subtype, format="WAV")
    os.replace(tmp, path)


def pipe(data: np.ndarray, sr: int, af: str, out_sr: int | None = None, channels: int | None = None) -> tuple[np.ndarray, int]:
    ch, osr, och = data.shape[1], out_sr or sr, channels or data.shape[1]
    raw = ff(["-f", "f32le", "-ar", str(sr), "-ac", str(ch), "-i", "-", *(["-af", af] if af else []), "-ar", str(osr), "-ac", str(och), "-f", "f32le", "-"],
             data.astype(np.float32).tobytes()).stdout
    return np.frombuffer(raw, np.float32).reshape(-1, och).copy(), osr


def resample(data: np.ndarray, sr: int, target: int) -> np.ndarray:
    return data if sr == target or not len(data) else pipe(data, sr, "", target)[0]


def loudness(data: np.ndarray, sr: int) -> dict[str, float | None]:
    if len(data) < sr * 0.4:
        return {"lufs": None, "true_peak": None}
    text = ff(["-f", "f32le", "-ar", str(sr), "-ac", str(data.shape[1]), "-i", "-", "-af", "ebur128=peak=true", "-f", "null", "-"],
              data.astype(np.float32).tobytes()).stderr.decode("utf-8", "replace")
    tail = text[text.rfind("Summary:"):]

    def grab(rx: str) -> float | None:
        m = re.search(rx, tail)
        v = float(m.group(1)) if m and "inf" not in m.group(1) else None
        return v if v is None or v > -69.9 else None
    return {"lufs": grab(r"I:\s+(-?[\d.]+|-?inf) LUFS"), "true_peak": grab(r"Peak:\s+(-?[\d.]+|-?inf) dBFS")}


def db(v: float) -> float | None:
    return round(20 * math.log10(v), 2) if v > 1e-9 else None


def stats(data: np.ndarray, sr: int) -> dict[str, Any]:
    peak = float(np.abs(data).max()) if len(data) else 0.0
    full = np.abs(data) >= 0.999
    runs = int(np.count_nonzero(full[1:] & full[:-1])) if len(data) > 1 else 0
    return {"duration": len(data) / sr, "sample_rate": sr, "channels": data.shape[1], "peak_db": db(peak), "clipped": runs, **loudness(data, sr)}


def describe(path: Path) -> dict[str, Any]:
    """Specs as measured from the finished file."""
    data, sr = load(path)
    meta = ffprobe(path)
    return {**stats(data, sr), "codec": meta["codec"], "bit_depth": meta["bit_depth"], "bit_rate": meta["bit_rate"], "size": path.stat().st_size,
            "sample_rate": meta["sample_rate"], "channels": meta["channels"]}


def peaks(path: Path, cache: Path, per_second: int = 200) -> dict[str, Any]:
    st = path.stat()
    key = hashlib.sha1(f"{path}|{st.st_mtime_ns}|{st.st_size}|{per_second}".encode()).hexdigest()
    f = cache / "peaks" / f"{key}.json"
    if f.exists():
        return json.loads(f.read_text("utf-8"))
    data, sr = load(path)
    mono = data.max(axis=1), data.min(axis=1)
    step = max(1, sr // per_second)
    n = len(data) // step + bool(len(data) % step)
    pad = n * step - len(data)
    hi = np.pad(mono[0], (0, pad)).reshape(n, step).max(axis=1) if n else np.zeros(0)
    lo = np.pad(mono[1], (0, pad)).reshape(n, step).min(axis=1) if n else np.zeros(0)
    out = {"duration": len(data) / sr, "sample_rate": sr, "channels": data.shape[1], "per_second": sr / step,
           "max": np.round(hi, 3).tolist(), "min": np.round(lo, 3).tolist()}
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(out), "utf-8")
    return out


def assemble(parts: list[dict[str, Any]], crossfade_ms: float = 0, gap_ms: float = 0) -> tuple[np.ndarray, int, list[tuple[float, float]]]:
    """Join files in order. Each part: file, pause_before, pause_after (ms). Returns audio, rate and the time span of every part."""
    loaded = [(load(Path(p["file"])) if p.get("file") else (np.zeros((0, 1), np.float32), 0)) for p in parts]
    sr = max((s for _, s in loaded), default=0) or 24000
    out, total, spans = [], 0, []
    for i, ((d, s), p) in enumerate(zip(loaded, parts)):
        d = resample(d.mean(axis=1, keepdims=True), s, sr) if len(d) else d
        silence = (p.get("pause_before") or 0) + (parts[i - 1].get("pause_after") or 0 if i else 0) + (gap_ms if i else 0)
        n = int(silence * sr / 1000)
        xf = 0 if n or not i else min(int(crossfade_ms * sr / 1000), len(d), len(out[-1]) if out else 0)
        if n:
            out.append(np.zeros((n, 1), np.float32))
            total += n
        if xf:
            ramp = np.linspace(0, 1, xf, dtype=np.float32)[:, None]
            prev = out[-1].copy()
            prev[-xf:] = prev[-xf:] * np.sqrt(1 - ramp) + d[:xf] * np.sqrt(ramp)
            out[-1] = prev
            spans.append(((total - xf) / sr, (total - xf + len(d)) / sr))
            d = d[xf:]
        else:
            spans.append((total / sr, (total + len(d)) / sr))
        out.append(d)
        total += len(d)
    tail = int((parts[-1].get("pause_after") or 0) * sr / 1000) if parts else 0
    if tail:
        out.append(np.zeros((tail, 1), np.float32))
    return (np.concatenate(out) if out else np.zeros((0, 1), np.float32)), sr, spans


def place(parts: list[dict[str, Any]], gap_ms: float = 0) -> tuple[np.ndarray, int, list[tuple[float, float]]]:
    """One track with every file at its own time. Each part: file, start (seconds). A part without a time follows the one before it."""
    loaded = [load(Path(p["file"])) for p in parts]
    sr = max((s for _, s in loaded), default=24000)
    clips = [resample(d.mean(axis=1, keepdims=True), s, sr) for d, s in loaded]
    spans, end = [], 0
    for p, d in zip(parts, clips):
        at = round(p["start"] * sr) if p.get("start") is not None else end + (int(gap_ms * sr / 1000) if spans else 0)
        end = at + len(d)
        spans.append((at, end))
    out = np.zeros((max((b for _, b in spans), default=0), 1), np.float32)
    for d, (a, b) in zip(clips, spans):
        out[a:b] += d
    peak = float(np.abs(out).max()) if len(out) else 0.0
    return (out / peak * .99 if peak > 1 else out), sr, [(a / sr, b / sr) for a, b in spans]


# ---- Non-destructive edit list ----
OPS = ("trim", "delete", "silence", "insert", "fade_in", "fade_out", "gain", "normalize_peak", "normalize_lufs", "speed", "stretch", "pitch",
       "highpass", "lowpass", "bass", "treble", "denoise", "deess", "compress", "phone", "echo", "reverb", "reverse", "resample", "channels", "trim_silence", "mute")


def _num(op: dict[str, Any], key: str, lo: float, hi: float, default: float | None = None) -> float:
    v = op.get(key, default)
    if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v) or not lo <= v <= hi:
        raise AudioError(f"“{key}” must be between {lo:g} and {hi:g}.")
    return float(v)


def _tempo(ratio: float) -> str:
    parts = []
    while ratio > 2.0:
        parts.append(2.0)
        ratio /= 2
    while ratio < 0.5:
        parts.append(0.5)
        ratio /= 0.5
    return ",".join(f"atempo={r:.6f}" for r in [*parts, ratio])


def apply_op(data: np.ndarray, sr: int, op: dict[str, Any]) -> tuple[np.ndarray, int]:
    kind, n = op.get("op"), len(data)
    if kind not in OPS:
        raise AudioError(f"Unknown edit “{kind}”.")
    length = n / sr

    def region() -> tuple[int, int]:
        a = int(_num(op, "start", 0, 1e7, 0) * sr)
        b = int(_num(op, "end", 0, 1e7, length) * sr)
        a, b = min(a, n), min(b, n)
        if b <= a:
            raise AudioError("Select a part of the waveform first.")
        return a, b
    if kind == "trim":
        a, b = region()
        return data[a:b], sr
    if kind == "delete":
        a, b = region()
        if b - a >= n:
            raise AudioError("That would delete the whole recording.")
        return np.concatenate([data[:a], data[b:]]), sr
    if kind == "mute":
        a, b = region()
        data = data.copy()
        data[a:b] = 0
        return data, sr
    if kind == "silence":
        at = min(n, int(_num(op, "at", 0, 1e7) * sr))
        gap = np.zeros((int(_num(op, "seconds", 0.01, 600) * sr), data.shape[1]), np.float32)
        return np.concatenate([data[:at], gap, data[at:]]), sr
    if kind == "insert":
        at = min(n, int(_num(op, "at", 0, 1e7, length) * sr))
        other, osr = load(Path(op["file"]))
        other = resample(other, osr, sr)
        if other.shape[1] != data.shape[1]:
            other = np.repeat(other.mean(axis=1, keepdims=True), data.shape[1], axis=1)
        return np.concatenate([data[:at], other, data[at:]]), sr
    if kind in ("fade_in", "fade_out"):
        k = min(n, int(_num(op, "seconds", 0.001, 600) * sr))
        data = data.copy()
        ramp = np.sin(np.linspace(0, math.pi / 2, k, dtype=np.float32))[:, None]
        if kind == "fade_in":
            data[:k] *= ramp
        elif k:
            data[-k:] *= ramp[::-1]
        return data, sr
    if kind == "gain":
        g = 10 ** (_num(op, "db", -60, 40) / 20)
        a, b = region() if "start" in op else (0, n)
        data = data.copy()
        data[a:b] *= g
        return data, sr
    if kind == "normalize_peak":
        peak = float(np.abs(data).max()) if n else 0
        return (data * (10 ** (_num(op, "db", -40, 0, -1) / 20) / peak), sr) if peak > 1e-6 else (data, sr)
    if kind == "normalize_lufs":
        return to_lufs(data, sr, _num(op, "lufs", -40, -5, -16), _num(op, "true_peak", -20, 0, -1))[0], sr
    if kind == "speed":
        r = _num(op, "ratio", 0.25, 4)
        return pipe(data, sr, f"asetrate={int(sr * r)},aresample={sr}")
    if kind == "stretch":
        r = _num(op, "ratio", 0.25, 4)
        return pipe(data, sr, f"rubberband=tempo={r:.6f}" if Tools.rubberband else _tempo(r))
    if kind == "pitch":
        r = 2 ** (_num(op, "semitones", -24, 24) / 12)
        return pipe(data, sr, f"rubberband=pitch={r:.6f}" if Tools.rubberband else f"asetrate={int(sr * r)},aresample={sr},{_tempo(1 / r)}")
    if kind == "highpass":
        return pipe(data, sr, f"highpass=f={_num(op, 'hz', 10, 2000, 80):g}")
    if kind == "lowpass":
        return pipe(data, sr, f"lowpass=f={min(_num(op, 'hz', 200, 20000, 8000), sr * .49):g}")
    if kind in ("bass", "treble"):
        return pipe(data, sr, f"{kind}=g={_num(op, 'db', -20, 20):g}:f={120 if kind == 'bass' else min(4000, sr // 4)}")
    if kind == "deess":
        return pipe(data, sr, f"deesser=i={_num(op, 'amount', 0, 1, .5):g}")
    if kind == "compress":
        a = _num(op, "amount", 1, 10, 5)
        return pipe(data, sr, f"acompressor=threshold={-12 - 2 * a:g}dB:ratio={2 + .4 * a:g}:attack=5:release=120:makeup={.9 * a:g}dB")
    if kind == "phone":
        return pipe(data, sr, "highpass=f=350,highpass=f=350,lowpass=f=3200,lowpass=f=3200,acompressor=threshold=-22dB:ratio=5:makeup=7dB")
    if kind == "reverse":
        return data[::-1].copy(), sr
    if kind == "echo":
        gap, mix = _num(op, "seconds", .03, 2, .3), _num(op, "amount", .05, .9, .4)
        times = max(1, min(12, math.ceil(math.log(.02) / math.log(mix))))  # until it can no longer be heard
        k = round(gap * sr)
        out = np.zeros((n + k * times, data.shape[1]), np.float32)
        for i in range(times + 1):
            out[k * i:k * i + n] += data * mix ** i
        return out, sr
    if kind == "reverb":
        size, mix = _num(op, "seconds", .2, 6, 1.2), _num(op, "amount", .05, 1, .3)
        k = round(size * sr)
        t = np.arange(k) / sr
        room = np.random.default_rng(7).standard_normal((k, data.shape[1])) * (np.exp(-6.9 * t / size) * np.minimum(1, t / .012))[:, None]
        room = pipe(room.astype(np.float32), sr, f"highpass=f=180,lowpass=f={min(5500, sr // 2 - 200)}")[0][:k]
        room /= np.sqrt((room ** 2).sum(axis=0, keepdims=True)) + 1e-9
        out = np.zeros((n + k, data.shape[1]), np.float32)
        out[:n] = data * (1 - mix * .4)
        step = max(k, 1 << 18)  # block by block, because a long recording would need gigabytes at once
        size2 = 1 << (step + k).bit_length()
        shape = np.fft.rfft(room, size2, axis=0)
        for at in range(0, n, step):
            x = data[at:at + step]
            wet = np.fft.irfft(np.fft.rfft(x, size2, axis=0) * shape, size2, axis=0)[:len(x) + k]
            out[at:at + len(wet)] += (wet * mix).astype(np.float32)[:len(out) - at]
        return out, sr
    if kind == "denoise":
        return pipe(data, sr, f"afftdn=nr={_num(op, 'db', 1, 60, 12):g}")
    if kind == "resample":
        target = int(_num(op, "rate", 8000, 192000))
        return resample(data, sr, target), target
    if kind == "channels":
        c = int(_num(op, "count", 1, 2))
        mono = data.mean(axis=1, keepdims=True)
        return (mono if c == 1 else (data if data.shape[1] == 2 else np.repeat(mono, 2, axis=1))), sr
    thr = 10 ** (_num(op, "db", -90, -10, -45) / 20)  # trim_silence
    loud = np.flatnonzero(np.abs(data).max(axis=1) > thr)
    if not len(loud):
        raise AudioError("Everything is quieter than that threshold.")
    pad = int(_num(op, "pad", 0, 5, 0.05) * sr)
    return data[max(0, loud[0] - pad):loud[-1] + pad + 1], sr


def speech_span(data: np.ndarray, sr: int) -> tuple[int, int]:
    """Where the voice starts and ends, with a little room for a breath and the last sound."""
    level, w = np.abs(data).max(axis=1), max(1, sr // 100)
    n = len(level) // w
    if not n or level.max() < 1e-5:
        return 0, len(data)
    blocks = level[:n * w].reshape(n, w).max(axis=1)
    on = np.flatnonzero(blocks > level.max() * .02)
    return max(0, int(on[0] * w - .02 * sr)), min(len(data), int((on[-1] + 1) * w + .06 * sr))


def fit(data: np.ndarray, sr: int, seconds: float, top: float = 1.25, exact: bool = False) -> tuple[np.ndarray, dict[str, float]]:
    """Makes a line as long as its place in a film. The pitch stays, and the pace changes by `top` at most.

    Without `exact`, a line that is short enough keeps its pace. What still does not fit is reported as `over`, never cut off."""
    a, b = speech_span(data, sr)
    clip, natural = data[a:b], (b - a) / sr
    need = natural / seconds
    ratio = min(need, top) if need > 1.005 else max(need, 1 / min(top, 1.15)) if exact and need < .995 else 1.0
    if ratio != 1.0:
        clip = pipe(clip, sr, _tempo(ratio))[0]  # measured on real lines: it keeps a single voice cleaner than rubberband
    want = round(seconds * sr)
    if (ratio == need or need <= 1.005) and len(clip) > want:
        clip = clip[:want]  # rounding only
    if len(clip) > 2:
        clip = clip.copy()
        k = min(len(clip) // 2, int(.005 * sr))
        clip[:k] *= np.linspace(0, 1, k, dtype=np.float32)[:, None]
        clip[len(clip) - k:] *= np.linspace(1, 0, k, dtype=np.float32)[:, None]
    over = round(max(0.0, len(clip) / sr - seconds), 3)
    if exact and len(clip) < want:
        clip = np.concatenate([clip, np.zeros((want - len(clip), clip.shape[1]), np.float32)])
    return clip, {"natural": round(natural, 3), "ratio": round(ratio, 4), "over": over if over > .05 else 0.0, "cut": round(a / sr, 4)}


def to_lufs(data: np.ndarray, sr: int, target: float, true_peak: float) -> tuple[np.ndarray, dict[str, Any]]:
    before = loudness(data, sr)["lufs"]
    if before is None:
        raise AudioError("The recording is too short or too quiet to measure its loudness.")
    out = data * 10 ** ((target - before) / 20)
    peak = loudness(out, sr)["true_peak"]
    limited = peak is not None and peak > true_peak
    if limited:
        limit = 10 ** ((true_peak - 0.1) / 20)
        hi = max(192000, sr * 4)
        out = pipe(out, sr, f"aresample={hi},alimiter=limit={limit:.6f}:level=false:attack=2:release=60,aresample={sr}")[0]
    return out, {"before": before, "limited": limited}


def render(source: Path, ops: list[dict[str, Any]], cache: Path) -> Path:
    """Apply the edit list to the untouched source. Every step is cached so undo and redo are instant."""
    st = source.stat()
    key = hashlib.sha1(f"{source}|{st.st_mtime_ns}|{st.st_size}|{Tools.rubberband}".encode())
    folder = cache / "edits"
    folder.mkdir(parents=True, exist_ok=True)
    files = []
    for op in ops:
        key.update(json.dumps(op, sort_keys=True).encode())
        files.append(folder / f"{key.hexdigest()}.wav")
    start = next((i for i in range(len(ops), 0, -1) if files[i - 1].exists()), 0)
    if start == len(ops):
        return files[-1] if ops else source
    data, sr = load(files[start - 1] if start else source)
    for i in range(start, len(ops)):
        data, sr = apply_op(data, sr, ops[i])
        if not len(data):
            raise AudioError("Nothing would be left after this edit.")
        save(files[i], data, sr, "FLOAT")
    return files[-1]


# ---- Export ----
FORMATS = {
    "wav": {"ext": "wav", "label": "WAV"}, "flac": {"ext": "flac", "label": "FLAC"}, "mp3": {"ext": "mp3", "label": "MP3"},
    "m4a": {"ext": "m4a", "label": "M4A (AAC)"}, "opus": {"ext": "ogg", "label": "OGG Opus"},
}
PRESETS = [
    {"id": "original", "label": "Original model output", "about": "Untouched samples in a WAV file", "options": {"format": "wav", "bit_depth": 16}},
    {"id": "reference", "label": "Voice cloning", "about": "Mono 24-bit WAV, peak at -3 dBFS", "options": {"format": "wav", "bit_depth": 24, "channels": 1, "peak_db": -3}},
    {"id": "video", "label": "Video editing", "about": "48 kHz 24-bit WAV at -16 LUFS", "options": {"format": "wav", "sample_rate": 48000, "bit_depth": 24, "lufs": -16, "true_peak": -1}},
    {"id": "lipsync", "label": "Lip-sync reference", "about": "Mono 16 kHz 16-bit WAV", "options": {"format": "wav", "sample_rate": 16000, "bit_depth": 16, "channels": 1}},
    {"id": "social", "label": "Social media", "about": "MP3 192 kbps at -14 LUFS", "options": {"format": "mp3", "sample_rate": 44100, "bitrate": 192, "lufs": -14, "true_peak": -1}},
    {"id": "voice-message", "label": "Voice message", "about": "Mono OGG Opus, 48 kHz, 48 kbps. Works in Telegram", "options": {"format": "opus", "sample_rate": 48000, "channels": 1, "bitrate": 48}},
]


def export(source: Path, target: Path, o: dict[str, Any]) -> dict[str, Any]:
    fmt = o.get("format", "wav")
    if fmt not in FORMATS:
        raise AudioError(f"Unknown format “{fmt}”.")
    data, sr = load(source)
    notes: list[str] = []
    if o.get("channels") in (1, 2):
        data = apply_op(data, sr, {"op": "channels", "count": o["channels"]})[0]
    rate = int(o.get("sample_rate") or sr)
    if not 8000 <= rate <= 192000:
        raise AudioError("The sample rate must be between 8000 and 192000 Hz.")
    if fmt == "opus" and rate not in (8000, 12000, 16000, 24000, 48000):
        notes.append(f"Opus does not support {rate} Hz, so 48000 Hz was used.")
        rate = 48000
    if fmt == "mp3" and rate not in (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000):
        notes.append(f"MP3 does not support {rate} Hz, so 48000 Hz was used.")
        rate = 48000
    if rate > sr:
        notes.append(f"Converted from {sr} to {rate} Hz for compatibility. This adds no detail.")
    data, sr = resample(data, sr, rate), rate
    if o.get("lufs") is not None:
        tp = float(o.get("true_peak") if o.get("true_peak") is not None else -1)
        data, info = to_lufs(data, sr, float(o["lufs"]), tp)
        if info["limited"]:
            notes.append(f"Peaks were limited to stay under {tp:g} dBTP.")
    elif o.get("peak_db") is not None:
        data = apply_op(data, sr, {"op": "normalize_peak", "db": float(o["peak_db"])})[0]
    if float(np.abs(data).max(initial=0)) > 1:
        notes.append("Some samples were above full scale and were clipped.")
    depth = int(o.get("bit_depth") or 16)
    codec = {"wav": ["-c:a", {16: "pcm_s16le", 24: "pcm_s24le", 32: "pcm_f32le"}.get(depth, "pcm_s16le")],
             "flac": ["-c:a", "flac", "-sample_fmt", "s16" if depth == 16 else "s32", *([] if depth == 16 else ["-bits_per_raw_sample", "24"])],
             "mp3": ["-c:a", "libmp3lame", "-b:a", f"{int(o.get('bitrate') or 192)}k"],
             "m4a": ["-c:a", "aac", "-b:a", f"{int(o.get('bitrate') or 192)}k", "-movflags", "+faststart"],
             "opus": ["-c:a", "libopus", "-b:a", f"{int(o.get('bitrate') or 64)}k", "-application", "voip" if data.shape[1] == 1 else "audio"]}[fmt]
    meta = [x for k, v in (o.get("metadata") or {}).items() if v and re.fullmatch(r"[a-z_]{1,20}", k) for x in ("-metadata", f"{k}={v}")]
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.stem}.part{target.suffix}")
    try:
        ff(["-y", "-f", "f32le", "-ar", str(sr), "-ac", str(data.shape[1]), "-i", "-", *codec, *meta, str(tmp)], data.astype(np.float32).tobytes())
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return {**describe(target), "file": str(target), "notes": notes}


ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_name(name: str, fallback: str = "audio") -> str:
    n = ILLEGAL.sub("_", name).strip(" .")[:120].strip(" .")
    if re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?", n):
        n = "_" + n
    return n or fallback


def unique(path: Path) -> Path:
    if not path.exists():
        return path
    for i in range(2, 100000):
        p = path.with_name(f"{path.stem} ({i}){path.suffix}")
        if not p.exists():
            return p
    raise AudioError("Could not find a free file name.")
