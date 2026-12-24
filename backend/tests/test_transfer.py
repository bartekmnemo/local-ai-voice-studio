import json
import shutil
import time
import zipfile
from pathlib import Path

import pytest
from conftest import finish, make_voice

from lavs import api, system, transfer


def wait(c):
    for _ in range(400):
        s = c.get("/api/transfer").json()
        if s["status"] != "working":
            return s
        time.sleep(.02)
    raise AssertionError(s)


def speak(c, v, text="Hello there.", **k):
    j = finish(c, c.post("/api/jobs", json={"type": "tts", "payload": {"kind": "drama3", "voice_id": v["id"], "text": text, **k}}).json())
    return c.get("/api/generations", params={"ids": j["result"]["generations"][0]}).json()["items"][0]


def fresh(c, tmp_path, name):
    """The same app on another computer: an empty data folder somewhere else."""
    api.S.studio.close()
    api.S.studio = None
    api.S.cfg.data = {}
    assert c.post("/api/setup", json={"root": str(tmp_path / name)}).status_code == 200
    c.studio = s = api.S.studio
    s.register(system.inspect_ffmpeg(Path(shutil.which("ffmpeg"))))
    s.apply_ffmpeg()
    for k in ("engine", "drama3"):
        s.register({"component": k, "path": str(tmp_path / f"{k}.bin"), "status": "ready", "detail": {"name": k, "message": "ok", "backend": "cuda"}})


@pytest.fixture
def full(client, tmp_path):
    v = make_voice(client, "Zoë")
    client.patch(f"/api/voices/{v['id']}", json={"accent": "Kraków"})
    inside = client.post("/api/projects", json={"name": "Moja gra"}).json()
    outside = client.post("/api/projects", json={"name": "Film", "folder": str(tmp_path / "gdzieś indziej")}).json()
    gens = [speak(client, v, r"Open C:\Games\file now. {pause 1s} Go."), speak(client, v, project_id=inside["id"]), speak(client, v, project_id=outside["id"])]
    client.put("/api/documents/montage1", json={"kind": "montage", "name": "Edit", "data": {"tracks": [{"id": "t1"}], "clips": [{"id": "c1", "track": "t1", "src": gens[1]["file"], "ops": [], "at": 0, "a": 0, "b": 1}]}})
    client.put("/api/lexicon", json={"word": "Łódź", "replacement": "Woodge"})
    client.put("/api/settings", json={"speaking_rate": 1.3})
    return {"voice": v, "projects": [inside, outside], "gens": gens}


def save(c, folder, **k):
    assert c.post("/api/transfer/save", json={"folder": str(folder), **k}).status_code == 200
    s = wait(c)
    assert s["status"] == "done", s
    return Path(s["result"]["path"])


def load(c, f):
    r = c.post("/api/transfer/load", json={"path": str(f)})
    assert r.status_code == 200, r.text
    return wait(c)


