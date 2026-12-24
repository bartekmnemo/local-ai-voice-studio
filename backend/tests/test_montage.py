import shutil
import wave
from pathlib import Path

import numpy as np
import pytest

from lavs import audio, montage

from conftest import finish, make_voice, tone, upload
from test_book import make, save_book, start


@pytest.fixture(scope="module", autouse=True)
def tools():
    audio.Tools.ffmpeg, audio.Tools.rubberband = shutil.which("ffmpeg"), True


def clip(id_, src, at, a=0.0, b=1.0, track="t1", **k):
    return {"id": id_, "track": track, "src": str(src), "ops": [], "at": at, "a": a, "b": b, "gain": 0, **k}


def heard(doc, tmp, **k):
    return audio.load(montage.mix(doc, tmp, **k))


def loud(d, sr, a, b):
    return float(np.sqrt((d[round(a * sr):round(b * sr)] ** 2).mean()))


@pytest.fixture
def flat(tmp_path):
    f = tmp_path / "flat.wav"
    audio.save(f, np.full((24000 * 4, 1), .2, np.float32), 24000, "FLOAT")
    return f


def test_clips_are_cut_placed_and_mixed(tmp_path, flat):
    doc = {"tracks": [{"id": "t1"}, {"id": "t2", "gain": -6.0206}], "clips": [clip("a", flat, .5, 1, 2), clip("b", flat, 1, 0, 2, "t2")]}
    d, sr = heard(doc, tmp_path)
    assert sr == 24000 and len(d) == 3 * sr
    assert loud(d, sr, 0, .49) == 0 and abs(loud(d, sr, .6, .9) - .2) < .001 and abs(loud(d, sr, 1.1, 1.4) - .3) < .001 and abs(loud(d, sr, 1.6, 2.9) - .1) < .001
    d, _ = heard(doc, tmp_path, start=1, end=2)
    assert len(d) == sr and abs(loud(d, sr, .6, .9) - .1) < .001
    doc["tracks"][1]["mute"] = True
    assert len(heard(doc, tmp_path)[0]) == 1.5 * sr
    doc["tracks"][1] = {"id": "t2", "solo": True}
    assert loud(*heard(doc, tmp_path), .6, .9) == 0


def test_overlapping_clips_blend_and_fades_do_not_click(tmp_path, flat):
    a, b = clip("a", flat, 0, 0, 2), clip("b", flat, 1, 0, 2, fout=.5)
    assert montage.fades([a, b]) == {"a": (0, 1), "b": (1, .5)}
    d, sr = heard({"tracks": [{"id": "t1"}], "clips": [b, a]}, tmp_path)
    assert abs(d[round(1.5 * sr), 0] - .2 * 2 ** .5) < .001  # equal power in the middle
    assert abs(d[0, 0]) < .001 and abs(d[-1, 0]) < .001 and np.abs(np.diff(d[:, 0])).max() < .01


def test_a_long_timeline_is_the_same_across_blocks(tmp_path, monkeypatch):
    f = tmp_path / "t.wav"
    audio.save(f, tone(20), 24000, "FLOAT")
    doc = {"tracks": [{"id": "t1"}, {"id": "t2"}], "clips": [clip("a", f, 0, 0, 20), clip("b", f, 7.3, 2, 19, "t2", fin=6, fout=8)]}
    one = heard(doc, tmp_path / "one")[0]
    monkeypatch.setattr(montage, "BLOCK", 3)
    assert np.allclose(one, heard(doc, tmp_path / "two")[0], atol=1e-6)


def test_rates_and_channels_are_joined_and_loud_places_are_held(tmp_path, flat):
    f = tmp_path / "music.wav"
    audio.save(f, np.repeat(tone(3, 48000, amp=.95), 2, axis=1), 48000)
    d, sr = heard({"tracks": [{"id": "t1"}, {"id": "t2"}], "clips": [clip("a", flat, 0, 0, 3, gain=12), clip("m", f, 0, 0, 3, "t2")]}, tmp_path)
    assert sr == 48000 and d.shape[1] == 2 and abs(len(d) / sr - 3) < .01 and np.abs(d).max() < .985


