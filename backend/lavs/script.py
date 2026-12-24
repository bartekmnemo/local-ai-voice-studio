"""Reads a script from pasted text, Word, Excel, CSV or subtitles and splits it into lines with a character, a direction, an ID and a time."""
from __future__ import annotations

import csv
import io
import re
import zipfile
from collections import Counter
from typing import Any
from xml.etree import ElementTree

from .textproc import spoken

MAX_LINES = 5000
MAX_XML = 200_000_000  # an office file is a zip, so its unpacked size is checked before reading
ROLES = ("who", "text", "key", "note", "secs", "start", "end")
TIMES = ("secs", "start", "end")
LONGEST = 3600  # seconds, for one line
# Column titles seen in dubbing sheets, in English and Polish. The first match wins.
TITLES = {
    "who": ("character", "speaker", "actor", "role", "name", "voice", "postać", "postac", "bohater", "rola", "mówi", "mowi", "głos", "glos", "aktor", "imię", "imie", "kto"),
    "text": ("text", "line", "dialogue", "dialog", "english", "en", "source", "subtitle", "tekst", "kwestia", "treść", "tresc", "polski", "polish", "pl", "angielski", "translation", "tłumaczenie"),
    "key": ("id", "key", "file", "filename", "file name", "line id", "string id", "audio", "wav", "klucz", "identyfikator", "plik", "nazwa pliku", "numer", "nr", "no", "#"),
    "note": ("direction", "emotion", "mood", "note", "notes", "context", "comment", "acting", "emocja", "emocje", "nastrój", "nastroj", "uwagi", "kontekst", "komentarz", "wskazówki", "didaskalia"),
    "secs": ("duration", "length", "dur", "len", "seconds", "sec", "secs", "target duration", "max duration", "max length", "długość", "dlugosc", "czas trwania", "sekundy", "sek", "maks czas", "maks długość"),
    "start": ("start", "begin", "in", "tc in", "tcin", "time in", "start time", "timecode in", "in time", "początek", "poczatek", "wejście", "wejscie", "od", "czas od", "time", "timecode", "tc", "czas"),
    "end": ("end", "stop", "out", "tc out", "tcout", "time out", "end time", "timecode out", "out time", "koniec", "wyjście", "wyjscie", "do", "czas do"),
}
CLOCK = re.compile(r"(?:(\d{1,2}):)?(\d{1,3}):(\d{1,2})(?:[.,](\d{1,6}))?")
FRAMES = re.compile(r"(\d{1,2}):(\d{1,2}):(\d{1,2})[:;](\d{1,2})")
PLAIN = re.compile(r"(\d+(?:[.,]\d+)?)\s*(ms|s|sec|sek|seconds?)?\.?", re.I)
CUES = re.compile(r"^\s*((?:\d{1,2}:)?\d{1,2}:\d{2}[.,]\d{1,3})\s*-->\s*((?:\d{1,2}:)?\d{1,2}:\d{2}[.,]\d{1,3})")
NAME = re.compile(r"^\s*(?:[-–—•*]\s+)?([^:\[\]{}<>\t]{1,60}?)\s*(?:\(([^()]{1,120})\)|\[([^\[\]]{1,120})\])?\s*:(?:\s+(.*)|\s*)$")
SCENE = re.compile(r"^\s*(?:#{1,6}\s+(?P<a>.+)|(?P<b>(?:INT|EXT|INT\./EXT|WN|PL)\.\s.+|(?:SCENE|SCENA|ACT|AKT|CHAPTER|ROZDZIAŁ|QUEST|MISSION|MISJA)\s+[\w.\-: ]{1,80}))\s*$", re.I)
CUE = re.compile(r"^\s*([^\W\d_][^:.!?…\[\]{}<>\t]{0,40}?)\s*(?:\(([^()]{1,60})\))?\s*$")
OPENING = re.compile(r"^\s*\(([^()]{1,120})\)\s*(.*)$", re.S)
CONTINUED = re.compile(r"^(?:cont(?:inued|'d|’d|d)?\.?|cd\.?|c\.d\.|v\.?\s?o\.?|o\.?\s?s\.?|o\.?\s?c\.?)$", re.I)


class ScriptError(ValueError):
    pass


