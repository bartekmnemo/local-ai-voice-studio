"""The timeline editor: clips on tracks, mixed into one file.

A clip never changes a recording. It names the file, the effects on it, the part that is heard (`a` to `b`, seconds) and its place (`at`)."""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from . import audio

LONGEST = 12 * 3600
TRACKS = 8
BLOCK = 30  # seconds mixed at once, so that a long recording does not have to fit in memory


def _n(v: Any, lo: float, hi: float, default: float) -> float:
    return min(hi, max(lo, float(v))) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else default


def length(c: dict[str, Any]) -> float:
    return float(c["b"]) - float(c["a"])


def spoken(c: dict[str, Any]) -> float:
    """Where the clip ends for whatever follows it. An echo may still die away after that."""
    return float(c["at"]) + length(c) - float(c.get("tail") or 0)


def prepare(items: list[dict[str, Any]], cache: Path) -> list[dict[str, Any]]:
    """Files with their effects applied. Finished ones come from the cache, so this is quick the second time."""
    def one(x: dict[str, Any]) -> dict[str, Any]:
        src = Path(x["src"])
        if not src.is_file():
            return {"missing": True}
        f = audio.render(src, x.get("ops") or [], cache)
        try:
            i = sf.info(str(f))
            return {"file": str(f), "dur": i.frames / i.samplerate, "sr": i.samplerate, "ch": i.channels}
        except sf.LibsndfileError:
            p = audio.ffprobe(f)
            return {"file": str(f), "dur": p["duration"], "sr": p["sample_rate"], "ch": p["channels"]}
    with ThreadPoolExecutor(4) as pool:
        keys = [json.dumps([x["src"], x.get("ops") or []], sort_keys=True) for x in items]
        first = {k: x for k, x in reversed(list(zip(keys, items)))}
        made = dict(zip(first, pool.map(one, first.values())))
    return [made[k] for k in keys]


def fades(clips: list[dict[str, Any]]) -> dict[str, tuple[float, float]]:
    """Fades of every clip. Two clips that overlap on one track blend into each other. The page works by the same rule."""
    out = {c["id"]: [float(c.get("fin") or 0), float(c.get("fout") or 0)] for c in clips}
    rows: dict[str, list[dict[str, Any]]] = {}
    for c in clips:
        rows.setdefault(c["track"], []).append(c)
    for row in rows.values():
        row.sort(key=lambda c: c["at"])
        for p, c in zip(row, row[1:]):
            tail = float(p.get("tail") or 0)  # an echo that dies away under the next clip is no overlap
            over = spoken(p) - c["at"]
            if .001 < over < min(length(p), length(c)):
                out[p["id"]][1] = max(out[p["id"]][1], over + tail)
                out[c["id"]][0] = max(out[c["id"]][0], over)
    return {k: (a, b) for k, (a, b) in out.items()}


def audible(doc: dict[str, Any]) -> list[tuple[dict[str, Any], float]]:
    """Clips that are heard, with their volume."""
    tracks = {t["id"]: t for t in doc.get("tracks") or []}
    solo = any(t.get("solo") for t in tracks.values())
    out = []
    for c in doc.get("clips") or []:
        t = tracks.get(c["track"])
        if t and not c.get("off") and not t.get("mute") and (t.get("solo") or not solo) and length(c) > 0:
            out.append((c, 10 ** ((_n(c.get("gain"), -60, 40, 0) + _n(t.get("gain"), -60, 40, 0)) / 20)))
    return out


