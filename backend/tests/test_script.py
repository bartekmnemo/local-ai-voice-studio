import csv
import io
import json
import time
import zipfile
from pathlib import Path

import pytest
import soundfile as sf
from conftest import finish, make_voice

from lavs import engine, script


def lines(text, name="a.txt", **k):
    return [(x["who"], x["text"], x["key"], x["scene"]) for x in script.parse(text.encode(), name, **k)["lines"]]


def test_names_directions_scenes_and_wrapped_rows():
    t = "# Market\nANNA: Good morning.\nMAREK (whispering): Quiet,\nor they will hear us.\nA door opens.\nAnna: (laughs) So what?\nOld man: What time is it? It is 12:30.\nHe had one rule in life: never run.\n"
    assert lines(t) == [("ANNA", "Good morning.", "", "Market"), ("MAREK", "[whispering] Quiet, or they will hear us.", "", "Market"), ("", "A door opens.", "", "Market"),
                        ("Anna", "[laughs] So what?", "", "Market"), ("Old man", "What time is it? It is 12:30.", "", "Market"), ("", "He had one rule in life: never run.", "", "Market")]


def test_screenplay_with_names_above_the_words():
    t = "INT. KITCHEN - NIGHT\n\nANNA\n(whispering)\nDo you hear that?\nSomeone is coming.\n\nMarek stands up.\n\nMAREK (cont'd)\nOnly the wind.\n"
    assert lines(t) == [("ANNA", "[whispering] Do you hear that? Someone is coming.", "", "INT. KITCHEN - NIGHT"), ("", "Marek stands up.", "", "INT. KITCHEN - NIGHT"),
                        ("MAREK", "Only the wind.", "", "INT. KITCHEN - NIGHT")]


def test_plain_text_has_no_characters():
    assert [x[0] for x in lines("Once upon a time a king left his castle.\n\nNobody knew him.")] == ["", ""]


def test_tables_with_and_without_titles():
    got = script.parse("ID;Postać;Tekst;Uwagi\nq1_001;Anna;Witaj.;szeptem\nq1_002;Bob;\"Idź; już\";\n".encode("cp1250"), "a.csv")
    assert {k: v for k, v in got["use"].items() if v is not None} == {"who": 1, "text": 2, "key": 0, "note": 3} and got["lines"][0] == {"who": "Anna", "text": "[szeptem] Witaj.", "key": "q1_001", "scene": ""} and got["lines"][1]["text"] == "Idź; już"
    assert lines("line_1\tAnna\tHello there my friend\nline_2\tBob\tGood to see you again\nline_3\tAnna\tLikewise I am sure")[2] == ("Anna", "Likewise I am sure", "line_3", "")
    two = "Name,EN,PL\nAnna,Hello,Cześć\nBob,Go,Idź\n".encode()
    assert [x["text"] for x in script.parse(two, "a.csv")["lines"]] == ["Hello", "Go"]
    assert [x["text"] for x in script.parse(two, "a.csv", {"text": 2, "who": None})["lines"]] == ["Cześć", "Idź"]


W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def docx(body):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("word/document.xml", f"<w:document {W}><w:body>{body}</w:body></w:document>")
    return b.getvalue()


def para(t):
    return f"<w:p><w:r><w:t>{t}</w:t></w:r></w:p>"


def test_word_files():
    assert [(x["who"], x["text"]) for x in script.parse(docx(para("ANNA: Hello.") + para("BOB: Hi.")), "a.docx")["lines"]] == [("ANNA", "Hello."), ("BOB", "Hi.")]
    got = script.parse(docx("".join(map(para, ("ANNA", "(softly)", "Hello.", "BOB", "Hi.", "They leave.")))), "a.docx")["lines"]
    assert [(x["who"], x["text"]) for x in got] == [("ANNA", "[softly] Hello."), ("BOB", "Hi."), ("", "They leave.")]
    row = lambda *c: "<w:tr>" + "".join(f"<w:tc>{para(x)}</w:tc>" for x in c) + "</w:tr>"  # noqa: E731
    got = script.parse(docx("<w:tbl>" + row("Character", "Line") + row("Anna", "Hello.") + "</w:tbl>"), "a.docx")["lines"]
    assert [(x["who"], x["text"]) for x in got] == [("Anna", "Hello.")]