# ---- times ----
def seconds(value: str, unit: str = "", fps: float = 25) -> float | None:
    """Reads 2.4, 2,4 s, 2400 ms, 01:02.5, 00:01:02,500 or 00:01:02:12, where the last number counts frames."""
    v = value.strip()
    if m := FRAMES.fullmatch(v):
        return round(int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3]) + int(m[4]) / fps, 3)
    if m := CLOCK.fullmatch(v):
        return round(int(m[1] or 0) * 3600 + int(m[2]) * 60 + int(m[3]) + float(f"0.{m[4] or 0}"), 3)
    if m := PLAIN.fullmatch(v):
        n = float(m[1].replace(",", "."))
        return round(n / 1000 if (m[2] or unit).lower() == "ms" else n, 3)
    return None


def _length(start: float | None, end: float | None, secs: float | None) -> float | None:
    if secs is None and start is not None and end is not None:
        secs = round(end - start, 3)
    return secs if secs is not None and 0 < secs <= LONGEST else None


# ---- files ----
def _xml(z: zipfile.ZipFile, name: str) -> ElementTree.Element:
    if z.getinfo(name).file_size > MAX_XML:
        raise ScriptError("This file is too large to read.")
    data = z.read(name)
    if b"<!DOCTYPE" in data[:2000] or b"<!ENTITY" in data[:2000]:
        raise ScriptError("This file could not be read. Save it again in Word or Excel, or as CSV.")
    return ElementTree.fromstring(data)


def _tag(e: ElementTree.Element) -> str:
    return e.tag.rsplit("}", 1)[-1]


def _kids(e: ElementTree.Element, name: str) -> list[ElementTree.Element]:
    return [x for x in e if _tag(x) == name]


def _docx(raw: bytes) -> tuple[str, list[list[str]]]:
    """The text of a Word file, and the rows of its largest table."""
    def text(p: ElementTree.Element) -> str:
        return "".join({"t": x.text or "", "tab": "\t", "br": "\n", "cr": "\n"}.get(_tag(x), "") for x in p.iter())
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        body = next(x for x in _xml(z, "word/document.xml") if _tag(x) == "body")
    tables = [[[" ".join(text(p) for p in c.iter() if _tag(p) == "p").strip() for c in _kids(r, "tc")] for r in _kids(t, "tr")] for t in _kids(body, "tbl")]
    # Word shows space between paragraphs without empty lines, so nothing is guessed from it here.
    return "\n".join(text(p) for p in _kids(body, "p")), max(tables, key=len, default=[])


def _xlsx(raw: bytes) -> dict[str, list[list[str]]]:
    """Every sheet of an Excel file as rows of text."""
    out: dict[str, list[list[str]]] = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        names = set(z.namelist())
        shared = ["".join(t.text or "" for t in si.iter() if _tag(t) == "t" ) for si in _xml(z, "xl/sharedStrings.xml")] if "xl/sharedStrings.xml" in names else []
        clock = _clocks(_xml(z, "xl/styles.xml")) if "xl/styles.xml" in names else set()
        links = {r.get("Id"): r.get("Target", "") for r in _xml(z, "xl/_rels/workbook.xml.rels")}
        for s in (x for g in _xml(z, "xl/workbook.xml") if _tag(g) == "sheets" for x in g):
            target = links.get(next((v for k, v in s.attrib.items() if k.endswith("}id")), None), "")
            path = target.lstrip("/") if target.startswith("/") else "xl/" + target
            if path not in names or s.get("state") in ("hidden", "veryHidden"):
                continue
            rows: list[list[str]] = []
            for r in (r for d in _xml(z, path) if _tag(d) == "sheetData" for r in d):
                cells: list[str] = []
                for c in r:
                    col = 0
                    for ch in re.match(r"[A-Z]*", c.get("r", ""))[0]:  # type: ignore[index]
                        col = col * 26 + ord(ch) - 64
                    col = col - 1 if col else len(cells)
                    if col > 200:
                        break
                    v = next((x.text or "" for x in c if _tag(x) == "v"), "")
                    if c.get("t") == "s":
                        v = shared[int(v)] if v.isdigit() and int(v) < len(shared) else ""
                    elif c.get("t") == "inlineStr":
                        v = "".join(t.text or "" for t in c.iter() if _tag(t) == "t")
                    elif c.get("s") in clock and re.fullmatch(r"\d+(\.\d+)?(E-?\d+)?", v, re.I):  # Excel keeps a time as a part of a day
                        ms = round(float(v) % 1 * 86_400_000)
                        v = f"{ms // 3_600_000}:{ms // 60_000 % 60:02d}:{ms // 1000 % 60:02d}.{ms % 1000:03d}"
                    elif re.fullmatch(r"-?\d+\.0+", v):
                        v = v.split(".")[0]
                    cells += [""] * (col - len(cells)) + [v.strip()]
                if any(cells):
                    rows.append(cells)
            if rows:
                out[s.get("name") or f"{len(out) + 1}"] = rows
    return out