def test_everything_arrives_and_works_on_the_other_computer(client, full, tmp_path):
    size = client.get("/api/transfer/size").json()
    assert (size["voices"], size["recordings"], size["projects"]) == (1, 3, 2) and size["size"] > size["size_without"] > 0
    for g in full["gens"]:  # also in a project that was given a folder of its own
        assert client.get("/api/media", params={"path": g["file"]}).status_code == 200
    f = save(client, tmp_path / "pendrive")
    old = client.studio.cfg.root
    fresh(client, tmp_path, "nowy komputer")
    shutil.rmtree(old)
    shutil.rmtree(tmp_path / "gdzieś indziej")
    p = client.post("/api/transfer/peek", json={"path": f'"{f}"'}).json()
    assert p["add"]["recordings"] == {"new": 3, "newer": 0} and p["counts"]["projects"] == 2
    s = load(client, f)
    assert s["status"] == "done" and s["result"]["safety_backup"] is None, s
    v = client.get("/api/voices").json()[0]
    assert v["name"] == "Zoë" and v["accent"] == "Kraków" and client.studio.ref_path(v["refs"][0]).exists()
    root = client.studio.cfg.root
    gens = client.get("/api/generations").json()["items"]
    assert len(gens) == 3 and not any(g["missing"] for g in gens)
    for g in gens:
        for x in (g["file"], *(t["file"] for q in g["segments"] for t in q["takes"])):
            assert Path(x).is_relative_to(root) and client.get("/api/media", params={"path": x}).status_code == 200
    assert any(r"C:\Games\file" in g["clean_text"] for g in gens)  # words are not places
    for q in client.get("/api/projects").json():
        assert Path(q["folder"]).is_relative_to(root) and q["recordings"] == 1 and json.loads((Path(q["folder"]) / "project.json").read_text("utf-8"))["folder"] == q["folder"]
    clip = client.get("/api/documents/montage1").json()["data"]["clips"][0]
    assert Path(clip["src"]).is_relative_to(root) and Path(clip["src"]).exists()
    assert client.get("/api/lexicon").json()[0]["word"] == "Łódź" and client.studio.setting("speaking_rate") == 1.3
    assert not list(client.studio.cfg.dir("cache").glob("t*"))
    speak(client, v, "New words.")
    before = sorted(x for x in root.rglob("*") if x.is_file() and "projects" in x.parts)
    again = load(client, f)["result"]  # a second time adds nothing
    assert all(x == {"new": 0, "newer": 0} for x in again["add"].values()) and again["safety_backup"]
    assert sorted(x for x in root.rglob("*") if x.is_file() and "projects" in x.parts) == before


def test_two_libraries_are_joined_and_the_last_change_counts(client, full, tmp_path):
    f = save(client, tmp_path / "usb")
    old_root = client.studio.cfg.root
    fresh(client, tmp_path, "laptop")
    load(client, f)
    v = client.get("/api/voices").json()[0]
    client.patch(f"/api/voices/{v['id']}", json={"accent": "Gdańsk"})
    mine = make_voice(client, "Only here")
    client.post("/api/projects", json={"name": "Moja gra"})
    fix = finish(client, client.post("/api/jobs", json={"type": "segment", "payload": {"generation_id": full["gens"][0]["id"], "index": 0, "seed": 9}}).json())
    assert fix["status"] == "completed", fix
    back = save(client, tmp_path / "usb")
    assert back != f  # an earlier file is never replaced
    load(client, f)  # the older file changes nothing that is newer here
    assert next(x for x in client.get("/api/voices").json() if x["id"] == v["id"])["accent"] == "Gdańsk"
    api.S.studio.close()
    api.S.studio = None
    api.S.cfg.data = {}
    client.post("/api/setup", json={"root": str(old_root)})
    client.studio = api.S.studio
    extra = make_voice(client, "Made meanwhile")
    r = load(client, back)["result"]["add"]
    assert r["voices"] == {"new": 1, "newer": 1} and r["recordings"] == {"new": 0, "newer": 1} and r["projects"]["new"] == 1
    voices = {x["id"]: x for x in client.get("/api/voices").json()}
    assert voices[v["id"]]["accent"] == "Gdańsk" and {mine["id"], extra["id"]} <= set(voices)
    folders = [Path(p["folder"]) for p in client.get("/api/projects").json()]
    assert len(set(folders)) == 3 and all(x.is_dir() for x in folders)
    g = client.get("/api/generations", params={"ids": full["gens"][0]["id"]}).json()["items"][0]
    assert len(g["segments"][0]["takes"]) == 2 and all(Path(t["file"]).exists() for t in g["segments"][0]["takes"]) and not g["missing"]


def test_voices_and_texts_only(client, full, tmp_path):
    f = save(client, tmp_path / "small", recordings=False)
    with zipfile.ZipFile(f) as z:
        assert not any(n.startswith("projects/") for n in z.namelist())
    fresh(client, tmp_path, "second")
    s = load(client, f)["result"]["add"]
    assert s["voices"]["new"] == 1 and s["projects"]["new"] == 2 and s["recordings"]["new"] == 0
    assert client.get("/api/documents", params={"kind": "montage"}).json() == []
    assert not speak(client, client.get("/api/voices").json()[0])["missing"]


