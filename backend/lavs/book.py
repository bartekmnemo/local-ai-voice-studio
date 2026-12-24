"""Reads a book from EPUB, Word or plain text and splits it into chapters and passages. One passage is one recording."""
from __future__ import annotations

import base64
import io
import os
import posixpath
import re
import shutil
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote
from xml.etree import ElementTree

import numpy as np

from . import audio
from .core import new_id
from .script import MAX_XML, ScriptError, _kids, _tag, decode
from .textproc import spoken

JOIN, LONG = 400, 800  # short paragraphs are joined up to the first, long ones are split above the second
MAX_PASSAGES = 20000
NUMBER = (r"(?:\d{1,3}|[ivxlc]{1,8}|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|(?:thir|four|fif|six|seven|eigh|nine)teen|twenty(?:[- ]\w+)?|thirty(?:[- ]\w+)?|"
          r"first|second|third|fourth|fifth|last|pierwsz[ya]|drug[ia]|trzeci[a]?|czwart[ya]|piąt[ya]|szóst[ya]|siódm[ya]|ósm[ya]|dziewiąt[ya]|dziesiąt[ya]|\w+nast[ya]|dwudziest[ya](?: \w+)?|trzydziest[ya](?: \w+)?|ostatni[a]?|"
          r"jeden|dwa|trzy|cztery|pięć|sześć|siedem|osiem|dziewięć|dziesięć)")
PART = re.compile(rf"^(?:part|book|volume|część|księga|tom)\s+{NUMBER}\b", re.I)
HEAD = re.compile(rf"^(?:(?:chapter|rozdział|part|book|volume|część|księga|tom|act|akt)\s+{NUMBER}(?:\s*[.:–—-]\s*\S.{{0,90}}|\s+\S.{{0,60}}|[.:]?)|"
                  r"(?:prolog|prologue|epilog|epilogue|introduction|preface|foreword|afterword|interlude|wstęp|wprowadzenie|przedmowa|posłowie|zakończenie|interludium)[.:]?)$", re.I)
LONE = re.compile(r"^(?:\d{1,3}|[IVXLC]{1,8})\.?$")
BREAK = re.compile(r"^(?:[*•·~#⁂◆◇❖✦_=–—-]\s*){1,9}$")
# Pages that nobody wants to hear. They are kept, but left out until the user ticks them.
ASIDE = re.compile(r"^(?:cover|title ?page|half ?title|copyright(?: page| notice)?|imprint|colophon|(?:table of )?contents|toc|index|bibliography|notes|endnotes|footnotes|also by.*|(?:other )?books by.*|about the (?:author|publisher).*|newsletter|advert\w*|"
                   r"acknowledge?ments|dedication|okładka|strona (?:tytułowa|redakcyjna)|karta tytułowa|spis (?:treści|rzeczy)|prawa autorskie|stopka(?: redakcyjna)?|indeks|przypisy|bibliografia|o autor(?:ze|ce)|podziękowania|dedykacja|inne książki.*|reklama)[.:]?$", re.I)
ASIDE_TYPE = {"cover", "toc", "copyright-page", "titlepage", "halftitlepage", "index", "bibliography", "footnotes", "endnotes", "rearnotes", "landmarks", "colophon", "imprint", "other-credits", "loi", "lot"}
BLOCKS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "ul", "ol", "blockquote", "section", "article", "td", "th", "tr", "table", "dt", "dd", "dl", "pre", "figure", "figcaption", "header", "footer", "aside", "body", "main", "center", "hr"}
VOID = {"br", "hr", "img", "meta", "link", "input", "col", "wbr", "area", "base", "source"}


def _norm(t: str) -> str:
    return re.sub(r"[\W_]+", " ", t).strip().casefold()


def _tidy(t: str) -> str:
    t = re.sub(r"[\u00ad\u200b-\u200d\u2060\ufeff]", "", t).replace("\u00a0", " ")
    t = re.sub(r"\[\s*\d{1,4}\s*\]", "", t)  # footnote numbers
    # Square and angle brackets are directions for the voice, which a book does not have.
    return re.sub(r"\s+", " ", t.replace("[", "(").replace("]", ")").replace("<", " ").replace(">", " ").replace("{", "(").replace("}", ")")).strip()


