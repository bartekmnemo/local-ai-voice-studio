"""Subtitles for finished recordings.

The words are known, so no speech recognition is needed. A long text is split where a reader would pause, and the
splits are matched to the pauses in the recording."""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import numpy as np

from .audio import load, speech_span
from .splice import energy
from .textproc import spoken

WIDTH, ROWS = 42, 2  # the usual size of a subtitle
READING = 17  # letters per second that a viewer reads with ease
GRID = 0.04
WIDE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
STOP, REST = re.compile(r"[.!?…。！？][\"'”’»)\]]*$"), re.compile(r"[,;:–—、，；：][\"'”’»)\]]*$")
# A subtitle should not end with one of these short words.
CLINGS = {"a", "an", "the", "of", "to", "in", "on", "at", "for", "and", "or", "but", "with", "my", "your", "his", "her", "i", "is", "that",
          "w", "z", "o", "u", "i", "na", "do", "od", "po", "za", "ze", "we", "że", "nie", "się", "ale", "lub", "dla", "to", "jak", "gdy"}


def _size(t: str) -> int:
    return len(t) + len(WIDE.findall(t))  # these signs are twice as wide


def _words(text: str) -> tuple[list[str], str]:
    """Words, or single signs in languages that are written without spaces."""
    if len(WIDE.findall(text)) * 3 > len(text):
        return re.findall(r"[A-Za-z0-9'’\-]+[^\w\s]*|\S[、。，！？；：…」』”]*", text), ""
    out: list[str] = []
    for w in text.split():
        if re.fullmatch(r"[^\w]+", w) and out:
            out[-1] += " " + w  # a lone dash stays with the word before it
        else:
            out += [w[i:i + WIDTH] for i in range(0, len(w), WIDTH)]
    return out, " "


def _wrap(words: list[str], sep: str) -> str | None:
    """One or two rows of similar length, or nothing if the words need more room."""
    whole = sep.join(words)
    if _size(whole) <= WIDTH:
        return whole
    best = None
    for i in range(1, len(words)):
        a, b = sep.join(words[:i]), sep.join(words[i:])
        if max(_size(a), _size(b)) <= WIDTH:
            cost = abs(_size(a) - _size(b)) - (12 if STOP.search(a) else 8 if REST.search(a) else -10 if words[i - 1].lower() in CLINGS else 0)
            if best is None or cost < best[0]:
                best = (cost, f"{a}\n{b}")
    return best[1] if best else None


def split(text: str) -> list[tuple[int, int, str]]:
    """The subtitles of a text: first word, the word after the last one, and the rows."""
    words, sep = _words(text)
    n = len(words)
    best: list[tuple[float, int, str]] = [(0.0, 0, "")] + [(np.inf, 0, "")] * n
    for j in range(1, n + 1):
        end = words[j - 1]
        edge = 0 if j == n or STOP.search(end) else 1.2 if REST.search(end) else 5 if end.lower() in CLINGS else 3
        for i in range(j - 1, -1, -1):
            if _size(sep.join(words[i:j])) > WIDTH * ROWS + 1:
                break
            rows = _wrap(words[i:j], sep)
            if rows is None:
                continue
            short = max(0.0, 1 - _size(rows) / 24) * 2
            whole = (i == 0 or STOP.search(words[i - 1])) and (j == n or STOP.search(end))
            inside = sum(bool(STOP.search(w)) for w in words[i:j - 1]) * (.4 if whole else 1.6)  # half a sentence should not share its place
            cost = best[i][0] + 1 + edge + short + inside
            if cost < best[j][0]:
                best[j] = (cost, i, rows)
    out, j = [], n
    while j:
        _, i, rows = best[j]
        out.append((i, j, rows))
        j = i
    return out[::-1]


