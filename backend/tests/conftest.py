import io
import shutil
import sys
import time
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient  # noqa: E402

from lavs import api, engine, system  # noqa: E402

TOKEN = "test-token"


def tone(seconds=2.0, sr=24000, hz=220.0, amp=0.4):
    t = np.arange(int(seconds * sr)) / sr
    return (amp * np.sin(2 * np.pi * hz * t)).astype(np.float32)[:, None]


def wav_bytes(*a, **k):
    b = io.BytesIO()
    sr = k.get("sr", 24000)
    sf.write(b, tone(*a, **k), sr, format="WAV", subtype="PCM_16")
    return b.getvalue()


@pytest.fixture
def client(tmp_path, monkeypatch):
    """A whole studio in a folder with spaces and Polish letters. Only the neural engine is replaced."""
    monkeypatch.setenv("LAVS_CONFIG_DIR", str(tmp_path / "cfg"))
    for v in ("HF_HOME", "HF_HUB_CACHE", "LAVS_DATA_ROOT"):
        monkeypatch.delenv(v, raising=False)
    calls = []

    def fake_load(self, exe, model, session, *, reduced=False, force=False):
        calls.append(("load", model["component"], reduced))
        self._set(status="ready", model="fake", kind=model["component"], options={})

    def fake_synth(self, request, timeout=0, on_audio=None):
        calls.append(("run", request))
        for _ in range(int(20 * getattr(engine, "TEST_DELAY", 0))):
            self._check_cancel()
            time.sleep(0.05)
        self._check_cancel()
        if "OOM" in request["text"]:
            raise engine.EngineError("CUDA out of memory", "oom")
        drama = "text_chunk_size" in request["options"]
        out = wav_bytes(1.0, sr=44100 if drama else 24000, hz=200 + request["seed"] % 100)
        if on_audio:
            on_audio(out)
        return out, {"sample_rate": 0, "reached_limit": False, "timing": {}}
    monkeypatch.setattr(engine.Engine, "load", fake_load)
    monkeypatch.setattr(engine.Engine, "synthesize", fake_synth)
    monkeypatch.setattr(system, "standard_locations", lambda m: [])
    api.S.studio = None
    with TestClient(api.create(TOKEN, None), base_url="http://127.0.0.1:9", headers={"x-lavs-token": TOKEN}) as c:
        r = c.post("/api/setup", json={"root": str(tmp_path / "Zażółć gęślą jaźń")})
        assert r.status_code == 200, r.text
        s = api.S.studio
        s.register(system.inspect_ffmpeg(Path(shutil.which("ffmpeg"))))
        s.apply_ffmpeg()
        for k in ("engine", "qwen_design", "qwen_base", "qwen_custom", "drama3"):
            f = tmp_path / f"{k}.bin"
            f.write_bytes(b"x")
            s.register({"component": k, "path": str(f), "status": "ready", "detail": {"name": k, "message": "ok", "backend": "cuda"}})
        c.calls, c.studio = calls, s
        yield c


def finish(c, job, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        j = c.studio.job(job["id"])
        if j["status"] in ("completed", "failed", "cancelled"):
            return j
        time.sleep(0.03)
    raise AssertionError(f"job stuck: {j}")


def upload(c, name="głos test.wav", data=None, purpose="audio"):
    r = c.post("/api/upload", files={"file": (name, data or wav_bytes(3.0))}, data={"purpose": purpose})
    assert r.status_code == 200, r.text
    return r.json()


def make_voice(c, name="Voice A", transcript="A short sentence."):
    r = c.post("/api/voices", json={"name": name, "type": "cloned", "consent": True, "source": {"upload": upload(c)["path"], "transcript": transcript}})
    assert r.status_code == 200, r.text
    return r.json()