def xlsx(evil=""):
    b, m, r = io.BytesIO(), "http://schemas.openxmlformats.org/spreadsheetml/2006/main", "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook xmlns="{m}" xmlns:r="{r}"><sheets><sheet name="Notes" r:id="a"/><sheet name="Dubbing" r:id="b"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships><Relationship Id="a" Target="worksheets/sheet1.xml"/><Relationship Id="b" Target="/xl/worksheets/sheet2.xml"/></Relationships>')
        z.writestr("xl/sharedStrings.xml", f'{evil}<sst xmlns="{m}"><si><t>Character</t></si><si><t>Text</t></si><si><r><t>Hel</t></r><r><t>lo.</t></r></si></sst>')
        z.writestr("xl/worksheets/sheet1.xml", f'<worksheet xmlns="{m}"><sheetData><row><c r="A1" t="inlineStr"><is><t>Read me</t></is></c></row></sheetData></worksheet>')
        z.writestr("xl/worksheets/sheet2.xml", f'<worksheet xmlns="{m}"><sheetData><row><c r="A1" t="inlineStr"><is><t>Nr</t></is></c><c r="B1" t="s"><v>0</v></c><c r="D1" t="s"><v>1</v></c></row>'
                                               '<row><c r="A2"><v>7.0</v></c><c r="B2" t="inlineStr"><is><t>Anna</t></is></c><c r="D2" t="s"><v>2</v></c></row></sheetData></worksheet>')
    return b.getvalue()


def test_excel_files():
    got = script.parse(xlsx(), "a.xlsx", sheet="Dubbing")
    assert got["sheets"] == ["Notes", "Dubbing"] and got["lines"] == [{"who": "Anna", "text": "Hello.", "key": "7", "scene": ""}]


@pytest.mark.parametrize("raw,name", [(b"not a zip", "a.xlsx"), (xlsx('<!DOCTYPE x [<!ENTITY a "b">]>'), "a.xlsx"), (b"x", "a.pdf"), (b"  \n", "a.txt")])
def test_unreadable_files_are_explained(raw, name):
    with pytest.raises(script.ScriptError):
        script.parse(raw, name)


# ---- recording ----
def save(c, doc, id_="scr1"):
    r = c.put(f"/api/documents/{id_}", json={"kind": "scenario", "name": "My script", "data": doc, "project_id": None})
    assert r.status_code == 200, r.text


def start(c, id_="scr1", **k):
    r = c.post("/api/jobs", json={"type": "script", "title": "My script", "payload": {"script_id": id_, **k}})
    assert r.status_code == 200, r.text
    return r.json()


def make(c, n=3, **k):
    a, b = make_voice(c, "Anna"), make_voice(c, "Bob")
    return {"kind": "drama3", "cast": [{"name": "ANNA", "voice_id": a["id"]}, {"name": "Bob", "voice_id": b["id"]}, {"name": "", "voice_id": None}],
            "lines": [{"id": f"l{i}", "who": ("Anna", "Bob", "")[i % 3], "text": f"Line number {i}."} for i in range(n)], **k}


def takes(c, id_="scr1"):
    return c.get(f"/api/script/{id_}/recordings").json()


def test_records_only_what_is_missing_or_changed(client):
    doc = make(client, 6)
    save(client, doc)
    j = finish(client, start(client))
    assert j["status"] == "completed" and len(j["result"]["generations"]) == 4, j
    assert [g["params"]["line_id"] for g in takes(client)] == ["l0", "l1", "l3", "l4"]  # nobody speaks l2 and l5
    assert client.get("/api/generations").json()["total"] == 0 and client.get("/api/generations", params={"kind": "line"}).json()["total"] == 4
    assert finish(client, start(client))["result"]["generations"] == []
    doc["lines"][1]["text"] = "Another text."
    save(client, doc)
    finish(client, start(client))
    assert [g["params"]["line_id"] for g in takes(client)][4:] == ["l1"]
    finish(client, start(client, lines=["l3"], again=True))
    assert [g["params"]["line_id"] for g in takes(client)][5:] == ["l3"]
    # A corrected word belongs to the recording, so the line stays ready.
    g = takes(client)[-1]
    assert finish(client, client.post("/api/jobs", json={"type": "segment", "payload": {"generation_id": g["id"], "index": 0, "text": "Line number three."}}).json())["status"] == "completed"
    assert takes(client)[-1]["clean_text"] == "Line number three."
    assert finish(client, start(client))["result"]["generations"] == []


def test_one_bad_line_does_not_stop_the_script(client):
    doc = make(client, 3)
    doc["lines"] = [{"id": "a", "who": "Anna", "text": "Fine."}, {"id": "b", "who": "Bob", "text": "<|im_start|> bad"}, {"id": "c", "who": "Bob", "text": "Also fine."}]
    save(client, doc)
    j = finish(client, start(client))
    assert j["status"] == "completed" and len(j["result"]["generations"]) == 2 and [e["line"] for e in j["result"]["errors"]] == ["b"]
    doc["lines"][0]["text"] = "OOM please"
    save(client, doc)
    assert finish(client, start(client))["error_kind"] == "oom"


