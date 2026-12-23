import hashlib
import http.server
import io
import json
import re
import shutil
import struct
import threading
import time
import zipfile
from pathlib import Path

import pytest
from conftest import finish, make_voice, tone, upload, wav_bytes
from fastapi.testclient import TestClient

from lavs import api, audio, catalog, downloads, engine, system


def test_requests_without_the_token_are_refused(client):
    app = client.app
    with_no = TestClient(app, base_url="http://127.0.0.1:9")
    assert with_no.get("/api/bootstrap").status_code == 403
    assert client.get("/api/bootstrap", headers={"host": "evil.example"}).status_code == 403
    assert client.post("/api/queue", json={}, headers={"origin": "http://evil.example"}).status_code == 403
    assert with_no.get("/auth?t=wrong").status_code == 403
    r = with_no.get(f"/auth?t={'test-token'}", follow_redirects=False)
    assert r.status_code == 303 and "HttpOnly" in r.headers["set-cookie"]


def test_files_outside_the_studio_are_not_served(client):
    for p in (r"C:\Windows\win.ini", str(client.studio.cfg.root / "voices" / ".." / "studio.db"), str(client.studio.db.file)):
        assert client.get("/api/media", params={"path": p}).status_code == 403


def test_library_starts_empty(client):
    assert client.get("/api/voices").json() == [] and client.get("/api/projects").json() == []
    assert client.get("/api/generations").json()["total"] == 0


def test_design_then_save_then_speak(client):
    j = finish(client, client.post("/api/jobs", json={"type": "design", "payload": {"text": "Hello there.", "description": "Low and warm.", "performance": "Calm.", "candidates": 3, "seed": 10}}).json())
    assert j["status"] == "completed", j
    g = client.get("/api/generations", params={"ids": ",".join(j["result"]["generations"])}).json()["items"]
    assert sorted(x["seed"] for x in g) == [10, 11, 12]
    v = client.post("/api/voices", json={"name": "Anchor", "type": "designed", "description": "Low and warm.", "source": {"generation_id": g[0]["id"]}}).json()
    assert v["refs"][0]["transcript"] == "Hello there." and v["refs"][0]["is_master"]
    for kind in ("qwen_base", "drama3"):
        j = finish(client, client.post("/api/jobs", json={"type": "tts", "payload": {"kind": kind, "voice_id": v["id"], "text": "One. {pause 300ms} Two.", "seed": 5, "gap_ms": 0}}).json())
        assert j["status"] == "completed", j
        out = client.get("/api/generations", params={"ids": j["result"]["generations"][0]}).json()["items"][0]
        assert abs(out["duration"] - 2.3) < 0.02 and [s["seed"] for s in out["segments"]] == [5, 5]
    r = finish(client, client.post("/api/jobs", json={"type": "segment", "payload": {"generation_id": out["id"], "index": 1, "seed": 77}}).json())
    assert r["status"] == "completed", r
    new = client.get("/api/generations", params={"ids": out["id"]}).json()["items"][0]
    assert new["segments"][0]["file"] == out["segments"][0]["file"] and new["segments"][1]["seed"] == 77 and len(new["segments"][1]["takes"]) == 2
    back = client.post(f"/api/generations/{out['id']}/take", json={"index": 1, "take": 0}).json()
    assert back["segments"][1]["seed"] == 5 and Path(out["file"]).exists()


def test_speakers_are_never_mixed(client):
    a, b = make_voice(client, "A"), make_voice(client, "B")
    j = finish(client, client.post("/api/jobs", json={"type": "tts", "payload": {"kind": "qwen_base", "voice_id": a["id"], "text": "Hi."}}).json())
    r = client.post(f"/api/voices/{b['id']}/refs", json={"generation_id": j["result"]["generations"][0]})
    assert r.status_code == 400 and "never mixed" in r.json()["detail"]