# ---- pages of an EPUB ----
class _Page(HTMLParser):
    """The paragraphs of one page: (heading level or 0, text). Marks where every link target is."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.blocks: list[tuple[int, str]] = []
        self.ids: dict[str, int] = {}
        self.kinds: set[str] = set()
        self.buf: list[str] = []
        self.level = 0
        self.skip: list[str] = []  # open tags of a part that is not read out

    def flush(self) -> None:
        text = _tidy("".join(self.buf))
        self.buf = []
        if text:
            self.blocks.append((self.level, text))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        kind = set(a.get("epub:type", "").split()) | {a.get("role", "").removeprefix("doc-")}
        if self.skip:
            if tag not in VOID:
                self.skip.append(tag)
            return
        if tag in BLOCKS:
            self.flush()
        for key in ("id", "name"):
            if a.get(key):
                self.ids.setdefault(a[key], len(self.blocks))
        if tag in ("body", "section") and not self.blocks:
            self.kinds |= kind
        note = tag == "a" and ("noteref" in kind or re.search(r"noteref|footnote", a.get("class", ""), re.I))
        if tag in ("script", "style", "head", "svg", "math", "rt", "rp", "sup", "nav", "audio", "video", "object") or note or (tag in ("aside", "section", "div") and kind & {"footnote", "endnote", "rearnote", "pagebreak"}):
            self.skip.append(tag)
        elif tag == "br":
            self.buf.append(" ")
        elif tag == "hr":
            self.blocks.append((0, "***"))
        elif re.fullmatch(r"h[1-6]", tag):
            self.level = int(tag[1])

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if self.skip:
            if tag in self.skip:  # also closes tags that the page forgot to close
                while self.skip and self.skip.pop() != tag:
                    pass
            return
        if tag in BLOCKS:
            self.flush()
        if re.fullmatch(r"h[1-6]", tag):
            self.level = 0

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.buf.append(data)


class _Links(HTMLParser):
    """The table of contents of an EPUB 3 book: (depth, label, target)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[tuple[int, str, str]] = []
        self.inside, self.depth, self.href, self.label = False, 0, "", []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        if tag == "nav":
            self.inside = "toc" in a.get("epub:type", "").split() or a.get("role") == "doc-toc"
        elif tag == "ol":
            self.depth += 1
        elif tag == "a" and self.inside:
            self.href, self.label = a.get("href", ""), []

    def handle_endtag(self, tag: str) -> None:
        if tag == "nav":
            self.inside = False
        elif tag == "ol":
            self.depth -= 1
        elif tag == "a" and self.inside and self.href:
            self.out.append((self.depth, _tidy("".join(self.label)), self.href))
            self.href = ""

    def handle_data(self, data: str) -> None:
        if self.href:
            self.label.append(data)


def _read(z: zipfile.ZipFile, path: str) -> bytes:
    if z.getinfo(path).file_size > MAX_XML:
        raise ScriptError("This file is too large to read.")
    return z.read(path)


def _xml(z: zipfile.ZipFile, path: str) -> ElementTree.Element:
    data = _read(z, path)
    if b"<!ENTITY" in data[:4000]:  # books may name a document type, but have no reason to define their own entities
        raise ScriptError("This book could not be read. Save it again as EPUB, Word (DOCX) or text.")
    return ElementTree.fromstring(data)


def _html(raw: bytes) -> str:
    m = re.search(rb"""(?:encoding|charset)=["']?([\w-]+)""", raw[:600])
    try:
        return raw.decode(m[1].decode() if m else "utf-8-sig").lstrip("\ufeff")
    except (LookupError, UnicodeDecodeError):
        return decode(raw)