def test_a_single_recording_goes_first(client, monkeypatch):
    monkeypatch.setattr(engine, "TEST_DELAY", 0.2, raising=False)
    doc = make(client, 9)
    save(client, doc)
    j = start(client)
    while not takes(client):
        time.sleep(0.02)
    one = finish(client, client.post("/api/jobs", json={"type": "tts", "payload": {"kind": "drama3", "voice_id": doc["cast"][0]["voice_id"], "text": "Me first."}}).json())
    assert one["status"] == "completed" and client.studio.job(j["id"])["status"] != "completed" and len(takes(client)) < 6
    j = finish(client, j)
    assert j["status"] == "completed" and len(takes(client)) == 6 and len(j["result"]["generations"]) == 6
    # Cancelling keeps what is ready, and the next start goes on from there.
    doc["lines"] += [{"id": f"m{i}", "who": "Bob", "text": f"More {i}."} for i in range(4)]
    save(client, doc)
    j = start(client)
    while len(takes(client)) < 7:
        time.sleep(0.02)
    client.post(f"/api/jobs/{j['id']}/cancel")
    assert finish(client, j)["status"] == "cancelled" and len(takes(client)) < 10
    finish(client, start(client))
    assert len(takes(client)) == 10


def test_export_names_folders_and_list(client):
    doc = make(client, 2)
    save(client, doc)
    finish(client, start(client))
    items = [{"id": g["id"], "name": "q1_001.wav" if i == 0 else "Q1_001", "who": "Anna", "text": g["clean_text"]} for i, g in enumerate(takes(client))]
    r = client.post("/api/script/export", json={"items": items, "name": "My: script", "whole": True, "gap_ms": 500, "by_character": True, "options": {"format": "wav"}}).json()
    folder = Path(r["folder"])
    assert sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*.*")) == ["Anna/Q1_001 (2).wav", "Anna/q1_001.wav", "My_ script.wav", "Script.csv"] and r["count"] == 2
    rows = list(csv.reader(io.StringIO((folder / "Script.csv").read_text("utf-8-sig")), delimiter=";" if ";" in (folder / "Script.csv").read_text("utf-8-sig") else ","))
    assert rows[1][:3] == ["Anna\\q1_001.wav", "Anna", "Line number 0."]
    g = json.loads(client.get("/api/peaks", params={"path": takes(client)[0]["file"]}).text)
    assert abs(g["duration"] - 1) < 0.01
    client.delete("/api/documents/scr1", params={"recordings": True})
    assert takes(client) == [] and not Path(items[0]["id"]).exists()


# ---- lengths ----
def test_times_in_tables_and_subtitles():
    t = lambda text, name="a.csv", **k: [(x["who"], x["text"], x.get("start"), x.get("secs")) for x in script.parse(text.encode(), name, **k)["lines"]]  # noqa: E731
    assert t("ID;Character;Line;Duration (ms)\na;Anna;Hello.;1500\nb;Bob;Hi.;\n") == [("Anna", "Hello.", None, 1.5), ("Bob", "Hi.", None, None)]
    assert t("TC In;TC Out;Character;Line\n00:00:01:00;00:00:02:12;Anna;Hello.\n", fps=24) == [("Anna", "Hello.", 1.0, 1.5)]
    assert t("Character,Line,Time\nAnna,Hello.,2.5\nBob,Hi.,1.2\n")[0][2:] == (None, 2.5)  # falling numbers are lengths
    assert t("Character,Line,Time\nAnna,Hello.,1.2\nBob,Hi.,2.5\n")[0][2:] == (1.2, None)  # growing numbers are start times
    srt = ("1\n00:00:01,000 --> 00:00:03,200\nANNA: Good morning, I was\n\n2\n00:00:03,300 --> 00:00:04,000\nlooking for you.\n\n"
           "3\n00:00:05,000 --> 00:00:07,000\n- Where?\n- <i>Upstairs.</i>\n\n4\n00:00:08,000 --> 00:00:09,000\n♪ ♪\n")
    want = [("ANNA", "Good morning, I was looking for you.", 1.0, 3.0), ("", "Where?", 5.0, 0.8), ("", "Upstairs.", 5.8, 1.2)]
    assert t(srt, "a.srt") == want and t(srt, "a.txt") == want
    assert t("WEBVTT\n\n00:01.000 --> 00:02.500 align:start\n<v Bob>Hi there.\n", "a.vtt") == [("Bob", "Hi there.", 1.0, 1.5)]


def fitted(c, i=-1):
    g = takes(c)[i]
    data, sr = sf.read(g["file"])
    return g, len(data) / sr


