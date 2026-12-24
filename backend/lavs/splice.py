"""Finds one word inside a recording and swaps it for a newly spoken one.

No speech recognition is needed. The same voice says the words before and after the spot, and those two helpers are
matched to the recording by sound (dynamic time warping). Whatever is left between them is the word itself."""
from __future__ import annotations

import re

import numpy as np

from .textproc import TextError, _balance_pairs, spoken

HOP = 0.01
PACE = 0.7  # price of a change of pace between a helper and the recording
LAST, SKIP = 50, 4.5  # up to 0.5 s of a helper's end may stay unmatched, at this price per frame
LENGTH = 12  # price of a word being much longer or shorter than its letters suggest


def _mono(x: np.ndarray) -> np.ndarray:
    return x.mean(axis=1) if x.ndim == 2 else x


def energy(x: np.ndarray, sr: int, win: float = 0.02, hop: float = HOP) -> np.ndarray:
    """Level in dB per hop, centred on it."""
    n, h = int(win * sr), int(hop * sr)
    c = np.concatenate([[0.0], np.cumsum(np.pad(_mono(x).astype(np.float64), (n // 2, n)) ** 2)])
    i = np.arange(len(x) // h + 1) * h
    return 10 * np.log10((c[i + n] - c[i]) / n + 1e-9)


def features(x: np.ndarray, sr: int, like: tuple[np.ndarray, np.ndarray] | None = None) -> tuple[np.ndarray, tuple[np.ndarray, np.ndarray]]:
    """Cepstra with their slopes, one row per hop. `like` is the scale of another recording: a few words have
    a different average than a whole paragraph, so both must be measured with the same one."""
    x = _mono(x)
    n, h, size = int(0.025 * sr), int(HOP * sr), 2 ** int(np.ceil(np.log2(0.025 * sr)))
    count = len(x) // h + 1
    x = np.pad(x, (n // 2, n + h))
    x = np.append(x[0], x[1:] - 0.97 * x[:-1])
    spec = np.abs(np.fft.rfft(np.stack([x[i * h:i * h + n] for i in range(count)]) * np.hanning(n), size)) ** 2
    mel = lambda f: 2595 * np.log10(1 + f / 700)  # noqa: E731
    edges, f = np.linspace(mel(80), mel(7600), 42), mel(np.fft.rfftfreq(size, 1 / sr))
    bank = np.stack([np.clip(np.minimum((f - a) / (b - a), (c - f) / (c - b)), 0, None) for a, b, c in zip(edges, edges[1:], edges[2:])], axis=1)
    m = np.log(spec @ bank + 1e-7 * max(float(spec.max()), 1e-9))
    k = np.arange(m.shape[1])
    c = m @ np.cos(np.pi / m.shape[1] * (k[:, None] + 0.5) * np.arange(14))
    like = like or (c.mean(axis=0), c.std(axis=0) + 1e-6)
    c = (c - like[0]) / like[1]
    c[:, 0] *= 1.5  # level contour, which is what separates words from pauses
    p = np.pad(c, ((2, 2), (0, 0)), mode="edge")
    return np.concatenate([c, p[4:] - p[:-4]], axis=1), like


def trimmed(x: np.ndarray, sr: int, below: float = 38, pad: float = 0.02) -> np.ndarray:
    e = energy(x, sr)
    loud = np.flatnonzero(e > e.max() - below)
    h, p = int(HOP * sr), int(pad * sr)
    return x[max(0, loud[0] * h - p):loud[-1] * h + p + 1]


def _open_end(a: np.ndarray, b: np.ndarray, start: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Cost of matching all of `a` with frames of `b` that end before frame j, for every j, and where that match began.
    `start` is the price of beginning at each frame. Every frame of `a` is paid for once, whatever the pace,
    so squeezing the helper into a short stretch brings no gain."""
    m = len(b) + 1
    dist = np.sqrt(np.maximum((a * a).sum(1)[:, None] + (b * b).sum(1)[None] - 2 * a @ b.T, 0))
    inf, k = np.full(m, np.inf), np.arange(m)

    def back(v: np.ndarray, n: int, fill: float) -> np.ndarray:
        return np.concatenate([np.full(n, fill), v[:-n]]) if n < m else np.full(m, fill)
    one, two, from1, from2, d1 = start.astype(float), inf, k, k, inf
    done, began, last = inf, k, len(a) - 1
    for i in range(len(a)):
        d = np.concatenate([[np.inf], dist[i]])
        p2, p3 = back(d, 1, np.inf), back(d, 2, np.inf)
        opts = np.stack([back(one, 1, np.inf) + d,                                  # the same pace
                         back(one, 2, np.inf) + (d + p2) / 2 + PACE,                # the recording is slower here
                         back(one, 3, np.inf) + (d + p2 + p3) / 3 + 2 * PACE,
                         back(two, 1, np.inf) + d + d1 + PACE])                     # the recording is faster here
        w = np.argmin(opts, axis=0)
        src = np.stack([back(from1, 1, 0), back(from1, 2, 0), back(from1, 3, 0), back(from2, 1, 0)])
        one, two, from1, from2, d1 = opts[w, k], one, src[w, k], from1, d
        if last - i <= min(LAST, last // 3):  # a helper drags out its last word, so part of its end may be left over
            total = one + SKIP * (last - i)
            began, done = np.where(total < done, from1, began), np.minimum(total, done)
    return done, began


def locate(x: np.ndarray, sr: int, before: tuple[np.ndarray, int] | None, after: tuple[np.ndarray, int] | None, plan: dict) -> tuple[float, float, float, float]:
    """Roughly where the word is, and the stretch around it that the helpers cover, in seconds."""
    (f, scale), e = features(x, sr), energy(x, sr)
    n, loud = len(f), np.flatnonzero(e > e.max() - 38)
    lead, end = int(loud[0]), int(loud[-1]) + 1
    k, long = np.arange(n + 1), end - lead

    def side(helper: tuple[np.ndarray, int] | None, text: str, cut: float, upto: float, feat: np.ndarray, zero: int) -> tuple[np.ndarray, np.ndarray]:
        """One side of the word, counted from its own end of the recording."""
        at = np.full(n + 1, np.inf)
        if text and not helper:  # no usable helper, so go by the number of letters
            return 0.15 * abs(k - zero - upto * long), np.full(n + 1, zero + int(cut * long))
        at[zero] = 0.0
        if cut:
            at[zero:] = 0.03 * abs(k[zero:] - zero - cut * long)
        if not helper:
            return at, k
        h = features(trimmed(*helper), helper[1], scale)[0]
        return _open_end(h[::-1] if feat is not f else h, feat, at)
    head, began = side(before, plan["before"], plan["cut_before"], plan["share_before"], f, lead)
    rest, ended = side(after, plan["after"], plan["cut_after"], plan["share_after"], f[::-1], n - end)
    rest, ended = rest[::-1], n - ended[::-1]
    voiced = np.concatenate([[0], np.cumsum(e[:n] > e.max() - 30)])
    usual = max(8.0, plan["share"] * voiced[end])
    best = (np.inf, lead, end)
    for d in range(5, min(n, int(usual * 4) + 150)):  # pauses do not count as part of the word's length
        c = head[:n + 1 - d] + rest[d:] + LENGTH * np.log((voiced[d:] - voiced[:n + 1 - d] + 1) / usual) ** 2
        i = int(np.argmin(c))
        if c[i] < best[0]:
            best = (float(c[i]), i, i + d)
    _, a, b = best
    # Matched frames were counted by position, so the match nearest to the word wins between equal ones.
    w0, w1 = int(began[a]) if plan["cut_before"] else 0, int(ended[b]) if plan["cut_after"] else n
    return a * HOP, b * HOP, max(0, min(w0, a)) * HOP, min(n, max(w1, b)) * HOP


NEAR = 40  # letters of context on each side: enough to recognise the place, short enough to be quick


def _letters(t: str) -> int:
    return len(re.sub(r"[\W_]", "", spoken(t)))


def plan(text: str, start: int, end: int, new: str) -> dict:
    """What has to be said to replace text[start:end], and which words around it show the way."""
    if not 0 <= start < end <= len(text) or not _letters(text[start:end]):
        raise TextError("Choose a word first.")
    old, new = text[start:end], re.sub(r"\s+", " ", new).strip()
    changed = bool(new) and new.casefold() != old.casefold()
    new = new or old
    if len(new) > 200:
        raise TextError("That is too long for a small correction. Use Edit to change the whole part.")
    left, right = text[:start], text[end:]

    def cut(t: str, tail: bool) -> int:
        """Where the context may end: at a pause in the sentence if there is one, else between words."""
        if _letters(t) <= NEAR * 1.5:
            return 0 if tail else len(t)
        spots = [m.end() for m in re.finditer(r"[.!?…,;:]\s+|\s+", t)] or list(range(1, len(t)))
        size = {s: _letters(t[s:] if tail else t[:s]) for s in spots}
        fit = [s for s in spots if NEAR * 0.5 <= size[s] <= NEAR and not (t[:s].count("[") > t[:s].count("]"))]
        good = [s for s in fit if re.search(r"[.!?…,;:]\s+$", t[:s])]
        return min(good or fit or spots, key=lambda s: abs(size[s] - NEAR))
    p, s = cut(left, True), cut(right, False)
    total = max(1, _letters(text))
    before = _balance_pairs([left[:p], left[p:], old + right])[1].strip()
    after = _balance_pairs([left + old, right[:s], right[s:]])[1].strip().lstrip(" ,.;:!?…\"'”’»)–—-")
    say = _balance_pairs([left[:p], left[p:] + new + right[:s], right[s:]])[1].strip()
    # One or two short words are too little to go by, so they are simply spoken again together with the word.
    few = lambda t: _letters(t) < 9  # noqa: E731
    lone_before, lone_after = not p and few(before), s == len(right) and few(after)
    own = _letters(old) + (_letters(left) if lone_before else 0) + (_letters(right) if lone_after else 0)
    return {"text": left + new + right, "say": say, "changed": changed, "before": "" if lone_before else before, "after": "" if lone_after else after,
            "cut_before": _letters(left[:p]) / total, "cut_after": _letters(right[s:]) / total,
            "share_before": 0 if lone_before else _letters(left) / total, "share_after": 0 if lone_after else _letters(right) / total, "share": own / total}


def repair(old: tuple[np.ndarray, int], new: tuple[np.ndarray, int], before: tuple[np.ndarray, int] | None, after: tuple[np.ndarray, int] | None,
           todo: dict) -> tuple[np.ndarray, tuple[float, float]]:
    """The old recording with the new version of one spot in it, and where that spot is now."""
    x, sr = _mono(old[0])[:, None], old[1]
    a, b, w0, w1 = locate(x, sr, before, after, todo)
    i, j = int(w0 * sr), len(x) if not todo["cut_after"] else min(len(x), int(w1 * sr))
    out, (s, e) = swap((x[i:j], sr), new, (a - i / sr, b - i / sr), not todo["before"], not todo["after"])
    return np.concatenate([x[:i], out, x[j:]]), (s + i / sr, e + i / sr)


def follow(a: np.ndarray, b: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Matches two versions of the same sentence. For every frame of `a`: its frame in `b`, and how different they sound."""
    dist = np.sqrt(np.maximum((a * a).sum(1)[:, None] + (b * b).sum(1)[None] - 2 * a @ b.T, 0))
    n, m = dist.shape
    cost, step = np.full((n + 1, m + 1), np.inf), np.zeros((n + 1, m + 1), np.int8)
    cost[0, 0] = 0
    for s in range(2, n + m + 1):  # one anti-diagonal at a time
        i = np.arange(max(1, s - m), min(n, s - 1) + 1)
        j = s - i
        opts = np.stack([cost[i - 1, j - 1], cost[i - 1, j] + 1.5, cost[i, j - 1] + 1.5])
        w = np.argmin(opts, axis=0)
        cost[i, j], step[i, j] = opts[w, np.arange(len(i))] + dist[i - 1, j - 1], w
    to, i, j = np.zeros(n, int), n, m
    while i > 0 and j > 0:
        to[i - 1] = j - 1
        w = step[i, j]
        i, j = i - (w != 2), j - (w != 1)
    return to, dist[np.arange(n), to]


def _seam(ea: np.ndarray, eb: np.ndarray, to: np.ndarray, gap: np.ndarray, near: int, lo: int, hi: int) -> int:
    """The best frame to change over: quiet in both versions, sounding alike, and not far from the word."""
    k = np.arange(max(0, lo), min(len(to), hi))
    if not len(k):
        return min(max(near, 0), len(to) - 1)
    smooth = np.convolve(np.pad(gap, 3, mode="edge"), np.ones(7) / 7, "valid")
    top = max(ea.max(), eb.max())
    level = np.maximum(ea[k] - top, eb[np.minimum(to[k], len(eb) - 1)] - top).clip(-45, 0)
    return int(k[np.argmin(level * 0.12 + smooth[k] + 0.03 * abs(k - near))])


def swap(old: tuple[np.ndarray, int], new: tuple[np.ndarray, int], word: tuple[float, float], first: bool, last: bool) -> tuple[np.ndarray, tuple[float, float]]:
    """Puts the new version of one spot into the old recording. Both have the same sample rate. Everything outside the returned span is untouched."""
    (x, sr), (y, _) = old, new
    x, y = _mono(x)[:, None], _mono(y)[:, None]
    f, scale = features(x, sr)
    to, gap = follow(f, features(y, sr, scale)[0])
    ea, eb, h = energy(x, sr), energy(y, sr), int(HOP * sr)
    a, b = int(word[0] / HOP), int(word[1] / HOP)
    i = 0 if first else _seam(ea, eb, to, gap, a - 4, a - 60, a - 2)
    j = len(to) - 1 if last else _seam(ea, eb, to, gap, b + 4, b + 2, b + 60)

    def fine(p: int, q: int) -> tuple[int, int]:
        """Lines the two waveforms up within 6 ms, so the changeover does not click or cancel."""
        w, r = int(0.012 * sr), int(0.006 * sr)
        ref = x[max(0, p - w):p + w, 0]
        off = min(p, w)
        c = [(float(ref[:len(s)] @ s) / (float(np.sqrt((ref[:len(s)] @ ref[:len(s)]) * (s @ s))) + 1e-9), d) for d in range(-r, r + 1, max(1, sr // 16000))
             if q + d - off >= 0 and len(s := y[q + d - off:q + d - off + len(ref), 0]) == len(ref)]
        return p, q + (max(c)[1] if c else 0)
    p1, q1 = (0, 0) if first else fine(i * h, to[i] * h)
    p2, q2 = (len(x), len(y)) if last else fine(min(j * h, len(x)), min(to[j] * h, len(y)))
    # Same loudness as the original, judged by the words both versions share.
    keep = np.r_[0:max(0, i), min(j, len(to)):len(to)]
    keep = keep[ea[keep] > ea.max() - 25] if len(keep) else keep
    gain = 10 ** (float(np.clip(np.median(ea[keep] - eb[np.minimum(to[keep], len(eb) - 1)]), -8, 8)) / 20) if len(keep) > 20 else 1.0
    mid = y[q1:max(q2, q1)] * gain
    xf = min(int(0.012 * sr), len(mid) // 2)
    ramp = np.linspace(0, 1, xf, dtype=np.float32)[:, None]
    mid = mid.copy()
    if not first and p1 + xf <= len(x):
        mid[:xf] = x[p1:p1 + xf] * (1 - ramp) + mid[:xf] * ramp
    if not last and p2 - xf >= 0:
        mid[-xf:] = mid[-xf:] * (1 - ramp) + x[p2 - xf:p2] * ramp
    return np.concatenate([x[:p1], mid, x[p2:]]).astype(np.float32), (p1 / sr, (p1 + len(mid)) / sr)