def test_dialogue_timing_stems_and_grouped_loading(client, tmp_path):
    a, b = make_voice(client, "Ala"), make_voice(client, "Bob")
    lines = [{"id": "1", "voice_id": a["id"], "text": "First.", "pause_after": 500}, {"id": "2", "voice_id": b["id"], "text": "Second.", "kind": "qwen_base"}, {"id": "3", "voice_id": a["id"], "text": "Third."}]
    client.calls.clear()
    j = finish(client, client.post("/api/jobs", json={"type": "dialogue", "payload": {"lines": lines, "kind": "drama3", "gap_ms": 100}}).json())
    assert j["status"] == "completed", j
    kinds = [c[1] for c in client.calls if c[0] == "load"]
    assert kinds == sorted(kinds)  # each engine is loaded once, not once per line
    g = client.get("/api/generations", params={"ids": j["result"]["generations"][0]}).json()["items"][0]
    assert [round(s["start"], 1) for s in g["segments"]] == [0, 1.6, 2.7]
    x = client.post(f"/api/generations/{g['id']}/export-dialogue", json={"folder": str(tmp_path / "out"), "options": {"format": "flac"}}).json()
    d = Path(x["folder"])
    assert {p.name for p in d.rglob("*") if p.is_file()} >= {"Full dialogue.flac", "Subtitles.srt", "Timing.json", "Transcript.txt", "Ala.flac", "Bob.flac", "002 Bob.flac"}
    assert "00:00:01,600 --> 00:00:02,600" in (d / "Subtitles.srt").read_text("utf-8")
    full, stems = audio.load(d / "Full dialogue.flac")[0], [audio.load(p)[0] for p in (d / "Stems").iterdir()]
    assert abs(sum(stems) - full).max() < 0.01


def test_native_scene_request(client):
    a, b = make_voice(client, "Ala"), make_voice(client, "Bob")
    lines = [{"voice_id": x, "text": t} for x, t in ((a["id"], "[calm] Hi."), (b["id"], "Hello."), (a["id"], "Bye."))]
    client.calls.clear()
    j = finish(client, client.post("/api/jobs", json={"type": "dialogue", "payload": {"lines": lines, "method": "native"}}).json())
    assert j["status"] == "completed", j
    req = next(c[1] for c in client.calls if c[0] == "run")
    assert req["text"] == "<|speaker:0|>[calm] Hi.<|speaker:1|>Hello.<|speaker:0|>Bye."
    assert [r["text"][:13] for r in json.loads(req["options"]["multi_reference_cond"])] == ["<|speaker:0|>", "<|speaker:1|>"]


def test_cancel_failure_and_reduced_memory_retry(client, monkeypatch):
    v = make_voice(client)
    ask = lambda text: client.post("/api/jobs", json={"type": "tts", "payload": {"kind": "drama3", "voice_id": v["id"], "text": text}}).json()
    bad = finish(client, ask("OOM please."))
    assert bad["status"] == "failed" and bad["error_kind"] == "oom"
    client.calls.clear()
    finish(client, client.post(f"/api/jobs/{bad['id']}/retry", json={"reduced": True}).json())
    assert ("load", "drama3", True) in client.calls
    monkeypatch.setattr(engine, "TEST_DELAY", 5, raising=False)
    slow = ask("Slow one.")
    time.sleep(0.4)
    client.post(f"/api/jobs/{slow['id']}/cancel")
    assert finish(client, slow, 3)["status"] == "cancelled"
    monkeypatch.setattr(engine, "TEST_DELAY", 0, raising=False)
    assert finish(client, ask("Works again."))["status"] == "completed"


def test_paused_batch_and_priority(client):
    v = make_voice(client)
    client.post("/api/queue", json={"paused": True})
    r = client.post("/api/jobs/parse", files={"file": ("t.csv", "text;voice;seed\nCześć;Voice A;3\nBrak;Nobody;\n".encode("utf-8-sig"))}).json()["tasks"]
    assert r[0]["voice_id"] == v["id"] and r[0]["seed"] == 3 and r[1]["voice_id"] is None
    made = client.post("/api/jobs/batch", json={"jobs": [{"type": "tts", "payload": {"kind": "drama3", "voice_id": v["id"], "text": t}} for t in ("a", "b", "")]}).json()
    assert len(made["created"]) == 2 and made["errors"][0]["index"] == 2
    direct = client.post("/api/jobs", json={"type": "tts", "payload": {"kind": "drama3", "voice_id": v["id"], "text": "now"}}).json()
    assert finish(client, direct)["status"] == "completed"
    assert {client.studio.job(i)["status"] for i in made["created"]} == {"pending"}
    client.post("/api/jobs/order", json={"ids": made["created"][::-1]})
    client.post("/api/queue", json={"paused": False})
    a, b = (finish(client, {"id": i}) for i in made["created"])
    assert b["finished"] <= a["started"]