def test_effects(tmp_path):
    f = tmp_path / "t.wav"
    audio.save(f, tone(3), 24000)
    level = audio.loudness(*audio.load(f))["lufs"]
    for op, dur in (({"op": "lowpass", "hz": 3000}, 3), ({"op": "bass", "db": 6}, 3), ({"op": "treble", "db": -6}, 3), ({"op": "deess"}, 3), ({"op": "compress", "amount": 5}, 3), ({"op": "phone"}, 3), ({"op": "reverse"}, 3),
                    ({"op": "echo", "seconds": .3, "amount": .4}, 4.5), ({"op": "reverb", "seconds": 1.5, "amount": .4}, 4.5)):
        [m] = montage.prepare([{"src": str(f), "ops": [op]}], tmp_path)
        d, sr = audio.load(Path(m["file"]))
        assert abs(m["dur"] - dur) < .05 and np.isfinite(d).all(), op
        now = audio.loudness(d, sr)["lufs"]
        assert now is not None and abs(now - level) < 12, (op, level, now)
    a, b = (montage.prepare([{"src": str(f), "ops": [{"op": "reverb", "seconds": 1.5, "amount": x}]}], tmp_path)[0]["file"] for x in (.1, .9))
    assert loud(*audio.load(Path(b)), 3.1, 3.6) > 3 * loud(*audio.load(Path(a)), 3.1, 3.6) > 0


def test_new_recordings_reach_an_edit(tmp_path, flat):
    def part(line, g, dur=1.0, who="Anna"):
        return {"file": str(flat), "dur": dur, "who": who, "text": line, "line": line, "g": g, "pause": .5}
    doc = montage.lay([part("a", "1"), part("b", "2", who="Tom"), part("c", "3"), part("d", "4")], "x")
    assert [c["at"] for c in doc["clips"]] == [.5, 2, 3.5, 5] and [t["name"] for t in doc["tracks"]] == ["Anna", "Tom"]
    doc["clips"] = [c for c in doc["clips"] if c["line"] != "a"]  # deleted by hand
    assert montage.sync(doc, [part("a", "1"), part("b", "2"), part("c", "3"), part("d", "4")]) == {"changed": 0, "added": 0, "removed": 0}
    got = montage.sync(doc, [part("a", "1"), part("b", "9", 2), part("new", "5"), part("d", "4")])
    assert got == {"changed": 1, "added": 1, "removed": 1}
    at = {c["line"]: (c["at"], c["b"]) for c in doc["clips"]}
    assert at["b"] == (2, 2) and at["new"] == (4.5, 1) and "a" not in at and "c" not in at
    assert at["d"][0] == 6  # one second later for the longer passage, 1.5 later for the new one, 1.5 earlier without “c”


def test_a_split_passage_and_its_effects_after_recording_again(flat):
    p = {"file": str(flat), "dur": 2.0, "who": "", "text": "x", "line": "a", "g": "1", "pause": 0}
    doc = montage.lay([p, {**p, "line": "b", "g": "2"}], "x")
    c = doc["clips"][0]
    c.update(b=.5, ops=[{"op": "trim", "start": 0, "end": 1}, {"op": "stretch", "ratio": 2}])
    doc["clips"].append({**c, "id": "z", "at": 1, "a": .5, "b": 1})
    montage.sync(doc, [{**p, "g": "3", "dur": 3.0}, {**p, "line": "b", "g": "2"}])
    assert [(x["line"], x["at"], x["b"]) for x in doc["clips"]] == [("a", 0, 1.5), ("b", 2, 2)] and [o["op"] for o in doc["clips"][0]["ops"]] == ["stretch"]


def test_what_follows_a_passage_with_an_echo_keeps_its_place(flat):
    p = {"file": str(flat), "dur": 2.0, "who": "", "text": "x", "line": "a", "g": "1", "pause": 0}
    doc = montage.lay([p, {**p, "line": "b", "g": "2", "pause": .5}, {**p, "line": "c", "g": "3", "pause": .5}], "x")
    doc["clips"][0].update(b=3, tail=1, ops=[{"op": "reverb", "seconds": 1, "amount": .3}])
    montage.sync(doc, [{**p, "g": "9", "dur": 1.5}, {**p, "line": "b", "g": "2"}, {**p, "line": "c", "g": "3"}])
    assert [(x["at"], x["b"]) for x in doc["clips"]] == [(0, 2.5), (2, 2), (4.5, 2)]


def test_a_chapter_is_edited_and_exported(client, tmp_path):
    make(client)
    start(client)
    origin = {"kind": "book", "id": "book1", "chapter": "c1"}
    r = client.post("/api/montage/open", json={"origin": origin}).json()
    doc = r["doc"]
    assert r["id"] == "m-book1-c1" and len(doc["clips"]) == 4 and all(c["file"] and abs(c["dur"] - 1) < .01 for c in doc["clips"]), r
    doc["clips"] = doc["clips"][:2]
    assert client.put(f"/api/documents/{r['id']}", json={"kind": "montage", "name": "One", "data": doc}).status_code == 200
    again = client.post("/api/montage/open", json={"id": r["id"]}).json()
    assert again["saved"] and len(again["doc"]["clips"]) == 2 and again["changes"] == {"changed": 0, "added": 0, "removed": 0}
    files = save_book(client, folder=str(tmp_path), options={"format": "wav"})
    secs = [audio.ffprobe(f)["duration"] for f in files]
    assert abs(secs[0] - (.5 + 1 + 1.3 + 1 + 1.5)) < .05 and abs(secs[1] - 8.5) < .7, secs
    start(client, lines=["c10"], again=True)  # recorded again after the edit
    assert client.post("/api/montage/open", json={"id": r["id"]}).json()["changes"]["changed"] == 1
    assert client.delete("/api/documents/book1?recordings=true").status_code == 200
    assert client.post("/api/montage/open", json={"id": r["id"]}).status_code >= 400


