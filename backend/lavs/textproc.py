"""Turns the user's script into exact model input: lexicon, tag handling, timed pauses, segmentation."""
from __future__ import annotations

import re
from typing import Any

PAUSE = re.compile(r"\{pause\s+(\d+(?:\.\d+)?)\s*(ms|s)\}", re.I)
PAIR_NAMES = ("whisper", "emphasis", "soft", "fast", "slow", "stress", "forceful",
              "french", "spanish", "german", "japanese", "chinese", "korean", "italian")
PAIR = re.compile(r"</?(?:" + "|".join(PAIR_NAMES) + r")>", re.I)
BRACKET = re.compile(r"\[[^\[\]\n]{1,300}\]")
SPECIAL = re.compile(r"<\|[^|<>]{1,40}\|>")
PHONEME = re.compile(r"<\|phoneme_start\|>.*?<\|phoneme_end\|>", re.S)
SPEAKER = re.compile(r"<\|speaker:(\d+)\|>")
SENTENCE_END = re.compile(r"(?<=[.!?…])[\"'”’)\]]*\s+|(?<=[。！？])")
FORBIDDEN = ("<|im_start|>", "<|im_end|>")


class TextError(ValueError):
    pass


def spoken(text: str) -> str:
    """Only the words that will be heard."""
    t = PAUSE.sub(" ", text)
    t = PHONEME.sub(" word ", t)
    t = SPECIAL.sub(" ", PAIR.sub("", BRACKET.sub(" ", t)))
    return re.sub(r"\s+", " ", t).strip()