def test_voice_pack_round_trip_and_unsafe_packs(client):
    v = make_voice(client, "Łucja", "Zdanie po polsku.")
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 64
    client.post(f"/api/voices/{v['id']}/avatar", files={"file": ("a.png", png)})
    client.patch(f"/api/voices/{v['id']}", json={"tags": ["x"], "presets": [{"name": "Soft", "text": "[soft]"}]})
    pack = client.post(f"/api/voices/{v['id']}/pack", json={}).json()["file"]
    client.delete(f"/api/voices/{v['id']}")
    n = client.post("/api/voices/import", json={"upload": upload(client, "p.zip", Path(pack).read_bytes(), "pack")["path"]}).json()
    assert n["name"] == "Łucja" and n["id"] != v["id"] and n["refs"][0]["transcript"] == "Zdanie po polsku." and n["refs"][0]["is_master"] and n["tags"] == ["x"]
    assert client.get(f"/api/voices/{n['id']}/avatar").content == png
    evil = io.BytesIO()
    with zipfile.ZipFile(evil, "w") as z:
        z.writestr("../../evil.txt", "x")
    r = client.post("/api/voices/import", json={"upload": upload(client, "e.zip", evil.getvalue(), "pack")["path"]})
    assert r.status_code == 400 and not list(client.studio.cfg.root.rglob("evil.txt")) and len(client.get("/api/voices").json()) == 1


def test_versions_and_master_reference(client):
    v = make_voice(client)
    client.patch(f"/api/voices/{v['id']}", json={"name": "New"})
    ver = client.get(f"/api/voices/{v['id']}/versions").json()
    assert client.post(f"/api/voices/{v['id']}/versions/{ver[0]['id']}/restore").json()["name"] == "Voice A"
    r2 = client.post(f"/api/voices/{v['id']}/refs", json={"upload": upload(client)["path"], "transcript": "two"}).json()
    client.patch(f"/api/refs/{r2['id']}", json={"is_master": True})
    assert client.studio.conditioning(v["id"])[0]["id"] == r2["id"]
    client.delete(f"/api/refs/{r2['id']}")
    assert client.studio.conditioning(v["id"])[0]["id"] == v["refs"][0]["id"]


def test_backup_restore_and_move(client, tmp_path):
    v = make_voice(client)
    b = client.post("/api/backups", json={}).json()
    client.delete(f"/api/voices/{v['id']}")
    r = client.post("/api/backups/restore", json={"path": b["path"]})
    assert r.status_code == 200, r.text
    assert client.get("/api/voices").json()[0]["id"] == v["id"]
    s = client.studio = api.S.studio
    assert s.ref_path(s.voice(v["id"])["refs"][0]).exists()
    j = finish(client, client.post("/api/jobs", json={"type": "tts", "payload": {"kind": "drama3", "voice_id": v["id"], "text": "a. {pause 1s} b."}}).json())
    m = client.post("/api/storage/move", json={"category": "projects", "target": str(tmp_path / "Nowe miejsce ę")})
    assert m.status_code == 200, m.text
    g = client.get("/api/generations").json()["items"][0]
    assert str(tmp_path / "Nowe miejsce ę") in g["file"] and Path(g["segments"][0]["file"]).is_relative_to(tmp_path / "Nowe miejsce ę") and not g["missing"]
    assert Path(m.json()["old"]).exists()
    assert client.post("/api/storage/move", json={"category": "voices", "target": str(s.cfg.dir("voices") / "x")}).status_code == 400


def gguf(path, family, cfg):
    s = lambda b: struct.pack("<Q", len(b)) + b
    blob = json.dumps(cfg).encode()
    kv = [(b"general.architecture", 8, s(b"audiocpp")), (b"audiocpp.model_spec.family", 8, s(family.encode())), (b"audiocpp.embedded_files.names", 9, struct.pack("<IQ", 8, 1) + s(b"config.json")),
          (b"audiocpp.embedded_files.offsets", 9, struct.pack("<IQQ", 10, 1, 0)), (b"audiocpp.embedded_files.data", 9, struct.pack("<IQ", 0, len(blob)) + blob)]
    path.write_bytes(b"GGUF" + struct.pack("<IQQ", 3, 1, len(kv)) + b"".join(s(k) + struct.pack("<I", t) + v for k, t, v in kv))