def test_damaged_foreign_and_unsafe_files_change_nothing(client, full, tmp_path):
    f = save(client, tmp_path / "x")
    fresh(client, tmp_path, "clean")
    before = sorted(str(p) for p in client.studio.cfg.root.rglob("*") if "logs" not in p.parts)
    b = bytearray(f.read_bytes())
    at = b.rfind(b"data", 0, len(b) * 9 // 10) + 200  # inside the sound of a recording
    b[at] ^= 0xFF
    broken = tmp_path / "broken.zip"
    broken.write_bytes(b)
    s = load(client, broken)
    assert s["status"] == "failed" and "damaged" in s["error"]
    evil = tmp_path / "evil.zip"
    with zipfile.ZipFile(f) as a, zipfile.ZipFile(evil, "w") as z:
        for n in a.namelist():
            z.writestr(n, a.read(n))
        z.writestr("projects/../../../evil.txt", "x")
    assert load(client, evil)["status"] == "failed" and not list(tmp_path.rglob("evil.txt"))
    (tmp_path / "text.zip").write_text("hello")
    assert client.post("/api/transfer/peek", json={"path": str(tmp_path / "text.zip")}).status_code == 400
    assert "backup" in client.post("/api/transfer/peek", json={"path": client.post("/api/backups", json={}).json()["path"]}).json()["detail"]
    newer = tmp_path / "newer.zip"
    with zipfile.ZipFile(newer, "w") as z:
        z.writestr("transfer.json", json.dumps({"format": "lavs-transfer", "version": 99, "schema": 1}))
    assert "newer version" in client.post("/api/transfer/peek", json={"path": str(newer)}).json()["detail"]
    assert client.get("/api/voices").json() == [] and client.get("/api/generations").json()["total"] == 0
    for p in client.studio.cfg.dir("backups").glob("*"):
        p.unlink()
    assert sorted(str(p) for p in client.studio.cfg.root.rglob("*") if "logs" not in p.parts) == before


def test_cancelling_leaves_no_file(client, full, tmp_path, monkeypatch):
    monkeypatch.setattr(transfer, "CHUNK", 64)
    client.post("/api/transfer/save", json={"folder": str(tmp_path / "c")})
    client.delete("/api/transfer")
    assert wait(client)["status"] == "cancelled" and not any((tmp_path / "c").iterdir())


def test_downloads_take_turns(tmp_path, monkeypatch):
    """Parts are fetched in the order they were asked for, a waiting one can be cancelled, and a failed one does not block the rest."""
    import time

    from lavs import catalog
    from lavs.downloads import Downloads
    done, at_once, now = [], [], []
    d = Downloads(lambda *a: None, lambda c, f: done.append(c["id"]))

    def fetch(id_, f, folder, base):
        now.append(id_)
        at_once.append(len(now))
        d._put(id_, status="downloading")
        time.sleep(0.3)
        now.remove(id_)
        if "ffmpeg" in f["name"]:
            raise ValueError("the server is down")
    monkeypatch.setattr(d, "_fetch", fetch)
    monkeypatch.setattr("lavs.downloads.safe_extract", lambda *a: None)
    ids = [d.start(c, tmp_path / c)["id"] for c in ("engine-cpu", "ffmpeg", "qwen-design-q8", "qwen-base-q8")]
    d.control(ids[2], "cancel")
    t = time.monotonic()
    while any(x["status"] in ("queued", "downloading", "verifying", "installing") for x in d.list()) and time.monotonic() - t < 15:
        time.sleep(0.05)
    assert [x["status"] for x in d.list()] == ["completed", "failed", "cancelled", "completed"]
    assert done == ["engine-cpu", "qwen-base-q8"] and max(at_once) == 1 and catalog.BY_ID["ffmpeg"]