def mix(doc: dict[str, Any], cache: Path, start: float = 0, end: float | None = None, tell: Callable[[float], None] | None = None) -> Path:
    """Mixes everything, or the part between two times, into one file. Missing recordings stay silent."""
    heard = audible(doc)
    made = prepare([c for c, _ in heard], cache)
    parts = [(c, g, m) for (c, g), m in zip(heard, made) if not m.get("missing")]
    if not parts:
        raise audio.AudioError("There is nothing to hear on the timeline.")
    last = max(c["at"] + length(c) for c, _, _ in parts)
    end = last if end is None else min(end, last)
    if end - start < .01:
        raise audio.AudioError("There is nothing to hear on the timeline.")
    if end - start > LONGEST:
        raise audio.AudioError("The timeline is too long. Twelve hours is the limit.")
    sr, ch = max(m["sr"] for _, _, m in parts), max(min(2, m["ch"]) for _, _, m in parts)
    soft = fades([c for c, _, _ in parts])
    plan = [[m["file"], round(c["at"], 5), round(c["a"], 5), round(c["b"], 5), round(g, 5), *(round(x, 4) for x in soft[c["id"]])] for c, g, m in parts]
    key = hashlib.sha1(json.dumps([plan, [Path(p[0]).stat().st_mtime_ns for p in plan], start, end, sr, ch]).encode()).hexdigest()
    target = cache / "edits" / f"mix-{key}.wav"
    if target.exists():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    ready: dict[str, np.ndarray] = {}

    def sound(c: dict[str, Any], g: float, m: dict[str, Any]) -> np.ndarray:
        """The clip as it is heard: its part of the file, at the rate and width of the mix, faded."""
        try:
            with sf.SoundFile(m["file"]) as f:  # only the needed part, because one long file may be cut into hundreds of clips
                f.seek(min(f.frames, round(c["a"] * f.samplerate)))
                x = f.read(max(0, round(length(c) * f.samplerate)), dtype="float32", always_2d=True)
        except sf.LibsndfileError:
            x, r = audio.load(Path(m["file"]))
            x = x[round(c["a"] * r):round(c["b"] * r)]
        x = audio.resample(x, m["sr"], sr)
        x = np.repeat(x.mean(axis=1, keepdims=True), ch, axis=1) if x.shape[1] != ch else x.copy()
        n = len(x)
        fin, fout = soft[c["id"]]
        for k, back in ((min(n, round(max(fin, .002) * sr)), False), (min(n, round(max(fout, .002) * sr)), True)):  # two milliseconds, so that no cut clicks
            if k:
                ramp = np.sin(np.linspace(0, math.pi / 2, k, dtype=np.float32))[:, None]
                if back:
                    x[n - k:] *= ramp[::-1]
                else:
                    x[:k] *= ramp
        return x * g

    peak, total, step = 0.0, round((end - start) * sr), BLOCK * sr
    try:
        with sf.SoundFile(str(tmp), "w", sr, ch, "FLOAT", format="WAV" if total * ch * 4 < 2 ** 32 - 1000 else "RF64") as out:
            for at in range(0, total, step):
                n = min(step, total - at)
                block = np.zeros((n, ch), np.float32)
                for c, g, m in parts:
                    p = round((c["at"] - start) * sr) - at  # where the clip starts, counted from this block
                    if p >= n or p + length(c) * sr <= 0:
                        ready.pop(c["id"], None)
                        continue
                    if c["id"] not in ready:
                        ready[c["id"]] = sound(c, g, m)
                    x = ready[c["id"]]
                    i, j = max(0, -p), min(len(x), n - p)
                    if j > i:
                        block[p + i:p + j] += x[i:j]
                    if p + len(x) <= n:
                        del ready[c["id"]]
                peak = max(peak, float(np.abs(block).max()))
                out.write(block)
                if tell:
                    tell((at + n) / total)
        if peak > .98:  # several loud clips at once
            loud = target.with_suffix(".lim")
            audio.ff(["-y", "-i", str(tmp), "-af", "alimiter=limit=0.97:level=false:attack=3:release=80", "-c:a", "pcm_f32le", "-rf64", "auto", "-f", "wav", str(loud)], timeout=3600)
            tmp.unlink()
            loud.replace(target)
        else:
            tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)
    return target


def piece(path: Path, start: float, seconds: float) -> tuple[np.ndarray, int]:
    """A short part of a file for playing the timeline."""
    try:
        with sf.SoundFile(str(path)) as f:
            f.seek(min(f.frames, max(0, round(start * f.samplerate))))
            return f.read(round(seconds * f.samplerate), dtype="float32", always_2d=True)[:, :2], f.samplerate
    except sf.LibsndfileError:
        x, r = audio.load(path)
        return x[round(start * r):round((start + seconds) * r), :2], r


def level(path: Path, a: float, b: float) -> dict[str, float | None]:
    """How loud a part sounds. Very short parts have no loudness, so they get the peak only."""
    x, sr = piece(path, a, b - a)
    peak = float(np.abs(x).max()) if len(x) else 0.0
    return {"lufs": audio.loudness(x, sr)["lufs"] if len(x) else None, "peak": round(20 * math.log10(peak), 2) if peak > 1e-5 else None}