def test_models_are_identified_by_content_not_name(tmp_path):
    gguf(tmp_path / "whatever.gguf", "qwen3_tts", {"tts_model_type": "voice_design"})
    assert system.inspect_gguf(tmp_path / "whatever.gguf")["component"] == "qwen_design"
    name = "qwen3-tts-12hz-1.7b-base-q8_0_v2.gguf"
    gguf(tmp_path / name, "qwen3_tts", {"tts_model_type": "base"})
    assert system.inspect_gguf(tmp_path / name)["status"] == "partial"
    (tmp_path / "drama-3-backbone-8bit-experts-Q2_K.gguf").write_bytes(b"GGUF\x03")
    assert system.inspect_gguf(tmp_path / "drama-3-backbone-8bit-experts-Q2_K.gguf")["status"] == "partial"
    (tmp_path / "other.gguf").write_bytes(b"nope")
    assert system.inspect_gguf(tmp_path / "other.gguf") is None
    d = tmp_path / "Qwen3-TTS-12Hz-1.7B-Base"
    d.mkdir()
    (d / "config.json").write_text('{"tts_model_type": "base"}')
    assert system.inspect_checkpoint(d)["status"] == "partial"


BLOB = bytes(range(256)) * 40000


class Handler(http.server.BaseHTTPRequestHandler):
    ranges: list = []
    slow = 0.0

    def do_GET(self):
        m = re.match(r"bytes=(\d+)-", self.headers.get("Range", ""))
        start = int(m.group(1)) if m else 0
        Handler.ranges.append(start)
        self.send_response(206 if m else 200)
        self.send_header("Content-Length", str(len(BLOB) - start))
        self.end_headers()
        for i in range(start, len(BLOB), 1 << 20):
            try:
                self.wfile.write(BLOB[i:i + (1 << 20)])
            except OSError:
                return
            time.sleep(Handler.slow)

    def log_message(self, *a):
        pass


@pytest.fixture
def server(monkeypatch):
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    Handler.ranges, Handler.slow = [], 0.0

    def comp(sha):
        c = {"id": "t", "group": "tool", "label": "T", "files": [{"name": "f.bin", "size": len(BLOB), "sha256": sha, "url": f"http://127.0.0.1:{s.server_port}/f"}]}
        monkeypatch.setitem(catalog.BY_ID, "t", c)
    yield comp
    s.shutdown()


def wait(d, id_, *states):
    for _ in range(400):
        if d.items[id_]["status"] in states:
            return d.items[id_]
        time.sleep(0.02)
    raise AssertionError(d.items[id_])


def test_download_pause_resume_and_checksum(server, tmp_path):
    server(hashlib.sha256(BLOB).hexdigest())
    done = []
    d = downloads.Downloads(lambda *a: None, lambda c, f: done.append(f))
    Handler.slow = 0.15
    i = d.start("t", tmp_path)["id"]
    time.sleep(0.4)
    d.control(i, "pause")
    wait(d, i, "paused")
    have = (tmp_path / "f.bin.part").stat().st_size
    assert 0 < have < len(BLOB)
    Handler.slow = 0
    i = d.control(i, "resume")["id"]
    wait(d, i, "completed")
    assert Handler.ranges[-1] == have and (tmp_path / "f.bin").read_bytes() == BLOB and done
    server("0" * 64)
    other = tmp_path / "b"
    i = d.start("t", other)["id"]
    assert "checksum" in wait(d, i, "failed")["error"] and not list(other.iterdir())


def test_download_never_overwrites_a_different_file(server, tmp_path):
    server(hashlib.sha256(BLOB).hexdigest())
    (tmp_path / "f.bin").write_bytes(b"mine")
    d = downloads.Downloads(lambda *a: None, lambda *a: None)
    i = d.start("t", tmp_path)["id"]
    assert "untouched" in wait(d, i, "failed")["error"] and (tmp_path / "f.bin").read_bytes() == b"mine"


def test_download_needs_consent(client):
    r = client.post("/api/downloads", json={"component": "ffmpeg", "folder": str(client.studio.cfg.root / "x")})
    assert r.status_code == 400 and "confirmation" in r.json()["detail"]