def estimate_seconds(text: str, rate: float = 1.0) -> float:
    words = spoken(text)
    if not words:
        return 0.0
    cjk = len(re.findall(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", words))
    return round((cjk / 4.6 + (len(words) - cjk) / 14.5) / max(rate, 0.1), 1)


def text_length_for(seconds: float, language: str = "en", rate: float = 1.0) -> int:
    return round(seconds * rate * (4.6 if language in ("zh", "ja", "ko") else 14.5))


def apply_lexicon(text: str, entries: list[dict[str, Any]], engine: str, language: str) -> tuple[str, list[str]]:
    notes: list[str] = []
    for e in sorted((x for x in entries if x.get("enabled", True) and x.get("word")), key=lambda x: -len(x["word"])):
        if e.get("language") and language not in ("auto", "", e["language"]):
            continue
        value = e.get("replacement", "")
        if e.get("mode") == "phoneme":
            if engine != "drama3":
                notes.append(f"“{e['word']}”: phonemes work only with Drama 3, so this entry was skipped.")
                continue
            value = f"<|phoneme_start|>{value}<|phoneme_end|>"
        pattern = re.compile(r"(?<!\w)" + re.escape(e["word"]) + r"(?!\w)", re.I)
        # Directions in brackets are instructions, not speech, so leave them alone.
        parts = re.split(r"(\[[^\[\]\n]{1,300}\]|<\|phoneme_start\|>.*?<\|phoneme_end\|>)", text)
        hits = 0
        for i in range(0, len(parts), 2):
            parts[i], n = pattern.subn(lambda _m: value, parts[i])
            hits += n
        if hits:
            text = "".join(parts)
            notes.append(f"“{e['word']}” → “{e['replacement']}” ({hits}×)")
    return text, notes


def _balance_pairs(segments: list[str]) -> list[str]:
    """Re-open and close paired tags that a split would otherwise cut in half."""
    out, open_tags = [], []
    for seg in segments:
        body = "".join(f"<{t}>" for t in open_tags) + seg
        for m in PAIR.finditer(seg):
            tag = m.group()
            name = tag.strip("</>").lower()
            if tag.startswith("</"):
                if name in open_tags:
                    open_tags.reverse()
                    open_tags.remove(name)
                    open_tags.reverse()
            else:
                open_tags.append(name)
        out.append(body + "".join(f"</{t}>" for t in reversed(open_tags)))
    return out


def _split_long(sentence: str, limit: int) -> list[str]:
    if len(sentence) <= limit:
        return [sentence]
    out, cur = [], ""
    for tok in re.findall(r"\[[^\[\]\n]{1,300}\]\s*|<\|phoneme_start\|>.*?<\|phoneme_end\|>\s*|\S+\s*", sentence, re.S):
        while len(tok) > limit and not tok.startswith(("[", "<")):  # scripts written without spaces
            if cur:
                out.append(cur)
                cur = ""
            cut = max((tok.rfind(c, 0, limit) for c in "，、,;；"), default=-1) + 1 or limit
            out.append(tok[:cut])
            tok = tok[cut:]
        if cur and len(cur) + len(tok) > limit:
            out.append(cur)
            cur = ""
        cur += tok
    return [*out, cur] if cur.strip() else out


def segment(text: str, limit: int) -> list[dict[str, Any]]:
    """Split into chunks no longer than `limit`, preferring paragraph then sentence ends. Timed pauses force a split."""
    out: list[dict[str, Any]] = []
    pos, pieces = 0, []
    for m in PAUSE.finditer(text):
        ms = float(m.group(1)) * (1000 if m.group(2).lower() == "s" else 1)
        pieces.append((text[pos:m.start()], min(ms, 60000)))
        pos = m.end()
    pieces.append((text[pos:], 0.0))
    for body, pause in pieces:
        chunks: list[str] = []
        for para in re.split(r"\n\s*\n", body):
            cur = ""
            for sentence in (s for s in SENTENCE_END.split(para) if s and s.strip()):
                for part in _split_long(sentence.strip(), limit):
                    if cur and len(cur) + len(part) + 1 > limit:
                        chunks.append(cur)
                        cur = ""
                    cur = f"{cur} {part}".strip()
            if cur:
                chunks.append(cur)
        merged: list[str] = []
        for c in chunks:  # a chunk with tags but no words belongs to its neighbour
            if merged and not spoken(merged[-1]):
                merged[-1] = f"{merged[-1]} {c}"
            else:
                merged.append(c)
        if len(merged) > 1 and not spoken(merged[-1]):
            tail = merged.pop()
            merged[-1] += " " + tail
        for c in _balance_pairs(merged):
            out.append({"text": c.strip(), "pause_after": 0.0})
        if pause:
            if out:
                out[-1]["pause_after"] += pause
            else:
                out.append({"text": "", "pause_after": pause})
    return [s for s in out if s["text"] or s["pause_after"]]


def build(text: str, *, engine: str, language: str = "auto", lexicon: list[dict[str, Any]] | None = None,
          limit: int = 300, raw: bool = False) -> dict[str, Any]:
    """Return the exact per-segment model input plus a plain account of what was changed."""
    if not spoken(text) and not (raw and text.strip()):
        raise TextError("There are no words to speak yet.")
    for f in FORBIDDEN:
        if f in text:
            raise TextError(f"The script contains the reserved control token {f}.")
    for m in SPEAKER.finditer(text):
        if int(m.group(1)) > 15:
            raise TextError("Drama 3 supports speaker numbers 0 to 15.")
    out, changes = apply_lexicon(text, lexicon or [], engine, language)
    removed: list[str] = []
    warnings: list[str] = []
    if engine != "drama3" and not raw:
        for rx in (PHONEME, SPECIAL, BRACKET, PAIR):
            removed += rx.findall(out)
            out = rx.sub("" if rx is PAIR else " ", out)
        out = re.sub(r"[ \t]{2,}", " ", out)
        out = re.sub(r" +([,.!?…;:])", r"\1", out)
    if engine == "drama3":
        opened = [m.group().strip("</>").lower() for m in PAIR.finditer(out) if not m.group().startswith("</")]
        closed = [m.group().strip("</>").lower() for m in PAIR.finditer(out) if m.group().startswith("</")]
        for name in sorted(set(opened) | set(closed)):
            if opened.count(name) != closed.count(name):
                warnings.append(f"<{name}> is not opened and closed the same number of times.")
        if out.count("[") != out.count("]"):
            warnings.append("A square bracket is missing its partner.")
    if removed:
        warnings.append("This model has no tag support, so tags were left out of its input.")
    segments = segment(out, limit)
    if not any(spoken(s["text"]) or raw for s in segments):
        raise TextError("There are no words to speak yet.")
    return {"segments": segments, "removed": removed, "changes": changes, "warnings": warnings,
            "characters": len(spoken(text)), "words": len(spoken(text).split()), "seconds": estimate_seconds(text)}