def test_lines_are_fitted_to_their_time(client):
    # The stand-in engine always speaks for one second.
    doc = make(client, 2)
    doc["lines"][0]["secs"], doc["lines"][1]["secs"] = 0.85, 2.0
    save(client, doc)
    assert finish(client, start(client))["status"] == "completed"
    (a, la), (b, lb) = fitted(client, 0), fitted(client, 1)
    # FFmpeg ends up to 4 ms early (measured on 300 clips), but a line is never longer than its time.
    assert 0.844 < la <= 0.8501 and a["params"]["fit"]["over"] == 0 and a["params"]["fit"]["ratio"] == pytest.approx(1.18, abs=0.02)
    assert lb == pytest.approx(1.0, abs=0.01) and b["params"]["fit"]["ratio"] == 1  # short enough, so the pace stays
    said = [x[1]["text"] for x in client.calls if x[0] == "run"]
    assert said[0] == "Line number 0." and said[1].startswith("[speaking quickly]") and len(said) == 4
    assert a["segments"][0]["text"] == "Line number 0." and a["clean_text"] == "Line number 0."
    assert len(list(Path(a["segments"][0]["file"]).parent.glob(f"{a['id']}*"))) == 1  # takes that were not used are gone
    # A new time only changes the pace. Nothing is recorded again.
    doc["lines"][0]["secs"], doc["fit"] = 0.5, "exact"
    save(client, doc)
    assert finish(client, start(client))["result"]["generations"] == []
    assert client.post("/api/script/scr1/fit").json()["count"] == 2 and client.post("/api/script/scr1/fit").json()["count"] == 0
    (a, la), (b, lb) = fitted(client, 0), fitted(client, 1)
    assert a["params"]["fit"]["over"] == pytest.approx(0.3, abs=0.02) and la == pytest.approx(0.8, abs=0.02)  # never cut off
    assert lb == pytest.approx(2.0, abs=0.002) and b["params"]["fit"]["ratio"] == pytest.approx(1 / 1.15, abs=0.001)
    # Other changes keep the length.
    finish(client, client.post("/api/jobs", json={"type": "segment", "payload": {"generation_id": b["id"], "index": 0, "text": "Something else."}}).json())
    assert fitted(client, 1)[1] == pytest.approx(2.0, abs=0.002)
    del doc["lines"][0]["secs"]
    save(client, doc)
    client.post("/api/script/scr1/fit")
    assert fitted(client, 0)[1] == pytest.approx(1.0, abs=0.002) and not takes(client)[0]["params"]["fit"]


def test_export_puts_lines_at_their_times(client):
    doc = make(client, 2)
    save(client, doc)
    finish(client, start(client))
    items = [{"id": g["id"], "name": f"{i}", "who": "Anna", "text": "x", "start": s} for i, (g, s) in enumerate(zip(takes(client), (3.0, 0.5)))]
    r = client.post("/api/script/export", json={"items": items, "name": "Film", "whole": True, "timed": True, "options": {"format": "wav"}}).json()
    data, sr = sf.read(Path(r["folder"]) / "Film.wav")
    loud = lambda t: abs(data[int(t * sr):int((t + 0.1) * sr)]).max() > 0.1  # noqa: E731
    assert len(data) / sr == pytest.approx(4.0, abs=0.01) and [loud(t) for t in (0.2, 0.8, 2.0, 3.2)] == [False, True, False, True]
    assert (Path(r["folder"]) / "Script.csv").read_text("utf-8-sig").splitlines()[0].endswith("Start")


def test_excel_times():
    m = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    cell = lambda ref, v, s=0: f'<c r="{ref}" s="{s}"><v>{v}</v></c>'  # noqa: E731
    word = lambda ref, v: f'<c r="{ref}" t="inlineStr"><is><t>{v}</t></is></c>'  # noqa: E731
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook {m} xmlns:r="r"><sheets><sheet name="A" r:id="a"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<R><Relationship Id="a" Target="worksheets/sheet1.xml"/></R>')
        z.writestr("xl/styles.xml", f'<styleSheet {m}><numFmts><numFmt numFmtId="170" formatCode="mm:ss.0"/><numFmt numFmtId="171" formatCode="yyyy-mm-dd"/></numFmts>'
                                    '<cellXfs><xf numFmtId="0"/><xf numFmtId="21"/><xf numFmtId="170"/><xf numFmtId="171"/></cellXfs></styleSheet>')
        z.writestr("xl/worksheets/sheet1.xml", f'<worksheet {m}><sheetData><row>{word("A1", "Start")}{word("B1", "End")}{word("C1", "Line")}{word("D1", "Nr")}</row>'
                                               f'<row>{cell("A2", 62 / 86400, 1)}{cell("B2", 64.5 / 86400, 2)}{word("C2", "Hello.")}{cell("D2", 7)}</row></sheetData></worksheet>')
    x = script.parse(b.getvalue(), "a.xlsx")["lines"][0]
    assert (x["text"], x["start"], x["secs"], x["key"]) == ("Hello.", 62.0, 2.5, "7")
