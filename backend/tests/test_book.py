import io
import json
import shutil
import subprocess
import time
import zipfile
from pathlib import Path

import pytest
from conftest import finish, make_voice

from lavs import book, script

PAGE = '<?xml version="1.0"?><!DOCTYPE html><html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><head><title>x</title></head><body{t}>{b}</body></html>'


def epub(pages, toc=None, ncx=None, extra=None, author="Jan Nowak"):
    """pages: name -> (body, epub:type of the body)."""
    f = io.BytesIO()
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("META-INF/container.xml", '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/book.opf"/></rootfiles></container>')
        man = "".join(f'<item id="{n}" href="text/{n}%20x.xhtml" media-type="application/xhtml+xml"/>' for n in pages)
        man += '<item id="nav" href="nav.xhtml" properties="nav" media-type="application/xhtml+xml"/>' if toc else ""
        man += '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>' if ncx else ""
        z.writestr("OEBPS/book.opf", f'<package xmlns="http://www.idpf.org/2007/opf" xmlns:dc="http://purl.org/dc/elements/1.1/"><metadata><dc:title>The Long Way</dc:title><dc:creator>{author}</dc:creator></metadata>'
                   f'<manifest>{man}</manifest><spine toc="ncx">{"".join(f"<itemref idref={chr(34)}{n}{chr(34)}/>" for n in pages)}</spine></package>')
        for n, (b, t) in pages.items():
            z.writestr(f"OEBPS/text/{n} x.xhtml", PAGE.format(b=b, t=f' epub:type="{t}"' if t else ""))
        if toc:
            z.writestr("OEBPS/nav.xhtml", PAGE.format(t="", b='<nav epub:type="toc"><ol>' + "".join(f'<li><a href="text/{h}">{t}</a></li>' for t, h in toc) + '</ol></nav><nav epub:type="landmarks"><ol><li><a href="text/a%20x.xhtml">Start</a></li></ol></nav>'))
        if ncx:
            z.writestr("OEBPS/toc.ncx", '<!DOCTYPE ncx PUBLIC "-//NISO//DTD ncx 2005-1//EN" "http://www.daisy.org/z3986/2005/ncx-2005-1.dtd"><ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"><navMap>'
                       + "".join(f'<navPoint><navLabel><text>{t}</text></navLabel><content src="text/{h}"/></navPoint>' for t, h in ncx) + "</navMap></ncx>")
        for k, v in (extra or {}).items():
            z.writestr(k, v)
    return f.getvalue()


def chapters(got):
    return [(c["title"], c["skip"], [x["text"] for x in c["lines"]]) for c in got["chapters"]]


BODY = "<p>She walked<sup>12</sup> home&nbsp;in the <i>rain</i>.<a epub:type='noteref' href='#n'>3</a></p>"


def test_epub_uses_the_table_of_contents_and_leaves_out_special_pages():
    raw = epub({"c": ("<h1>The Long Way</h1><p>by Jan Nowak</p>", "titlepage"), "a": (f"<h2>Chapter 1</h2><h3>Rain</h3>{BODY}<aside epub:type='footnote'><p>A note.</p></aside>", ""),
                "b": ("<div id='s2'><h2>Chapter 2</h2><p>First.</p></div><hr/><p>Second.</p><h2 id='s3'>Chapter 3</h2><p>Third.</p>", "")},
               toc=[("Chapter 1: Rain", "a%20x.xhtml"), ("Chapter 2", "b%20x.xhtml#s2"), ("Chapter 3", "b%20x.xhtml#s3")])
    got = book.parse(raw, "x.epub")
    assert (got["title"], got["author"]) == ("The Long Way", "Jan Nowak")
    c = chapters(got)
    assert got["language"] == ""
    assert [(t, s) for t, s, _ in c] == [("The Long Way", True), ("Chapter 1: Rain", False), ("Chapter 2", False), ("Chapter 3", False)], c
    assert c[1][2] == ["Chapter 1. Rain.", "She walked home in the rain."]
    assert c[2][2] == ["Chapter 2.", "First.", "Second."]
    assert [x.get("rest") for x in got["chapters"][2]["lines"]] == [None, None, True]  # a longer pause where the book has a line


