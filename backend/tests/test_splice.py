import base64
from pathlib import Path

import numpy as np
import pytest
from conftest import finish, make_voice

from lavs import audio, splice, studio
from lavs.textproc import TextError

SR = 24000


def word(k, seconds=0.4):
    """A made-up word: a few harmonics that glide in their own way, so each word sounds different."""
    r, t = np.random.default_rng(k), np.arange(int(seconds * SR)) / SR
    y = sum(np.sin(2 * np.pi * (r.uniform(300, 6000) * t + r.uniform(-1500, 1500) * t * t)) for _ in range(4))
    return (y * np.hanning(len(t)) * 0.1).astype(np.float32)


def say(keys, pace=1.0):
    gap = np.zeros(int(0.06 * SR), np.float32)
    return np.concatenate([x for k in keys for x in (word(k, 0.4 * pace), gap)])[:, None], SR


def test_only_the_chosen_word_changes():
    old, new = say([1, 2, 3, 4, 5, 6, 7]), say([1, 2, 3, 99, 5, 6, 7], 1.1)
    todo = splice.plan("aaaaa bbbbb ccccc ddddd eeeee fffff ggggg", 18, 23, "zzzzz")
    assert todo["say"] == todo["text"] == "aaaaa bbbbb ccccc zzzzz eeeee fffff ggggg" and todo["before"] == "aaaaa bbbbb ccccc" and todo["after"] == "eeeee fffff ggggg"
    out, (a, b) = splice.repair(old, new, say([1, 2, 3], 1.2), say([5, 6, 7], 0.9), todo)
    i, j = int(a * SR), int(b * SR)
    assert 0.8 < a <= 1.4 and 1.8 <= b < 2.6
    assert np.array_equal(out[:i], old[0][:i]) and np.array_equal(out[j:], old[0][len(old[0]) - (len(out) - j):])
    def like(k, pace):
        w = word(k, 0.4 * pace)
        c = np.correlate(out[:, 0], w, "valid")
        return float(np.abs(c).max() / (w @ w))
    assert like(99, 1.1) > 0.9 and like(4, 1.0) < 0.5


def test_a_long_part_uses_only_the_words_nearby():
    text = "The first sentence is here only to be long and to stay out of the way. " * 3 + "Then we take the wooden boat across the lake, before the wind gets any stronger. " + "Nothing after that matters for this correction at all. " * 3
    at = text.index("wooden")
    todo = splice.plan(text, at, at + 6, "little")
    assert "little boat" in todo["say"] and len(todo["say"]) < 200 and len(todo["before"]) < 100 and len(todo["after"]) < 100
    assert 0 < todo["cut_before"] < todo["share_before"] < 1 and 0 < todo["cut_after"] < todo["share_after"] < 1
    assert todo["text"] == text.replace("wooden", "little")


def test_plan_edges():
    p = splice.plan("Hi Anna, how are you today?", 3, 7, "")
    assert not p["changed"] and p["before"] == "" and p["after"].startswith("how") and p["say"] == "Hi Anna, how are you today?"
    p = splice.plan("<whisper>Come here right now please</whisper> and sit down with me.", 14, 18, "there")
    assert p["say"].count("<whisper>") == p["say"].count("</whisper>") == 1
    for a, b in ((0, 0), (5, 3), (0, 99), (8, 9)):
        with pytest.raises(TextError):
            splice.plan("Hi Anna! ok", a, b, "x")


def test_fixing_a_word_keeps_every_take(client):
    v = make_voice(client)
    text = "We leave at seven, so please pack your bag tonight."
    for kind in ("drama3", "qwen_base"):
        j = finish(client, client.post("/api/jobs", json={"type": "tts", "payload": {"kind": kind, "voice_id": v["id"], "text": text, "seed": 5}}).json())
        gid, a = j["result"]["generations"][0], text.index("seven")
        old = client.get("/api/generations", params={"ids": gid}).json()["items"][0]
        client.calls.clear()
        r = finish(client, client.post("/api/jobs", json={"type": "segment", "payload": {"generation_id": gid, "index": 0, "seed": 9, "fix": {"start": a, "end": a + 5, "text": "eight"}}}).json())
        assert r["status"] == "completed", r
        said = [c[1] for c in client.calls if c[0] == "run"]
        assert [x["text"] for x in said] == ["We leave at", "so please pack your bag tonight.", text.replace("seven", "eight")]
        take = Path(old["segments"][0]["file"]).name
        assert (take in str(said[-1])) == (kind == "drama3") and take not in str(said[:-1])  # only the new take follows the old manner (Qwen needs 3 s of it)
        new = client.get("/api/generations", params={"ids": gid}).json()["items"][0]
        assert new["clean_text"] == new["segments"][0]["text"] == text.replace("seven", "eight") and len(new["segments"][0]["takes"]) == 2 and r["result"]["fixed"][0] >= 0
        back = client.post(f"/api/generations/{gid}/take", json={"index": 0, "take": 0}).json()
        assert back["clean_text"] == back["segments"][0]["text"] == text and back["segments"][0]["file"] == old["segments"][0]["file"]
        client.calls.clear()  # the same word again must not copy its own mistake
        finish(client, client.post("/api/jobs", json={"type": "segment", "payload": {"generation_id": gid, "index": 0, "fix": {"start": a, "end": a + 5, "text": "Seven"}}}).json())
        assert take not in str(client.calls)
    bad = finish(client, client.post("/api/jobs", json={"type": "segment", "payload": {"generation_id": gid, "index": 0, "fix": {"start": 0, "end": 0}}}).json())
    assert bad["status"] == "failed" and bad["error"] == "Choose a word first."


def test_live_sound_matches_the_finished_file(client, monkeypatch):
    v, heard = make_voice(client), []
    emit = studio.bus.emit
    monkeypatch.setattr(studio.bus, "emit", lambda kind, data: heard.append(data) if kind == "live" else emit(kind, data))
    body = {"voice_id": v["id"], "text": "One. {pause 300ms} Two. {pause 200ms} Three.", "seed": 5, "candidates": 2, "gap_ms": 50}
    for kind in ("drama3", "qwen_base"):
        for live in (True, False):
            heard.clear()
            j = finish(client, client.post("/api/jobs", json={"type": "tts", "payload": {**body, "kind": kind, "live": live}}).json())
            assert j["status"] == "completed", j
            if not live:
                assert not heard
                continue
            assert {h["job"] for h in heard} == {j["id"]} and len(heard) == 3  # the second version is not sent
            parts = [np.concatenate([np.zeros(round(h["silence"] * h["sr"]), np.int16), np.frombuffer(base64.b64decode(h["pcm"]), np.int16)]) for h in heard]
            g = client.get("/api/generations", params={"ids": ",".join(j["result"]["generations"])}).json()["items"]
            data, sr = audio.load(next(x["file"] for x in g if x["seed"] == 5))
            whole = np.concatenate(parts) / 32768
            assert sr == heard[0]["sr"] and abs(len(whole) - len(data)) <= 3 and abs(whole[:len(data)] - data[:len(whole), 0]).max() < 0.03
