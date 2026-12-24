import re
from pathlib import Path

import numpy as np
import pytest
from conftest import finish, make_voice
from test_script import make, save, start, takes

from lavs import script, subtitles

LONG = ("The train leaves at ten, so we still have a few minutes. I put the kettle on, so sit down for a while and tell me everything "
        "that happened after you left the house this morning. Nobody will hear us.")


@pytest.mark.parametrize("text", [LONG, "Yes. No. Maybe.", "Supercalifragilistic" * 6, "Szliśmy wzdłuż rzeki – długo – aż zobaczyliśmy stary młyn, a za nim światło w oknie domu.",
                                  "今日はとても天気がいいので、公園まで散歩に行きましょう。帰りにパンを買ってから、家でゆっくりお茶を飲みたいです。"])
def test_subtitles_are_short_and_lose_nothing(text):
    got = subtitles.split(text)
    assert all(len(r) <= 42 and rows.count("\n") <= 1 for _, _, rows in got for r in rows.split("\n"))
    flat = lambda t: re.sub(r"\s", "", t)  # noqa: E731
    assert flat("".join(rows for *_, rows in got)) == flat(text)
    assert [a for a, _, _ in got][1:] == [b for _, b, _ in got][:-1]


def test_sentences_stay_together():
    rows = [r.replace("\n", " ") for *_, r in subtitles.split(LONG)]
    assert rows[0] == "The train leaves at ten, so we still have a few minutes." and rows[-1] == "Nobody will hear us."


def speech(text, sr=16000, pace=lambda i: 0.07):
    """Noise in place of a voice: one burst per word, with pauses where the punctuation is. Returns the sound and the start of each word."""
    rng, out, at, t = np.random.default_rng(1), [np.zeros(int(.3 * sr))], [], .3
    for i, w in enumerate(text.split()):
        n = pace(i) * (len(w) + 1)
        at.append(t)
        gap = .45 if w[-1] in ".?!" else .2 if w[-1] in ",;" else .02
        out += [rng.normal(0, .1, int(n * sr)), np.zeros(int(gap * sr))]
        t += int(n * sr) / sr + int(gap * sr) / sr
    return np.concatenate(out).astype(np.float32)[:, None], sr, at


def test_subtitles_follow_the_pauses():
    # The pace changes a lot on the way, so counting letters alone would miss.
    x, sr, at = speech(LONG, pace=lambda i: .05 if i < 14 else .09)
    got = subtitles.cues([{"text": LONG, "start": 0, "end": len(x) / sr, "who": ""}], x, sr)
    first = [a for a, _, _ in subtitles.split(LONG)]
    assert len(got) == len(first) and max(abs(c["start"] - at[i]) for c, i in zip(got, first)) < .25
    assert all(a["end"] <= b["start"] + .001 for a, b in zip(got, got[1:]))
    assert abs(got[-1]["start"] - at[first[-1]]) < .05


def test_a_scene_in_one_piece():
    x, sr, at = speech("Who is there? Only me. Come in then.")
    g = {"kind": "dialogue", "voice_name": "Ala, Bob", "clean_text": "Ala: Who is there?\nBob: [softly] Only me.\nAla: Come in then.", "segments": []}
    got = subtitles.cues(subtitles.parts(g, len(x) / sr), x, sr)
    assert [c["text"] for c in got] == ["Who is there?", "Only me.", "Come in then."]  # nobody says the names
    assert max(abs(c["start"] - at[i]) for c, i in zip(got, (0, 3, 5))) < .06


def test_a_recording_without_words_gets_no_file(tmp_path):
    x = np.zeros((16000, 1), np.float32)
    assert subtitles.save(tmp_path / "a.srt", subtitles.cues([{"text": "", "start": 0, "end": 1, "who": ""}], x, 16000)) == [] and not (tmp_path / "a.srt").exists()


def read(path):
    return [(x["who"], x["text"], x["start"]) for x in script.parse(Path(path).read_bytes(), "a.srt")["lines"]]


def test_recordings_are_saved_with_subtitles(client):
    v = make_voice(client)
    assert client.put("/api/lexicon", json={"word": "Nguyen", "replacement": "Win"}).status_code == 200
    j = finish(client, client.post("/api/jobs", json={"type": "tts", "payload": {"kind": "drama3", "voice_id": v["id"], "text": "[laugh] Hello Nguyen. {pause 1s} Come in."}}).json())
    assert "Win" in client.calls[-1][1]["text"] or "Win" in client.calls[-2][1]["text"]  # respelled for the model only
    r = client.post("/api/export", json={"generation_ids": j["result"]["generations"], "name": "Mine", "options": {"format": "mp3"}, "subtitles": True}).json()
    assert [Path(f if isinstance(f, str) else f["file"]).name for f in r["files"]] == ["Mine.mp3", "Mine.srt"]
    got = read(r["files"][1])
    assert [x[1] for x in got] == ["Hello Nguyen.", "Come in."] and got[0][2] < .1 and got[1][2] >= 2
    assert len(client.post("/api/export", json={"generation_ids": j["result"]["generations"], "options": {}}).json()["files"]) == 1


def test_a_script_is_saved_with_subtitles(client):
    doc = make(client, 2)
    save(client, doc)
    finish(client, start(client))
    items = [{"id": g["id"], "name": str(i), "who": w, "text": "x", "start": t} for i, (g, w, t) in enumerate(zip(takes(client), ("Anna", "Bob"), (5.0, 1.0)))]
    send = lambda **k: client.post("/api/script/export", json={"items": items, "name": "Film", "options": {"format": "wav"}, **k}).json()  # noqa: E731
    r = send(whole=True, timed=True, subtitles="names")
    assert [(w, t, round(s, 1)) for w, t, s in read(Path(r["folder"]) / "Film.srt")] == [("Bob", "Line number 1.", 1.0), ("Anna", "Line number 0.", 5.0)]
    r = send(whole=True, gap_ms=500, subtitles="text")
    assert [(w, t, round(s, 1)) for w, t, s in read(Path(r["folder"]) / "Film.srt")] == [("", "Line number 0.", 0.0), ("", "Line number 1.", 1.5)]
    assert not (Path(send(whole=True)["folder"]) / "Film.srt").exists()