def test_epub_2_and_epub_without_contents():
    pages = {"a": ("<p>Rozdział pierwszy</p><p>Był las.</p>", ""), "b": ("<p>Rozdział drugi</p><p>Był dom.</p>", "")}
    c = chapters(book.parse(epub(pages, ncx=[("Rozdział pierwszy", "a%20x.xhtml"), ("Rozdział drugi", "b%20x.xhtml")]), "x.epub"))
    assert c == [("Rozdział pierwszy", False, ["Rozdział pierwszy.", "Był las."]), ("Rozdział drugi", False, ["Rozdział drugi.", "Był dom."])]
    c = chapters(book.parse(epub({k: (b.replace("<p>Roz", "<h1>Roz").replace("wszy</p>", "wszy</h1>").replace("drugi</p>", "drugi</h1>"), "") for k, (b, _) in pages.items()}), "x.epub"))
    assert [x[0] for x in c] == ["Rozdział pierwszy", "Rozdział drugi"]


def test_protected_and_broken_books_are_refused():
    lock = '<encryption xmlns:e="http://www.w3.org/2001/04/xmlenc#"><e:EncryptedData><e:CipherData><e:CipherReference URI="OEBPS/text/{0}"/></e:CipherData></e:EncryptedData></encryption>'
    pages = {"a": ("<h1>One</h1><p>Text.</p>", "")}
    with pytest.raises(script.ScriptError, match="DRM"):
        book.parse(epub(pages, extra={"META-INF/encryption.xml": lock.format("a.xhtml")}), "x.epub")
    assert book.parse(epub(pages, extra={"META-INF/encryption.xml": lock.format("font.otf")}), "x.epub")["chapters"]  # only a font is scrambled
    for raw, name in ((b"nope", "x.epub"), (b"", "x.txt"), (b"text", "x.pdf")):
        with pytest.raises(script.ScriptError):
            book.parse(raw, name)


def test_plain_text_with_wrapped_rows_and_gutenberg_frame():
    para = "It was a long and cold evening in the town, and nobody wanted to\nleave the house, because the wind was so strong that it broke the\nbranches of the old trees."
    t = f"Legal text\n*** START OF THE PROJECT GUTENBERG EBOOK X ***\n\nCHAPTER I.\n\n{para}\n\n{para}\n\n* * *\n\n{para}\n\nCHAPTER II.\n\n{para}\n\n*** END OF THE PROJECT GUTENBERG EBOOK X ***\nMore legal text"
    c = book.parse(t.encode(), "x.txt")["chapters"]
    assert [x["title"] for x in c] == ["CHAPTER I.", "CHAPTER II."]
    assert "\n" not in c[1]["lines"][1]["text"] and "Legal" not in str(c) and "legal" not in str(c)
    assert len(c[0]["lines"]) == 3 and c[0]["lines"][2]["rest"]  # two short paragraphs are one recording, the third stands after a break


def test_plain_text_with_a_paragraph_in_each_row_and_lone_numbers():
    c = chapters(book.parse("Mój wstęp.\n1\nPierwsze zdanie.\nDrugie zdanie.\n2\nTrzecie zdanie.\n".encode("cp1250"), "x.txt"))
    assert [(t, x) for t, _, x in c] == [("", ["Mój wstęp."]), ("1", ["1.", "Pierwsze zdanie.\nDrugie zdanie."]), ("2", ["2.", "Trzecie zdanie."])]
    c = chapters(book.parse(b"Just one text.\nNo chapters at all.", "x.txt"))
    assert c == [("", False, ["Just one text.\nNo chapters at all."])]


def test_word_headings_and_parts():
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    p = lambda t, s="": f'<w:p>{f"<w:pPr><w:pStyle w:val={chr(34)}{s}{chr(34)}/></w:pPr>" if s else ""}<w:r><w:t>{t}</w:t></w:r></w:p>'  # noqa: E731
    f = io.BytesIO()
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("word/styles.xml", f'<w:styles {w}><w:style w:styleId="Nagwek1"><w:name w:val="heading 1"/></w:style><w:style w:styleId="Nagwek2"><w:name w:val="heading 2"/></w:style></w:styles>')
        z.writestr("word/document.xml", f'<w:document {w}><w:body>{p("Moja książka", "Title")}{p("Część 1", "Nagwek1")}{p("Las", "Nagwek2")}{p("Szum drzew.")}{p("Dom", "Nagwek2")}{p("Cisza [x] tu.")}{p("Część 2", "Nagwek1")}{p("Morze", "Nagwek2")}{p("Fale.")}</w:body></w:document>')
    got = book.parse(f.getvalue(), "x.docx")
    assert got["title"] == "Moja książka" and got["language"] == "pl"
    assert [(t, x) for t, _, x in chapters(got)] == [("Las", ["Część 1. Las.", "Szum drzew."]), ("Dom", ["Dom.", "Cisza (x) tu."]), ("Morze", ["Część 2. Morze.", "Fale."])]