def _place(words: list[str], cuts: list[int], x: np.ndarray, sr: int, turns: set[int]) -> list[tuple[float, float]]:
    """For every cut between two words: when the words before it end, and when the words after it start.
    `turns` are the cuts where somebody else begins to speak."""
    e = energy(x, sr)
    quiet = e < np.percentile(e, 95) - 30
    runs, start = [], None
    for i, q in enumerate([*quiet.tolist(), False]):
        if q and start is None:
            start = i
        elif not q and start is not None:
            if i - start >= 6:
                runs.append((start, i))
            start = None
    pause = np.zeros(len(e))
    for a, b in runs:
        pause[a:b] = min(.6, (b - a) / 100)
    # A clear pause that no punctuation explains is a sign of a wrong match. Counted before and after every moment.
    before, after = np.zeros(len(e)), np.zeros(len(e))
    for a, b in runs:
        if a and b < len(e) and b - a >= 15:
            before[b:] += pause[a]
            after[a:] += pause[a]
    step = max(round(GRID * 100), len(e) // 2500)  # coarser in long recordings, so that the tables stay small
    at = np.arange(0, len(e), step)
    voiced = np.cumsum(pause == 0)[at] / 100
    letters = np.cumsum([0] + [max(1, _size(re.sub(r"[\W_]", "", w))) + .6 for w in words])
    rate = voiced[-1] / letters[-1]  # seconds per letter in this recording
    # Places with punctuation come first, also those inside a subtitle, because a voice pauses there.
    marks = [i + 1 for i, w in enumerate(words[:-1]) if STOP.search(w) or REST.search(w) or i + 1 in turns]
    cost, back, last, prev = np.zeros(1), [], 0, np.zeros(1, int)
    before, after, here = before[at], after[at], pause[at]
    for m in marks:
        # Only moments not too far from where the letters alone would put this place.
        now = np.flatnonzero(np.abs(voiced - letters[m] * rate) <= 4 + .12 * voiced[-1])
        want, rest = (letters[m] - letters[last]) * rate, here[now]
        own = (.5 - rest * 1.5 if STOP.search(words[m - 1]) else .2 - rest * .9) + np.where(rest > 0, 0, .12)
        total = cost[None] + np.abs(np.abs(voiced[now][:, None] - voiced[prev][None]) - want) / max(.35, want ** .5)
        total += np.maximum(0, before[now][:, None] - after[prev][None]) + np.where(now[:, None] > prev[None], 0, 99)
        k = np.argmin(total, axis=1)
        back.append((now, k))
        cost, last, prev = total[np.arange(len(now)), k] + own, m, now
    want = (letters[-1] - letters[last]) * rate
    cost = cost + np.abs(voiced[-1] - voiced[prev] - want) / max(.35, want ** .5) + before[-1] - np.minimum(before[-1], after[prev])
    i, spots = int(np.argmin(cost)), {}
    for m, (now, k) in zip(marks[::-1], back[::-1]):
        spots[m] = int(now[i])
        i = int(k[i])
    # The other places are counted from their neighbours, at the pace of the voice right there.
    count, known = np.cumsum(pause == 0), {0: 0, len(words): len(e) - 1, **{m: int(at[i]) for m, i in spots.items()}}
    out = []
    for c in cuts:
        if c in known:
            f = known[c]
        else:
            p, n = max(k for k in known if k < c), min(k for k in known if k > c)
            want = count[known[p]] + (count[known[n]] - count[known[p]]) * (letters[c] - letters[p]) / (letters[n] - letters[p])
            near = np.arange(known[p] + 1, max(known[p] + 2, known[n]))
            off = np.abs(count[near] - want) / 100
            f = int(near[np.argmin(off + np.clip(e[near] - np.percentile(e, 95), -30, 0) * .01 - np.minimum(pause[near], .3))])
        run = next(((a, b) for a, b in runs if a <= f < b), (f, f))
        out.append((run[0] / 100, run[1] / 100))
    return out


def _shown(g: dict[str, Any]) -> list[str]:
    """The words of every part as the user wrote them. The parts themselves may hold respelled words for the model."""
    said = [spoken(r["text"] or "").split() for r in g["segments"]]
    want = spoken(g["clean_text"]).split()
    flat = [w for p in said for w in p]
    if not flat or flat == want:
        return [" ".join(p) for p in said]
    home = [i for i, p in enumerate(said) for _ in p]
    out: list[list[str]] = [[] for _ in said]
    for _, a, b, c, d in SequenceMatcher(None, flat, want, autojunk=False).get_opcodes():
        for k in range(c, d):
            at = a + (k - c) * (b - a) // max(1, d - c)  # a changed phrase keeps its place
            out[home[min(at, len(home) - 1)]].append(want[k])
    return [" ".join(p) for p in out]


def parts(g: dict[str, Any], length: float) -> list[dict[str, Any]]:
    """What is said when, as far as the recording itself knows."""
    rows = g["segments"]
    if not rows and g["kind"] == "dialogue":  # a scene made in one piece: one turn in each row, after the name of the voice
        names = [f"{n}: " for n in (g["voice_name"] or "").split(", ")]
        said = [spoken(next((r[len(n):] for n in names if r.startswith(n)), r)) for r in g["clean_text"].split("\n")]
        return [{"text": "\n".join(r for r in said if r), "start": 0.0, "end": length, "who": ""}]
    if not rows:
        return [{"text": spoken(g["clean_text"]), "start": 0.0, "end": length, "who": ""}]
    words = [spoken(r.get("clean") or r["text"] or "") for r in rows] if g["kind"] == "dialogue" else _shown(g)
    return [{"text": t, "start": r["start"], "end": r["end"], "who": r.get("voice_name") or ""} for t, r in zip(words, rows) if t and r.get("file")]


def cues(items: list[dict[str, Any]], x: np.ndarray, sr: int, shift: float = 0.0) -> list[dict[str, Any]]:
    """Subtitles of one recording. Each item: text (one row for each speaker), start, end, who. `shift` is where the recording starts in a longer file."""
    out = []
    for p in items:
        a, b = int(p["start"] * sr), min(len(x), int(p["end"] * sr))
        if b - a < sr * .05:
            continue
        lo, hi = speech_span(x[a:b], sr)
        clip, zero, words, subs, turns = x[a + lo:a + hi], (a + lo) / sr, [], [], set()
        for row in p["text"].split("\n"):
            subs += [(i + len(words), j + len(words), rows) for i, j, rows in split(row)]
            words += _words(row)[0]
            turns.add(len(words))
        end = len(clip) / sr
        spots = _place(words, [j for _, j, _ in subs[:-1]], clip, sr, turns) if len(subs) > 1 else []
        times = np.maximum.accumulate([0.0, *[t for s in spots for t in s], end]).tolist()  # never back in time
        for k, (_, _, rows) in enumerate(subs):
            out.append({"start": zero + times[2 * k] + shift, "end": zero + max(times[2 * k + 1], times[2 * k] + .1) + shift, "text": rows, "who": p.get("who") or ""})
    return out


def of_recording(g: dict[str, Any], file: Path, shift: float = 0.0, who: str | None = None) -> list[dict[str, Any]]:
    x, sr = load(file)
    items = parts(g, len(x) / sr)
    return cues(items if who is None else [{**p, "who": who} for p in items], x, sr, shift)


def save(path: Path, all_cues: list[dict[str, Any]], names: bool = False) -> list[str]:
    """Players and editing programs on Windows read this encoding without guessing. A recording without words gets no file."""
    if not all_cues:
        return []
    path.write_text(srt(all_cues, names), "utf-8-sig", newline="\r\n")
    return [str(path)]


def srt(all_cues: list[dict[str, Any]], names: bool = False) -> str:
    """An SRT file. Short subtitles stay a little longer, as long as the next one leaves room."""
    def stamp(t: float) -> str:
        ms = max(0, round(t * 1000))
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"
    order, out = sorted(all_cues, key=lambda c: c["start"]), []
    for i, c in enumerate(order):
        room = order[i + 1]["start"] - .04 if i + 1 < len(order) else np.inf
        end = max(c["end"], min(room, max(c["end"] + .25, c["start"] + 1, c["start"] + min(6, _size(c["text"]) / READING))))
        who = f"{c['who']}: " if names and c["who"] and (not i or order[i - 1]["who"] != c["who"]) else ""
        out.append(f"{i + 1}\n{stamp(c['start'])} --> {stamp(end)}\n{who}{c['text']}\n")
    return "\n".join(out)