def _clocks(styles: ElementTree.Element) -> set[str]:
    """The cell styles that show a number as a time."""
    own = {f.get("numFmtId"): re.sub(r'"[^"]*"|\\.', "", f.get("formatCode") or "").lower() for g in _kids(styles, "numFmts") for f in g}
    known = {str(i) for i in (*range(18, 22), 45, 46, 47)}
    return {str(i) for g in _kids(styles, "cellXfs") for i, x in enumerate(g)
            if (n := x.get("numFmtId")) in known or (n in own and "s" in own[n] and re.search(r"[hm]", own[n]) and "d" not in own[n].replace("[red]", "") and "y" not in own[n])}


def decode(raw: bytes) -> str:
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", "replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1250", "replace")


# ---- tables ----
def _unit(title: str) -> str:
    return "ms" if re.search(r"(?:^|[\s(\[_])ms(?:$|[\s)\]_])|millisec|milisek", title.lower()) else ""


def _role(title: str) -> str | None:
    title = re.sub(r"[(\[][^()\[\]]*[)\]]|(?<=[\s_])(?:ms|s|sec|sek)\.?\s*$", " ", title.lower())  # “Duration (ms)”
    t = re.sub(r"[\s_\-./]+", " ", title.strip().lower()).strip()
    return next((r for r in ROLES if t in TITLES[r]), None)


def _columns(rows: list[list[str]]) -> tuple[list[str], dict[str, int | None], list[list[str]]]:
    """Column titles, the likely meaning of each column, and the rows below the title row."""
    width = max(map(len, rows))
    rows = [r + [""] * (width - len(r)) for r in rows]
    use: dict[str, int | None] = dict.fromkeys(ROLES)
    for at, row in enumerate(rows[:8]):
        found = [_role(c) for c in row]
        if "text" in found or len({f for f in found if f}) > 1:
            for r in ROLES:
                use[r] = next((i for i, f in enumerate(found) if f == r), None)
            titles, body = [c or f"{i + 1}" for i, c in enumerate(row)], rows[at + 1:]
            break
    else:
        titles, body = [f"{i + 1}" for i in range(width)], rows
    if use["text"] is None:  # the longest column that nothing else claims
        taken = {v for v in use.values() if v is not None}
        use["text"] = max((i for i in range(width) if i not in taken), key=lambda i: sum(len(r[i]) for r in body), default=0)
    if use["who"] is None and titles == [f"{i + 1}" for i in range(width)]:
        best = None
        for i in range(width):
            v = [r[i] for r in body if r[i]]
            if i == use["text"] or len(v) < max(1, len(body) / 3) or max(map(len, v)) > 60 or all(re.fullmatch(r"[\d\W]+", x) for x in v):
                continue
            share = len(set(v)) / len(v)
            if best is None or share < best[0]:
                best = (share, i)
        use["who"] = best[1] if best else None
        rest = [i for i in range(width) if i not in (use["who"], use["text"]) and len(vals := [r[i] for r in body if r[i]]) == len(body) and len(set(vals)) == len(vals)]
        use["key"] = rest[0] if rest else None
    return titles, use, body


def _table(rows: list[list[str]], choice: dict[str, Any] | None, fps: float = 25) -> dict[str, Any]:
    titles, use, body = _columns(rows)
    for r in ROLES:
        if choice and r in choice:
            v = choice[r]
            use[r] = int(v) if isinstance(v, int) and 0 <= v < len(titles) else None
    unit = {r: _unit(titles[use[r]]) for r in TIMES if use[r] is not None}  # type: ignore[index]
    if use["start"] is not None and use["end"] is None and use["secs"] is None and not (choice and "start" in choice):
        # A single time column holds start times only if they keep growing.
        v = [t for r in body if (t := seconds(r[use["start"]], unit["start"], fps)) is not None]
        if any(a > b for a, b in zip(v, v[1:])):
            use["secs"], use["start"], unit["secs"] = use["start"], None, unit["start"]
    out, timed = [], any(use[r] is not None for r in TIMES)
    cell = lambda r, role: r[use[role]].strip() if use[role] is not None else ""  # noqa: E731
    for r in body:
        text = cell(r, "text")
        if text:
            x = _line(cell(r, "who"), text, cell(r, "note"), cell(r, "key"))
            if timed:
                a, b, n = (seconds(cell(r, k), unit.get(k, ""), fps) for k in ("start", "end", "secs"))
                x |= {"start": a, "secs": _length(a, b, n)}
            out.append(x)
    frames = any(FRAMES.fullmatch(cell(r, k)) for r in body for k in TIMES)
    return {"lines": out, "columns": titles, "use": use, "sample": body[:3], "frames": frames}