def test_sounds_from_the_disk_and_saving(client, tmp_path):
    v = make_voice(client)
    finish(client, client.post("/api/jobs", json={"type": "tts", "payload": {"kind": "drama3", "voice_id": v["id"], "text": "Edit me."}}).json())
    g = client.get("/api/generations").json()["items"][0]
    r = client.post("/api/montage/open", json={"origin": {"kind": "gen", "id": g["id"]}}).json()
    up = upload(client, "door.wav")
    m = client.post("/api/montage/import", json={"upload": up["path"]}).json()
    assert Path(m["file"]).parent.name == "editor" and not Path(up["path"]).exists()
    doc = r["doc"]
    doc["clips"].append(clip("s", m["file"], 5, 0, 1))
    raw = client.get("/api/montage/piece", params={"path": m["file"], "start": .5, "seconds": .25})
    assert raw.headers["x-rate"] == "24000" and len(raw.content) == 24000 // 4 * 2
    assert client.post("/api/montage/level", json={"clips": [{"file": m["file"], "a": 0, "b": 1}]}).json()[0]["lufs"] < 0
    e = client.post("/api/montage/mix", json={"id": r["id"], "doc": doc, "keep": True, "name": "Both"}).json()
    assert abs(e["duration"] - 6) < .01 and e["voice_name"] == "Both" and "Edit me." in e["clean_text"]
    with wave.open(e["file"]) as w:
        assert w.getsampwidth() == 3
    part = client.post("/api/montage/mix", json={"doc": doc, "start": 5, "end": 5.5}).json()["path"]
    assert abs(audio.ffprobe(Path(part))["duration"] - .5) < .01
    outside = tmp_path.parent / "secret.wav"
    audio.save(outside, tone(1), 24000)
    bad = {**doc, "clips": [clip("x", outside, 0)]}
    assert client.post("/api/montage/mix", json={"doc": bad}).status_code == 403
    assert client.put("/api/documents/edit-1", json={"kind": "montage", "name": "x", "data": bad}).status_code == 403
    assert client.put("/api/documents/edit-1", json={"kind": "montage", "name": "x", "data": doc}).status_code == 200
    assert client.delete("/api/documents/edit-1").status_code == 200 and not Path(m["file"]).exists() and Path(g["file"]).exists()


def test_a_dialogue_and_a_timed_script_open_line_by_line(client):
    a, b = make_voice(client, "Anna"), make_voice(client, "Tom")
    finish(client, client.post("/api/jobs", json={"type": "dialogue", "payload": {"kind": "drama3", "method": "lines", "gap_ms": 500, "name": "Talk", "lines": [
        {"id": "1", "voice_id": a["id"], "text": "Hello."}, {"id": "2", "voice_id": b["id"], "text": "Hi there."}, {"id": "3", "voice_id": a["id"], "text": "Bye."}]}}).json())
    g = client.get("/api/generations").json()["items"][0]
    assert g["kind"] == "dialogue", g
    doc = client.post("/api/montage/open", json={"origin": {"kind": "gen", "id": g["id"]}}).json()["doc"]
    assert [t["name"] for t in doc["tracks"]] == ["Anna", "Tom"] and [c["track"] for c in doc["clips"]] == ["t1", "t2", "t1"] and len({c["src"] for c in doc["clips"]}) == 1
    whole = audio.ffprobe(Path(client.post("/api/montage/mix", json={"doc": doc}).json()["path"]))["duration"]
    assert abs(whole - g["duration"]) < .05
    lines = [{"id": f"l{i}", "key": "", "who": w, "scene": "", "text": f"Line {i}.", "start": s} for i, (w, s) in enumerate((("Anna", 1.0), ("Tom", 7.5)))]
    client.put("/api/documents/film", json={"kind": "scenario", "name": "Film", "data": {"kind": "drama3", "gap_ms": 400, "fit": "off", "cast": [{"name": "Anna", "voice_id": a["id"]}, {"name": "Tom", "voice_id": b["id"]}], "lines": lines}})
    finish(client, client.post("/api/jobs", json={"type": "script", "payload": {"script_id": "film"}}).json())
    doc = client.post("/api/montage/open", json={"origin": {"kind": "script", "id": "film", "name": "Film"}}).json()["doc"]
    assert [c["at"] for c in doc["clips"]] == [1, 7.5] and doc["name"] == "Film"