# ---- Laying out recordings ----
def lay(parts: list[dict[str, Any]], name: str) -> dict[str, Any]:
    """`parts`: file, dur, who, text, and either `at` or `pause` (seconds). The speakers with most to say get tracks of their own."""
    talk: dict[str, float] = {}
    for p in parts:
        talk[p["who"]] = talk.get(p["who"], 0) + p["dur"]
    order = list(talk) if len(talk) <= TRACKS else [w for w in talk if w in sorted(talk, key=lambda w: -talk[w])[:TRACKS - 1]]
    tracks = [{"id": f"t{i + 1}", "name": w, "gain": 0} for i, w in enumerate(order)]
    if len(order) < len(talk):
        tracks.append({"id": f"t{len(order) + 1}", "name": "+", "gain": 0})
    where = {w: f"t{i + 1}" for i, w in enumerate(order)}
    clips, end = [], 0.0
    for i, p in enumerate(parts):
        at = p["at"] if p.get("at") is not None else end + (p.get("pause") or 0)
        end = at + p["dur"]
        clips.append({"id": f"c{i + 1}", "track": where.get(p["who"], tracks[-1]["id"]), "src": p["file"], "ops": [], "at": round(at, 4), "a": round(p.get("a") or 0, 4), "b": round((p.get("a") or 0) + p["dur"], 4), "gain": 0,
                      "text": p.get("text") or "", **{k: p[k] for k in ("line", "g") if p.get(k)}})
    return {"name": name, "tracks": tracks, "clips": clips, "known": [p["line"] for p in parts if p.get("line")]}


def sync(doc: dict[str, Any], parts: list[dict[str, Any]], follow: bool = True) -> dict[str, int]:
    """Brings passages that were recorded again, added or deleted since the edit into it. Everything else stays where it was put.

    With `follow`, what comes later moves when a passage gets longer or shorter. Lines with fixed times in a film stay."""
    clips, now, done = doc["clips"], {p["line"]: p for p in parts}, {"changed": 0, "added": 0, "removed": 0}
    known = set(doc.get("known") or [])

    def shift(after: float, by: float, but: str = "") -> None:
        for c in clips if follow else ():
            if c["at"] >= after - .001 and c["id"] != but:
                c["at"] = round(max(0.0, c["at"] + by), 4)
    for line in dict.fromkeys(c["line"] for c in clips if c.get("line")):
        mine = sorted((c for c in clips if c.get("line") == line), key=lambda c: c["at"])
        p, c = now.get(line), mine[0]
        if p and all(x.get("g") == p["g"] and x["src"] == p["file"] for x in mine):
            continue
        end = max(spoken(x) for x in mine)
        for x in mine if not p else mine[1:]:
            clips.remove(x)
        if not p:
            done["removed"] += 1
            after = min((x["at"] for x in clips if x["at"] >= end - .001), default=end)
            shift(end, c["at"] - after)
            continue
        c.update(src=p["file"], g=p["g"], a=0, b=round(p["dur"], 4), text=p.get("text") or "", ops=[o for o in c.get("ops") or [] if o["op"] != "trim"])
        ratio = math.prod(float(o.get("ratio") or 1) for o in c["ops"] if o["op"] in ("speed", "stretch"))
        c["b"] = round(c["b"] / ratio + float(c.get("tail") or 0), 4)
        shift(end, spoken(c) - end, c["id"])
        done["changed"] += 1
    ids, before = {c["id"] for c in clips}, None
    for p in parts:
        if p["line"] not in known:
            prev = [c for c in clips if c.get("line") == before] if before else []
            pause = p.get("pause") or 0
            if p.get("at") is not None:
                at, track = p["at"], doc["tracks"][0]["id"]
            elif prev:
                track, start = prev[-1]["track"], max(spoken(c) for c in prev)
                at = start + pause
                shift(start, pause + p["dur"])
            else:
                at, track = max((c["at"] + length(c) for c in clips), default=0) + pause if clips and before else 0, doc["tracks"][0]["id"]
                if at == 0:
                    shift(0, p["dur"] + .5)
            track = next((t["id"] for t in doc["tracks"] if t["name"] == p["who"]), track)
            k = len(clips) + 1
            while f"c{k}" in ids:
                k += 1
            ids.add(f"c{k}")
            clips.append({"id": f"c{k}", "track": track, "src": p["file"], "ops": [], "at": round(at, 4), "a": 0, "b": round(p["dur"], 4), "gain": 0, "text": p.get("text") or "", "line": p["line"], "g": p["g"]})
            known.add(p["line"])
            done["added"] += 1
        if any(c.get("line") == p["line"] for c in clips):  # the user may have deleted it
            before = p["line"]
    doc["known"] = [p["line"] for p in parts if p["line"] in known]
    return done