# ---- plain text ----
def _line(who: str, text: str, note: str = "", key: str = "", scene: str = "") -> dict[str, Any]:
    """A direction before the words, such as (whispering), becomes a tag that Drama 3 understands."""
    text = re.sub(r"[ \t]*\n[ \t]*", " ", text).strip()
    notes = [note.strip().strip("()[]").strip()] if note.strip() else []
    while (m := OPENING.match(text)) and m[2].strip():
        notes.append(m[1].strip())
        text = m[2].strip()
    notes = [n for n in notes if n and not CONTINUED.match(n)]
    lead = " ".join(f"[{re.sub(r'[\[\]]', '', n)[:300]}]" for n in notes)
    return {"who": re.sub(r"\s+", " ", who).strip()[:60], "text": f"{lead} {text}".strip(), "key": key[:120], "scene": scene}


def _named(rows: list[str]) -> dict[int, re.Match[str]]:
    """Rows such as “ANNA: Hello”. A long phrase before a colon counts only if it comes back or is written like a name."""
    hits = {i: m for i, r in enumerate(rows) if not SCENE.match(r) and (m := NAME.match(r)) and re.search(r"[^\W\d_]", m[1])}
    seen = Counter(m[1].lower() for m in hits.values())

    def good(m: re.Match[str]) -> bool:
        words = m[1].split()
        return seen[m[1].lower()] > 1 or (len(words) <= 3 and m[1][0].isupper()) or (len(words) <= 6 and all(w[0].isupper() or not w[0].isalpha() for w in words))
    return {i: m for i, m in hits.items() if good(m)}


def _screenplay(rows: list[str], dense: bool) -> dict[int, re.Match[str]]:
    """Rows with a name in capitals, followed by the words below it."""
    out = {}
    for i, r in enumerate(rows[:-1]):
        if (m := CUE.match(r)) and m[1].upper() == m[1] and len(m[1]) > 1 and len(m[1].split()) <= 4 and rows[i + 1].strip() and (dense or i == 0 or not rows[i - 1].strip()) and not SCENE.match(r):
            out[i] = m
    return out


def _text(raw: str) -> list[dict[str, str]]:
    rows = raw.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ").split("\n")
    named, cues, out, scene, i = _named(rows), {}, [], "", 0
    dense = all(r.strip() for r in rows[:-1])  # Word paragraphs have no empty rows between them
    if len(named) < 2:
        cues = _screenplay(rows, dense)
    while i < len(rows):
        r = rows[i].strip()
        i += 1
        if not r:
            continue
        if m := SCENE.match(r):
            scene = (m["a"] or m["b"]).strip()[:120]
            continue
        if (m := named.get(i - 1)) is not None:
            who, note, words = m[1], m[2] or m[3] or "", [m[4] or ""]
            # The name may stand alone, and a sentence may go on in the next row.
            while i < len(rows) and rows[i].strip() and i not in named and not SCENE.match(rows[i]) and (not words[-1].strip() or not re.search(r"[.!?…\"”'’)\]*]\s*$", words[-1])):
                words.append(rows[i])
                i += 1
            if " ".join(words).strip():
                out.append(_line(who, " ".join(words), note, scene=scene))
        elif (m := cues.get(i - 1)) is not None:
            words, note = [], m[2] or ""
            while i < len(rows) and rows[i].strip():
                words.append(rows[i].strip())
                i += 1
                if dense and not re.fullmatch(r"\(.*\)", words[-1]):
                    break
            out.append(_line(m[1], " ".join(words), note, scene=scene))
        else:
            out.append(_line("", r, scene=scene))
    return out