def test_long_paragraphs_are_split_at_sentences_into_even_parts():
    p = " ".join(f"“This is sentence number {i}, and it is quite long.”" for i in range(40))
    out = [x["text"] for x in book.passages([p])]
    assert " ".join(out) == p and all(300 < len(x) <= 900 for x in out) and all(x.endswith("”") for x in out)


# ---- who speaks ----
def said(text):
    return [(x["who"], x["text"]) for x in book.speech([{"id": "a", "who": "", "text": text}])]


def test_speech_in_quotes_with_names():
    assert said("“Wait,” said Anna quietly, “I hear something.”\n“What is it?”\n“A dog,” Mr. Brown replied.") == [
        ("Anna", "Wait,"), ("", "said Anna quietly,"), ("Anna", "I hear something."), ("?", "What is it?"), ("Mr. Brown", "A dog,"), ("", "Mr. Brown replied.")]
    assert said("He called it a “small problem” and left.") == [("", "He called it a “small problem” and left.")]
    assert said("‘Don’t go,’ said Tom. He didn’t move.") == [("Tom", "Don’t go,"), ("", "said Tom. He didn’t move.")]
    assert said("\"Yes,\" he said.") == [("?", "Yes,"), ("", "he said.")]


def test_speech_with_a_dash():
    assert said("— Idę do domu — powiedział cicho Jan. — Jest późno.\n— Zostań — szepnęła Anna Nowak.\nZa oknem padał deszcz — jak zwykle.") == [
        ("Jan", "Idę do domu"), ("", "powiedział cicho Jan."), ("Jan", "Jest późno."), ("Anna Nowak", "Zostań"), ("", "szepnęła Anna Nowak.\nZa oknem padał deszcz — jak zwykle.")]
    assert said("– Nie wiem – może jutro – odparł.") == [("?", "Nie wiem – może jutro"), ("", "odparł.")]
    assert said("— Nie mów tego do Jana — powiedziała do Jana.")[0][0] == "?"  # Jan listens here


def test_two_people_taking_turns_and_untouched_passages():
    out = said("“One,” said Anna.\n“Two,” said Tom.\n“Three.”\n“Four.”\nIt was dark.\n“Five.”")
    assert [w for w, _ in out if w] == ["Anna", "Tom", "Anna", "Tom", "?"]
    plain = [{"id": "a", "ch": "c", "who": "", "text": "It was dark."}, {"id": "b", "ch": "c", "who": "", "text": "“Go,” said Tom.", "rest": True, "use": "x"}]
    out = book.speech(plain)
    assert out[0] is plain[0] and out[1] == {"ch": "c", "who": "Tom", "text": "Go,", "rest": True} and out[2] == {"ch": "c", "who": "", "text": "said Tom.", "tight": True}


# ---- recording and saving ----
def make(c, id_="book1", **k):
    a, b = make_voice(c, "Reader"), make_voice(c, "Anna")
    doc = {"kind": "drama3", "gap_ms": 600, "cast": [{"name": "", "voice_id": a["id"]}, {"name": "Anna", "voice_id": b["id"]}, {"name": "?", "voice_id": None}],
           "chapters": [{"id": "c0", "title": "Copyright", "skip": True}, {"id": "c1", "title": "One; the = start"}, {"id": "c2", "title": "Two"}],
           "lines": [{"id": "z", "ch": "c0", "who": "", "text": "All rights reserved."}, *({"id": f"{ch}{i}", "ch": ch, "who": ("", "Anna", "?")[i % 3], "text": f"Passage {i} of {ch}.", **({"head": True} if not i else {})} for ch in ("c1", "c2") for i in range(4))], **k}
    r = c.put(f"/api/documents/{id_}", json={"kind": "book", "name": "My book", "data": doc, "project_id": None})
    assert r.status_code == 200, r.text
    return doc, a, b