def _epub(z: zipfile.ZipFile) -> dict[str, Any]:
    names = set(z.namelist())
    if "META-INF/encryption.xml" in names:
        locked = [r.get("URI", "") for r in _xml(z, "META-INF/encryption.xml").iter() if _tag(r) == "CipherReference"]
        if any(re.search(r"\.x?html?$", u, re.I) for u in locked):
            raise ScriptError("This book is protected against copying (DRM), so it cannot be read.")
    opf = next(x.get("full-path", "") for x in _xml(z, "META-INF/container.xml").iter() if _tag(x) == "rootfile")
    base, root = posixpath.dirname(opf), _xml(z, opf)
    where = lambda href, frm=base: posixpath.normpath(posixpath.join(frm, unquote(href)))  # noqa: E731
    meta = {k: next((_tidy(x.text or "") for x in root.iter() if _tag(x) == k and (x.text or "").strip()), "") for k in ("title", "creator", "language")}
    items = {x.get("id"): (where(x.get("href", "")), x.get("media-type", ""), (x.get("properties") or "").split()) for x in root.iter() if _tag(x) == "item"}
    spine = next(x for x in root.iter() if _tag(x) == "spine")
    nav = next((p for p, _, props in items.values() if "nav" in props), "")
    toc: list[tuple[int, str, str]] = []
    if nav in names:
        links = _Links()
        links.feed(_html(_read(z, nav)))
        toc = [(d, t, where(h, posixpath.dirname(nav)) if not h.startswith("#") else nav + h) for d, t, h in links.out]
    if not toc:
        ncx = items.get(spine.get("toc"), ("",))[0] or next((p for p, kind, _ in items.values() if "ncx" in kind), "")
        if ncx in names:
            def walk(x: ElementTree.Element, depth: int) -> None:
                for p in _kids(x, "navPoint"):
                    label = next((_tidy("".join(t.text or "" for t in n.iter() if _tag(t) == "text")) for n in _kids(p, "navLabel")), "")
                    toc.extend((depth, label, where(c.get("src", ""), posixpath.dirname(ncx))) for c in _kids(p, "content"))
                    walk(p, depth + 1)
            for m in (x for x in _xml(z, ncx).iter() if _tag(x) == "navMap"):
                walk(m, 1)
    blocks: list[tuple[int, str]] = []
    first: dict[str, int] = {}
    marks: dict[str, int] = {}
    aside: dict[int, bool] = {}
    for ref in _kids(spine, "itemref"):
        path = items.get(ref.get("idref"), ("",))[0]
        if path not in names or path == nav or path in first:
            continue
        page = _Page()
        page.feed(_html(_read(z, path)))
        page.close()
        page.flush()
        first[path] = len(blocks)
        marks.update({f"{path}#{k}": len(blocks) + i for k, i in page.ids.items()})
        aside[len(blocks)] = bool(page.kinds & ASIDE_TYPE)
        blocks += page.blocks
    starts: dict[int, str] = {}
    for depth, label, target in toc:
        at = marks.get(target, first.get(target.split("#")[0]))
        if depth <= 2 and at is not None and at < len(blocks):
            starts.setdefault(at, label)
    if len(starts) < 2:
        starts = _by_heading(blocks) or {i: "" for i in first.values() if i < len(blocks)}
    # Pages in front of the book and special pages stand alone, even if the table of contents leaves them out.
    for i, special in aside.items():
        if special and i < len(blocks):
            starts.setdefault(i, "")
    mark = next((x.get("content") for x in root.iter() if _tag(x) == "meta" and x.get("name") == "cover"), None)
    art = next((p for p, kind, props in items.values() if "cover-image" in props), "") or items.get(mark, ("",))[0]
    cover = base64.b64encode(z.read(art)).decode() if art in names and re.search(r"\.(jpe?g|png)$", art, re.I) and z.getinfo(art).file_size < 15_000_000 else None
    return {"cover": cover, "language": meta["language"], "title": meta["title"], "author": meta["creator"], "chapters": _cut(blocks, starts, {i for i, s in aside.items() if s})}