def test_interrupted_jobs_are_reported_after_a_restart(client):
    s = client.studio
    s.db.insert("jobs", {"id": "dead", "type": "tts", "payload": {}, "status": "generating", "position": 1, "created": 0})
    s.close()
    api.S.studio = None
    api.open_studio()
    client.studio = api.S.studio
    assert api.S.studio.job("dead")["error_kind"] == "interrupted"


def test_editor_and_export_endpoints(client):
    v = make_voice(client)
    j = finish(client, client.post("/api/jobs", json={"type": "tts", "payload": {"kind": "drama3", "voice_id": v["id"], "text": "Edit me."}}).json())
    g = client.get("/api/generations").json()["items"][0]
    r = client.post("/api/edit/render", json={"source": g["file"], "ops": [{"op": "trim", "start": 0, "end": 0.5}]}).json()
    assert abs(r["duration"] - 0.5) < 0.01
    e = client.post("/api/edit/save", json={"source": g["file"], "generation_id": g["id"], "ops": [{"op": "gain", "db": -3}]}).json()
    assert e["kind"] == "edit" and Path(g["file"]).exists()
    f = client.post("/api/export", json={"generation_ids": [g["id"], e["id"]], "options": {"format": "opus", "channels": 1, "template": "{voice}-{seed}-{index}"}}).json()["files"]
    assert len(f) == 2 and f[0]["codec"] == "opus" and Path(f[0]["file"]).name.startswith("Voice A-")
    assert client.get("/api/diagnostics").status_code == 200 and client.get("/api/storage").status_code == 200


def test_cancel_keeps_other_partial_downloads(tmp_path):
    from lavs.downloads import Downloads
    d = Downloads(lambda *_: None, lambda *_: None)
    mine, other = tmp_path / "a.gguf.part", tmp_path / "b.gguf.part"
    mine.write_bytes(b"x")
    other.write_bytes(b"y")
    d.items["1"] = {"id": "1", "status": "paused", "folder": str(tmp_path), "names": ["a.gguf"]}
    d.control("1", "cancel")
    assert not mine.exists() and other.exists()


def test_folder_lock(tmp_path):
    import pytest
    from lavs.core import FolderLock
    a = FolderLock(tmp_path / "l")
    with pytest.raises(RuntimeError):
        FolderLock(tmp_path / "l")
    a.release()
    FolderLock(tmp_path / "l").release()


def test_a_chosen_clip_replaces_the_main_recording(client):
    v = make_voice(client, "Ala")
    clip = finish(client, client.post("/api/jobs", json={"type": "reference", "payload": {"voice_id": v["id"], "kind": "drama3", "scripts": [{"text": "[whispering] Stay close.", "style": "whisper"}]}}).json())
    ref = client.post(f"/api/voices/{v['id']}/refs", json={"generation_id": clip["result"]["generations"][0], "kind": "expressive", "style": "whisper"}).json()

    def paths():
        return [str(r[1]) for r in client.calls if r[0] == "run"]
    for payload, uses in ({"ref_id": ref["id"]}, True), ({"ref_id": None}, False):
        for kind in "drama3", "qwen_base":
            client.calls.clear()
            j = finish(client, client.post("/api/jobs", json={"type": "tts", "payload": {"kind": kind, "voice_id": v["id"], "text": "Come here.", **payload}}).json())
            assert j["status"] == "completed", j
            assert (ref["file"] in paths()[0]) is uses
    # In a dialogue each line has its own mood, and redoing the line keeps it.
    client.calls.clear()
    lines = [{"voice_id": v["id"], "text": "One."}, {"voice_id": v["id"], "text": "Two.", "ref_id": ref["id"]}]
    j = finish(client, client.post("/api/jobs", json={"type": "dialogue", "payload": {"lines": lines, "kind": "drama3"}}).json())
    assert [ref["file"] in p for p in paths()] == [False, True]
    client.calls.clear()
    finish(client, client.post("/api/jobs", json={"type": "segment", "payload": {"generation_id": j["result"]["generations"][0], "index": 1}}).json())
    assert ref["file"] in paths()[0]
    # A clip of another voice, or a deleted one, is never used.
    other = make_voice(client, "Bob")
    j = finish(client, client.post("/api/jobs", json={"type": "tts", "payload": {"kind": "drama3", "voice_id": other["id"], "text": "Hi.", "ref_id": ref["id"]}}).json())
    assert j["status"] == "failed" and "Choose another mood" in j["error"]