def start(c, **k):
    r = c.post("/api/jobs", json={"type": "script", "title": "My book", "payload": {"script_id": "book1", "book": True, **k}})
    assert r.status_code == 200, r.text
    return finish(c, r.json())


def recorded(c):
    return [g["params"]["line_id"] for g in c.get("/api/script/book1/recordings").json()]


def test_a_book_is_recorded_in_portions_from_where_it_stopped(client):
    _, a, b = make(client)
    j = start(client, seconds=2.5)  # every fake recording lasts a second
    assert j["status"] == "completed" and recorded(client) == ["c10", "c11", "c12"], j
    assert [g["voice_id"] for g in client.get("/api/script/book1/recordings").json()] == [a["id"], b["id"], a["id"]]  # nobody was found for “?”, so the narrator reads it
    start(client, chapters=["c1"])
    assert recorded(client)[3:] == ["c13"]
    start(client)
    assert recorded(client)[4:] == ["c20", "c21", "c22", "c23"]  # the page that is left out was never recorded
    assert start(client)["result"]["generations"] == []


def save_book(c, **k):
    r = c.post("/api/book/book1/export", json={"name": "My book", "chapters": ["c1", "c2"], "meta": {"author": "Jan Nowak", "narrator": "Reader"}, **k})
    assert r.status_code == 200, r.text
    end = time.time() + 60
    while (s := c.get("/api/book/book1/export").json())["status"] == "saving" and time.time() < end:
        time.sleep(.05)
    assert s["status"] == "done" and s["done"] == s["total"], s
    return [Path(f) for f in s["files"]]


def test_one_file_with_chapters_and_cover(client, tmp_path):
    make(client)
    start(client)
    png = subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-f", "lavfi", "-i", "color=red:s=2000x3000", "-frames:v", "1", "-f", "image2pipe", "-c:v", "png", "-"], capture_output=True, check=True).stdout
    r = client.post("/api/book/book1/cover", files={"file": ("a.png", png)})
    assert r.status_code == 200, r.text
    assert client.post("/api/book/book1/cover", files={"file": ("a.png", b"no picture")}).status_code == 400
    (tmp_path / "it's out").mkdir()
    [f] = save_book(client, folder=str(tmp_path / "it's out"), cover=r.json()["path"], options={"format": "m4b"})
    assert f.name == "My book.m4b" and [x.name for x in f.parent.iterdir()] == ["My book.m4b"]  # no leftovers
    info = json.loads(subprocess.run([shutil.which("ffprobe"), "-v", "error", "-show_format", "-show_streams", "-show_chapters", "-of", "json", str(f)], capture_output=True, check=True).stdout)
    assert [x["tags"]["title"] for x in info["chapters"]] == ["One; the = start", "Two"]
    # 4 recordings of a second each: .5 before, 1.3 after the title, .6 between the others, 1.5 at the end
    assert abs(float(info["chapters"][1]["start_time"]) - 8.5) < .1 and abs(float(info["format"]["duration"]) - 17) < .2
    tags = info["format"]["tags"]
    assert (tags["title"], tags["artist"], tags["composer"]) == ("My book", "Jan Nowak", "Reader")
    pic = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert pic["codec_name"] == "mjpeg" and pic["height"] == 1600 and pic["disposition"]["attached_pic"]


def test_a_file_for_each_chapter(client, tmp_path):
    make(client)
    start(client, seconds=5)
    files = save_book(client, folder=str(tmp_path), options={"format": "mp3", "bitrate": 128})
    assert [f.name for f in files] == ["01 One; the = start.mp3", "02 Two.mp3"] and files[0].parent.name == "My book"
    info = json.loads(subprocess.run([shutil.which("ffprobe"), "-v", "error", "-show_format", "-of", "json", str(files[1])], capture_output=True, check=True).stdout)["format"]
    assert info["tags"]["track"] == "2/2" and info["tags"]["album"] == "My book" and abs(float(info["duration"]) - 3) < .1
    assert client.post("/api/book/book1/export", json={"chapters": ["nope"]}).status_code == 400