# ---- Word and text ----
def _word(z: zipfile.ZipFile) -> dict[str, Any]:
    levels: dict[str, int] = {}
    if "word/styles.xml" in z.namelist():
        for s in _xml(z, "word/styles.xml"):
            name = next((v for x in _kids(s, "name") for k, v in x.attrib.items() if k.endswith("}val")), "").lower()
            if m := re.fullmatch(r"(?:heading|nagłówek) ([1-6])", name):
                levels[next((v for k, v in s.attrib.items() if k.endswith("}styleId")), "")] = int(m[1])
    val = lambda x: next((v for k, v in x.attrib.items() if k.endswith("}val")), "")  # noqa: E731
    blocks, title = [], ""
    for p in _kids(next(x for x in _xml(z, "word/document.xml") if _tag(x) == "body"), "p"):
        text = _tidy("".join({"t": x.text or "", "tab": " ", "br": " ", "cr": " "}.get(_tag(x), "") for x in p.iter()))
        if not text:
            continue
        look = [x for q in _kids(p, "pPr") for x in q]
        style = next((val(x) for x in look if _tag(x) == "pStyle"), "")
        level = levels.get(style) or next((int(val(x)) + 1 for x in look if _tag(x) == "outlineLvl" and val(x) in "012345"), 0)
        if style.lower() in ("title", "tytu", "tytuł") and not title:
            title = text
            continue
        blocks.append((level, text))
    core = "docProps/core.xml"
    meta = {_tag(x): _tidy(x.text or "") for x in _xml(z, core)} if core in z.namelist() else {}
    return {"title": title or meta.get("title", ""), "author": "", "chapters": _cut(blocks, _by_heading(blocks) or _by_words(blocks), set())}