def _subtitles(raw: str) -> list[dict[str, Any]]:
    """Cues of an SRT or VTT file. A sentence that runs over several cues becomes one line."""
    out: list[dict[str, Any]] = []
    rows, i = raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"), 0
    while i < len(rows):
        m = CUES.match(rows[i])
        i += 1
        if not m:
            continue
        a, b, body = seconds(m[1]) or 0.0, seconds(m[2]) or 0.0, []
        while i < len(rows) and rows[i].strip() and not CUES.match(rows[i]):
            body.append(rows[i])
            i += 1
        if i < len(rows) and CUES.match(rows[i]) and body and body[-1].strip().isdigit():
            body.pop()  # the number of the next cue, when no empty row stands before it
        voice = next((v for r in body if (v := re.search(r"<v(?:\.[^ >]*)?\s+([^>]+)>", r))), None)
        body = [t for r in body if (t := re.sub(r"<[^>]*>|\{\\[^}]*\}|[♪♫]", "", r).strip())]
        said: list[tuple[str, str, str]] = []
        for r in body:
            if n := NAME.match(r):
                n = n if re.search(r"[^\W\d_]", n[1]) and len(n[1].split()) <= 4 and n[1][0].isupper() else None
            if n:
                said.append((n[1], n[2] or n[3] or "", n[4] or ""))
            elif re.match(r"[-–—]\s*\S", r) and sum(bool(re.match(r"[-–—]\s*\S", x)) for x in body) > 1:
                said.append(("", "", re.sub(r"^[-–—]\s*", "", r)))
            elif said:
                said[-1] = (*said[-1][:2], f"{said[-1][2]} {r}".strip())
            else:
                said.append((voice[1].strip() if voice else "", "", r))
        said = [x for x in said if x[2].strip()]
        chars, at = sum(len(x[2]) for x in said), a
        for who, note, text in said:  # two people in one cue share its time
            span = (b - a) * len(text) / chars
            last = out[-1] if out else None
            if last and len(said) == 1 and not note and (not who or who == last["who"]) and a - last["end"] < .5 and b - last["start"] < 15 and not re.search(r"[.!?…:;\"”'’)\]*]\s*$", last["text"]):
                last |= {"text": f"{last['text']} {text}", "end": b}
            else:
                out.append({**_line(who, text, note), "start": round(at, 3), "end": at + span})
            at += span
    for x in out:
        x["secs"] = _length(x["start"], x.pop("end"), None)
    return out


def parse(raw: bytes, name: str, columns: dict[str, Any] | None = None, sheet: str = "", fps: float = 25) -> dict[str, Any]:
    """Splits a script into lines. `columns`, `sheet` and `fps` are the user's corrections for a table."""
    ext = name.lower().rsplit(".", 1)[-1] if "." in name else "txt"
    sheets: list[str] = []
    result: dict[str, Any] = {}
    try:
        if ext == "xlsx":
            book = _xlsx(raw)
            sheets = list(book)
            if book:
                sheet = sheet if sheet in book else sheets[0]
                result = _table(book[sheet], columns, fps)
        elif ext == "docx":
            text, rows = _docx(raw)
            lines = _text(text)
            result = _table(rows, columns, fps) if sum(len(r) for r in rows) > 3 and len(rows) >= len(lines) else {"lines": lines}
        elif ext in ("srt", "vtt") or (ext in ("txt", "") and any(CUES.match(r) for r in decode(raw).splitlines()[:40])):
            result = {"lines": _subtitles(decode(raw))}
        elif ext in ("csv", "tsv", "txt", "md", ""):
            text = decode(raw)
            full = [r for r in text.splitlines() if r.strip()]
            tabbed = sum("\t" in r.strip() for r in full)
            if ext in ("csv", "tsv") or (full and tabbed > len(full) * .8):  # cells copied from Excel arrive with tabs
                if ext == "csv":
                    head = text[:4000]
                    delimiter = max(",;\t|", key=lambda d: min((n for n in (x.count(d) for x in head.splitlines()[:5] if x.strip())), default=0))
                else:
                    delimiter = "\t"
                rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text), delimiter=delimiter) if any(c.strip() for c in r)]
                result = _table(rows, columns, fps) if rows else {}
            else:
                result = {"lines": _text(text)}
        else:
            raise ScriptError("Use a text, Word (DOCX), Excel (XLSX), CSV or subtitle (SRT, VTT) file.")
    except (zipfile.BadZipFile, ElementTree.ParseError, KeyError, StopIteration, csv.Error) as e:
        raise ScriptError("This file could not be read. Save it again in Word or Excel, or as CSV.") from e
    lines = [x for x in result.get("lines", []) if spoken(x["text"])]
    if not lines and "columns" not in result:
        raise ScriptError("No lines were found in this script.")
    if len(lines) > MAX_LINES:
        raise ScriptError(f"This script has more than {MAX_LINES} lines. Split it into smaller files.")
    return {"columns": None, "use": None, "sample": [], "frames": False, **result, "lines": lines, "sheets": sheets, "sheet": sheet if sheets else ""}