def _plain(raw: str) -> dict[str, Any]:
    raw = raw.replace("\r\n", "\n").replace("\r", "\n")
    if m := re.search(r"^\*\*\* ?START OF .*?\*\*\*$", raw, re.M | re.S):  # Project Gutenberg wraps its books in legal text
        raw = raw[m.end():]
        raw = re.split(r"^\*\*\* ?END OF ", raw, maxsplit=1, flags=re.M)[0]
    groups = [[r.strip() for r in g.split("\n") if r.strip()] for g in re.split(r"\n[ \t]*\n", raw)]
    groups = [g for g in groups if g]
    inner = sorted(len(r) for g in groups for r in g[:-1])
    # Rows of one even width are a paragraph that was broken to fit a page. Other rows are paragraphs of their own.
    wrapped = len(groups) > 2 and bool(inner) and 45 <= inner[len(inner) // 2] <= 100 and inner[int(len(inner) * .98)] <= 110
    blocks = []
    for g in groups:
        for r in ([" ".join(g)] if wrapped and not any(re.match(r"#{1,3}\s", r) for r in g) else g):
            m = re.match(r"(#{1,6})\s+(.*)", r)
            if text := _tidy(re.sub(r"(?<!\w)([*_]{1,3})(?=\S)(.+?)(?<=\S)\1(?!\w)", r"\2", m[2] if m else r)):
                blocks.append((len(m[1]) if m else 0, text))
    return {"title": "", "author": "", "chapters": _cut(blocks, _by_heading(blocks) or _by_words(blocks), set())}


# ---- chapters ----
def _by_heading(blocks: list[tuple[int, str]]) -> dict[int, str]:
    """Chapters begin at the largest heading that comes back. Under parts, the next smaller one counts too."""
    counts = {n: [t for lv, t in blocks if lv == n] for n in range(1, 7)}
    level = next((n for n, t in counts.items() if len(t) > 1), 0)
    if not level:
        return {}
    use = {level}
    if sum(bool(PART.match(t)) for t in counts[level]) * 2 > len(counts[level]):
        use |= {next((n for n in range(level + 1, 7) if len(counts[n]) > 1), level)}
    return {i: t for i, (lv, t) in enumerate(blocks) if lv in use}


def _by_words(blocks: list[tuple[int, str]]) -> dict[int, str]:
    """Rows such as “Chapter 5” or “Rozdział piąty”, or lone numbers when there are several."""
    named = {i: t for i, (_, t) in enumerate(blocks) if len(t) <= 110 and HEAD.match(t)}
    lone = {i: t for i, (_, t) in enumerate(blocks) if LONE.match(t)}
    return named if len(named) > 1 else {**named, **lone} if len(lone) > 1 else named


def _cut(blocks: list[tuple[int, str]], starts: dict[int, str], aside: set[int]) -> list[dict[str, Any]]:
    """Chapters with their passages. The first passage of a chapter is its title, because a narrator reads it out."""
    out: list[dict[str, Any]] = []
    order = sorted(starts)
    if blocks and (not order or order[0] > 0):
        order = [0, *order]
    carry: list[str] = []
    for n, a in enumerate(order):
        body, label = blocks[a:order[n + 1] if n + 1 < len(order) else len(blocks)], starts.get(a, "")
        head: list[str] = []
        while body and len(head) < 3 and (body[0][0] or (label and _norm(body[0][1]) and _norm(body[0][1]) in _norm(label))) and len(body[0][1]) <= 160:
            head.append(body.pop(0)[1])
        if head and not label.strip():
            label = head[0]
        if len(head) == 1 and (HEAD.match(head[0]) or LONE.match(head[0])) and body and len(body[0][1]) <= 60 and not body[0][0] and len(body) > 1 and re.match(r"[^\W\d_]", body[0][1]) and not re.search(r"[.!?…,;:\"”»]$", body[0][1]):
            head.append(body.pop(0)[1])  # “Chapter 5” with its title in the next row
        title = label if len(head) < 2 or _norm(head[1]) in _norm(label) else ". ".join(h.rstrip(".:") for h in head[:2])
        spoken_title = [re.sub(r"(?<![.!?…:])$", ".", h) for h in head or ([label] if label and a in starts else [])]
        lines = passages([t for _, t in body])
        if not lines:
            if PART.match(title) and not any(_norm(title) == _norm(starts[b]) for b in order[n + 1:] if b in starts):
                carry += spoken_title  # the title of a part is read before its first chapter
            continue
        said = " ".join(dict.fromkeys(carry + spoken_title))
        carry = []
        if said and spoken(said):
            lines.insert(0, {"text": said, "head": True})
        # What stands before the first chapter is mostly a title page, unless there is a lot of it.
        skip = a in aside or bool(ASIDE.match(title)) or (a not in starts and len(order) > 1 and sum(len(x["text"]) for x in lines) < 3000)
        out.append({"title": title[:160], "skip": skip, "lines": lines})
    if out and all(c["skip"] for c in out):
        out = [{**c, "skip": False} for c in out]
    return out


def passages(paragraphs: list[str]) -> list[dict[str, Any]]:
    """Paragraphs in portions that a voice reads well: very short ones would sound chopped, very long ones cannot be corrected easily."""
    out: list[dict[str, Any]] = []
    pause = False
    for p in paragraphs:
        if BREAK.match(p):
            pause = bool(out)
            continue
        if not re.search(r"\w", p):
            continue
        parts = [p]
        if len(p) > LONG:
            sentences = re.split(r"(?<=[.!?…])([\"'”’»)]*)\s+", p)
            joined = [sentences[i] + (sentences[i + 1] if i + 1 < len(sentences) else "") for i in range(0, len(sentences), 2)]
            size, at = -(-len(p) // LONG), 0
            box: dict[int, list[str]] = {}
            for s in joined:  # parts of similar length, so that no tiny one is left at the end
                box.setdefault(min(size - 1, int((at + len(s) / 2) * size / len(p))), []).append(s)
                at += len(s) + 1
            parts = [" ".join(x) for x in box.values()]
        for t in parts:
            if out and not pause and len(out[-1]["text"]) + len(t) < JOIN and len(parts) == 1:
                out[-1]["text"] += "\n" + t
            else:
                out.append({"text": t, **({"rest": True} if pause else {})})
            pause = False
    return out


def parse(raw: bytes, name: str) -> dict[str, Any]:
    ext = name.lower().rsplit(".", 1)[-1] if "." in name else "txt"
    try:
        if ext in ("epub", "docx"):
            with zipfile.ZipFile(io.BytesIO(raw)) as z:
                got = _epub(z) if ext == "epub" else _word(z)
        elif ext in ("txt", "md", ""):
            got = _plain(decode(raw))
        else:
            raise ScriptError("Use an EPUB, Word (DOCX) or text (TXT) file.")
    except (zipfile.BadZipFile, ElementTree.ParseError, KeyError, StopIteration) as e:
        raise ScriptError("This book could not be read. Save it again as EPUB, Word (DOCX) or text.") from e
    if not got["chapters"]:
        raise ScriptError("No text was found in this book.")
    if sum(len(c["lines"]) for c in got["chapters"]) > MAX_PASSAGES:
        raise ScriptError("This book is too long to load at once. Split it into smaller files.")
    # Tools that make books often leave the language at “en”, so Polish is recognised by its letters.
    text = " ".join(x["text"] for c in got["chapters"] for x in c["lines"][:40])[:200_000]
    got["language"] = "pl" if len(re.findall(r"[ąćęłńśźż]", text, re.I)) > len(text) * .015 else got.get("language", "")[:2].lower()
    return got


# ---- who speaks ----
_LAST = r"[A-ZĄĆĘŁŃÓŚŹŻ][\w’'-]+"
_WHO = rf"((?:(?:Mr|Mrs|Ms|Miss|Dr|Sir|Lady|Lord|Captain|Professor|Aunt|Uncle|Pan|Pani|Doktor|Profesor|Ciotka|Wujek)\.?\s+)?{_LAST}(?:\s+{_LAST})?)"
_EN = (r"(?:said|says|asked|asks|replied|answered|whispered|shouted|cried|called|muttered|murmured|added|continued|exclaimed|began|snapped|sighed|laughed|yelled|screamed|agreed|explained|insisted|repeated|remarked|observed|returned|"
       r"inquired|demanded|declared|suggested|interrupted|growled|hissed|groaned|announced|admitted|went on)")
_PL = (r"(?:(?:powiedzia|rzek|zapyta|pyta|spyta|odpowiedzia|odpar|odrzek|zawoła|doda|stwierdzi|oznajmi|zauważy|przyzna|wyjaśni|przerwa|wtrąci|poprosi|powtórzy|upewni|zgodzi|zapewni|wymamrota|wyszepta|szepta|rzuci|odezwa|zaśmia|roześmia|"
       r"uśmiechną|mówi|woła|krzycza|zaprotestowa|wrzasn)ł?(?:a|o)?|(?:szepn|krzykn|mrukn|warkn|burkn|jękn|westchn|wykrzykn|ciągn|fukn|prychn|syk?n|wrzasn|uśmiechn)(?:ął|ęła)|mówi|pyta|odpowiada|szepcze|krzyczy|woła|dodaje|mruczy)")
_BETWEEN = r"(?:\s+się)?(?:\s+(?!(?:do|o|od|na|z|ze|w|we|ku|przy|za|po|u|to|at|in|with|as)\b)[a-ząćęłńóśźż]+)?"
TAGS = (re.compile(rf"\b{_EN}(?:\s+[a-z]+ly)?\s+{_WHO}"), re.compile(rf"{_WHO}\s+(?:[a-z]+ly\s+)?{_EN}\b"), re.compile(rf"\b(?i:{_PL}){_BETWEEN}\s+{_WHO}"), re.compile(rf"{_WHO}\s+(?:cicho\s+|głośno\s+)?{_PL}\b"))
NOBODY = {"i", "he", "she", "they", "it", "we", "you", "the", "a", "an", "but", "and", "then", "when", "as", "so", "on", "ona", "ono", "oni", "one", "ja", "ty", "my", "wy", "a", "ale", "potem", "gdy", "kiedy", "nagle", "wtedy", "to", "ktoś",
          "this", "that", "his", "her", "after", "before", "there", "suddenly", "finally", "someone", "nobody", "nikt", "jego", "jej", "tak", "nie", "yes", "no", "chapter"}
VERB = re.compile(r"^(?:\w{2,}(?:ł|ła|ło|li|ły)|mówi|pyta|odpowiada|szepcze|krzyczy|woła|dodaje|mruczy)$")
QUOTES = re.compile(r"“([^”]+)(?:”|$)|\"([^\"]+)(?:\"|$)|„([^”\"]+)(?:[”\"]|$)|«([^»]+)(?:»|$)")
SINGLE = re.compile(r"(?<!\w)‘(.+?[.,!?…—])’(?!\w)")


def _name(text: str) -> str:
    for rx in TAGS:
        for m in rx.finditer(text):
            words = m[1].split()
            while words and words[0].lower() in NOBODY:
                words = words[1:]
            if words:
                return re.sub(r"['’]s$", "", " ".join(words)).rstrip("'’-")[:60]
    return ""


def _pieces(p: str) -> list[tuple[bool, str]]:
    """A paragraph as (somebody speaks, words)."""
    if m := re.match(r"([—–-])\s*(?=\S)", p):  # Polish, French or Spanish dialogue with a dash
        dash, parts = m[1], re.split(rf"\s+{m[1]}\s*(?=[\w„“\"(…])|\s+{m[1]}\s+", p[m.end():])
        out: list[tuple[bool, str]] = []
        for i, x in enumerate(parts):
            told = bool(i) and out[-1][0] and any(VERB.match(w) for w in re.findall(r"\w+", x.split(". ")[0])[:4])
            if i and out[-1][0] and not told:
                out[-1] = (True, f"{out[-1][1]} {dash} {x}")
            else:
                out.append((not told, x))
        return [(s, x.strip()) for s, x in out if x.strip()]
    rx = QUOTES if re.search(r"[“\"„«]", p) else SINGLE
    out, at = [], 0
    for m in rx.finditer(p):
        said = next(g for g in m.groups() if g).strip()
        if not re.search(r"[.,!?…—–:;-]$", said):
            if m.end() < len(p) or p[:m.start()].strip():
                continue  # a title or a word in quotes, not speech
        if before := p[at:m.start()].strip():
            out.append((False, before))
        out.append((True, said))
        at = m.end()
    if rest := p[at:].strip():
        if out and not re.search(r"\w", rest):
            out[-1] = (out[-1][0], out[-1][1] + rest)
        else:
            out.append((False, rest))
    return out


def speech(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Cuts what the characters say out of the narration and guesses who speaks. “?” means that nobody could be named.

    Untouched passages stay as they are, so their recordings are kept."""
    out: list[dict[str, Any]] = []
    recent: list[str] = []  # who spoke in the last paragraphs, as long as nothing but speech came between
    for x in lines:
        if x.get("head") or x.get("who"):
            out.append(x)
            recent = []
            continue
        found: list[tuple[str, str]] = []
        for p in x["text"].split("\n"):
            pieces = _pieces(p)
            if not any(s for s, _ in pieces):
                recent = []
                found.append(("", p.strip()))
                continue
            who = _name(" … ".join(t for s, t in pieces if not s))
            if not who and len(pieces) == 1 and len(recent) > 1 and recent[-1] != recent[-2] and "?" not in recent[-2:]:
                who = recent[-2]  # two people taking turns
            who = who or "?"
            recent = [*recent, who][-2:]
            found += [(who if s else "", t) for s, t in pieces]
        if all(not w for w, _ in found):
            out.append(x)
            continue
        merged: list[tuple[str, str]] = []
        for w, t in found:
            if merged and merged[-1][0] == w and w != "?":
                merged[-1] = (w, f"{merged[-1][1]}\n{t}")
            elif re.search(r"\w", t):
                merged.append((w, t))
        base = {k: v for k, v in x.items() if k not in ("id", "text", "who", "rest", "use", "use_at", "secs", "ref_id", "tight")}
        out += [{**base, "who": w, "text": t, **({"rest": True} if x.get("rest") and not i else {}), **({"tight": True} if i or x.get("tight") else {})} for i, (w, t) in enumerate(merged)]
    return out


# ---- saving a finished book ----
FORMATS = {"m4b": "One audiobook file with chapters (M4B)", "mp3": "MP3, one file per chapter", "wav": "WAV, one file per chapter"}


def silence(x: dict[str, Any], before: dict[str, Any] | None, gap: float) -> float:
    """Milliseconds of quiet in front of a passage."""
    return 500 if before is None else 1300 if before.get("head") else max(1800.0, gap) if x.get("rest") else min(250.0, gap) if x.get("tight") else gap


def export(parts: list[dict[str, Any]], folder: Path, name: str, o: dict[str, Any], meta: dict[str, str], cover: Path | None, tell: Callable[[int], None], stop: threading.Event) -> list[str]:
    """`parts`: chapters with a title and files with the silence before them. Works chapter by chapter, because a whole book does not fit in memory."""
    fmt, rate, kbps = o.get("format", "m4b"), 44100, max(32, min(320, int(o.get("bitrate") or 96)))
    if fmt not in FORMATS:
        raise audio.AudioError(f"Unknown format “{fmt}”.")
    folder.mkdir(parents=True, exist_ok=True)
    work = folder / f".{new_id()}"
    work.mkdir()
    done, lock, width = 0, threading.Lock(), max(2, len(str(len(parts))))
    tags = [x for k, v in {"album": name, "artist": meta.get("author"), "album_artist": meta.get("author"), "composer": meta.get("narrator"), "genre": "Audiobook"}.items() if v for x in ("-metadata", f"{k}={v}")]
    art = ["-i", str(cover)] if cover and fmt == "mp3" else []

    def one(n: int, c: dict[str, Any]) -> Path | None:
        nonlocal done
        if stop.is_set():
            return None
        if c.get("mix"):  # edited on the timeline
            c["files"] = [{"file": str(c["mix"]())}]
        data, sr, _ = audio.assemble([{**f, "pause_after": 1500 if i == len(c["files"]) - 1 else 0} for i, f in enumerate(c["files"])])
        level = audio.loudness(data, sr)["lufs"]
        if level is not None:
            data = data * min(10 ** ((float(o.get("lufs") or -19) - level) / 20), 30.0)
        ext = {"m4b": "m4a"}.get(fmt, fmt)
        f = work / f"{n + 1:0{width}d}.{ext}"
        codec = {"m4b": ["-c:a", "aac", "-b:a", f"{kbps}k"], "mp3": ["-c:a", "libmp3lame", "-b:a", f"{kbps}k", "-id3v2_version", "3"], "wav": ["-c:a", "pcm_s16le"]}[fmt]
        audio.ff(["-y", "-f", "f32le", "-ar", str(sr), "-ac", "1", "-i", "-", *art, "-map", "0:a", *(["-map", "1:v", "-c:v", "copy", "-disposition:v", "attached_pic"] if art else []),
                  "-af", "alimiter=limit=0.7:level=false:attack=2:release=60", "-ar", str(rate), *codec, *tags, "-metadata", f"title={c['title']}", "-metadata", f"track={n + 1}/{len(parts)}", str(f)], data.astype(np.float32).tobytes(), 3600)
        with lock:
            done += 1
            tell(done)
        return f
    try:
        with ThreadPoolExecutor(3) as pool:  # a chapter of an hour needs about a gigabyte, so not more at once
            files = list(pool.map(lambda x: one(*x), enumerate(parts)))
        if stop.is_set():
            return []
        if fmt != "m4b":
            place = audio.unique(folder / audio.safe_name(name))
            place.mkdir()
            out = []
            for n, (f, c) in enumerate(zip(files, parts)):
                target = place / f"{n + 1:0{width}d} {audio.safe_name(c['title'] or name)[:80].strip()}{f.suffix}"  # type: ignore[union-attr]
                os.replace(f, target)  # type: ignore[arg-type]
                out.append(str(target))
            if cover:
                shutil.copyfile(cover, place / "cover.jpg")
            return out
        esc = lambda t: re.sub(r"([=;#\\\n])", r"\\\1", t)  # noqa: E731
        info, at = [";FFMETADATA1", *(f"{k}={esc(v)}" for k, v in {"title": name, "album": name, "artist": meta.get("author"), "album_artist": meta.get("author"), "composer": meta.get("narrator"), "genre": "Audiobook"}.items() if v)], 0.0
        for f, c in zip(files, parts):
            end = at + audio.ffprobe(f)["duration"]  # type: ignore[arg-type]
            info += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={round(at * 1000)}", f"END={round(end * 1000)}", f"title={esc(c['title'] or name)}"]
            at = end
        (work / "info.txt").write_text("\n".join(info), "utf-8")
        (work / "list.txt").write_text("".join(f"file '{f.name}'\n" for f in files), "utf-8")  # type: ignore[union-attr]
        target, tmp = audio.unique(folder / f"{audio.safe_name(name)}.m4b"), work / "book.m4b"
        audio.ff(["-y", "-f", "concat", "-i", str(work / "list.txt"), "-i", str(work / "info.txt"), *(["-i", str(cover)] if cover else []), "-map", "0:a", "-map_metadata", "1", "-map_chapters", "1",
                  *(["-map", "2:v", "-disposition:v:0", "attached_pic"] if cover else []), "-c", "copy", "-movflags", "+faststart", "-f", "mp4", str(tmp)], timeout=3600)
        os.replace(tmp, target)
        return [str(target)]
    finally:
        shutil.rmtree(work, ignore_errors=True)
