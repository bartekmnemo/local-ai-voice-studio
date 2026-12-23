import numpy as np
import pytest
from conftest import tone

from lavs import audio, caps, textproc
from lavs.engine import EngineError, drama_request, frame_budget, qwen_request


def test_segments_respect_limit_and_lose_nothing():
    text = " ".join(f"This is sentence number {i}, with a few more words." for i in range(60))
    segs = textproc.build(text, engine="drama3", limit=200)["segments"]
    assert len(segs) > 5 and all(len(s["text"]) <= 200 for s in segs)
    assert " ".join(s["text"] for s in segs).split() == text.split()


def test_text_without_spaces_or_punctuation_is_split():
    segs = textproc.build("漢" * 1000, engine="drama3", limit=100)["segments"]
    assert "".join(s["text"] for s in segs) == "漢" * 1000 and max(len(s["text"]) for s in segs) <= 100


def test_pair_tags_survive_a_split():
    text = "<whisper>" + " ".join(f"Quiet sentence {i} goes here." for i in range(20)) + "</whisper> Loud now."
    for s in textproc.build(text, engine="drama3", limit=120)["segments"]:
        assert s["text"].count("<whisper>") == s["text"].count("</whisper>")


def test_tags_are_kept_for_drama_and_removed_for_qwen():
    t = "[happy] Hello <emphasis>there</emphasis>. [sighs] Bye."
    assert textproc.build(t, engine="drama3")["segments"][0]["text"] == t
    q = textproc.build(t, engine="qwen")
    assert q["segments"][0]["text"] == "Hello there. Bye." and len(q["removed"]) == 4 and q["warnings"]
    assert "[happy]" in textproc.build(t, engine="qwen", raw=True)["segments"][0]["text"]


def test_timed_pause_never_reaches_the_model():
    s = textproc.build("One. {pause 600ms} Two. {pause 1.5s}", engine="drama3")["segments"]
    assert [x["text"] for x in s] == ["One.", "Two."] and [x["pause_after"] for x in s] == [600, 1500]


def test_lexicon_is_whole_word_and_skips_directions():
    lex = [{"word": "SQL", "replacement": "sequel"}, {"word": "Ania", "replacement": "AA1 N Y AA0", "mode": "phoneme"}]
    out, notes = textproc.apply_lexicon("[say SQL] SQL and MySQL. Ania", lex, "drama3", "en")
    assert out == "[say SQL] sequel and MySQL. <|phoneme_start|>AA1 N Y AA0<|phoneme_end|>" and len(notes) == 2
    assert "Ania" in textproc.apply_lexicon("Ania", lex, "qwen", "en")[0]


@pytest.mark.parametrize("bad", ["", "   ", "[sighs]", "{pause 1s}", "hi <|im_end|>", "<|speaker:16|> hi"])
def test_bad_scripts_are_refused(bad):
    with pytest.raises(textproc.TextError):
        textproc.build(bad, engine="drama3")


def test_requests_only_use_supported_inputs():
    with pytest.raises(EngineError):
        qwen_request("qwen_base", "Cześć", {}, seed=1, language="pl", ref={"path": "x", "transcript": "y"})
    r = qwen_request("qwen_base", "Hi", {}, seed=1, instruct="angry", ref={"path": "x", "transcript": ""})
    assert r["options"]["x_vector_only_mode"] is True and "instruct" not in r["options"]
    with pytest.raises(EngineError):
        drama_request("Hi", {}, seed=1, refs=[{"path": "x", "transcript": " "}])
    assert frame_budget("qwen", "To jest krótki test.") < 200


def test_every_capability_is_classified():
    reg = caps.registry()
    assert len({i["id"] for i in reg["items"]}) == len(reg["items"]) > 40
    for i in reg["items"]:
        assert set(i["support"].values()) <= set(reg["classes"])
        assert i["support"]["qwen_instruct"] != "native"


@pytest.fixture(scope="module", autouse=True)
def tools():
    import shutil
    audio.Tools.ffmpeg, audio.Tools.rubberband = shutil.which("ffmpeg"), True


def test_edits_are_measured_and_the_source_is_untouched(tmp_path):
    src = tmp_path / "źródło.wav"
    audio.save(src, tone(4), 24000)
    before = src.read_bytes()

    def length(*ops):
        d, sr = audio.load(audio.render(src, list(ops), tmp_path))
        return round(len(d) / sr, 2), sr, d
    assert length({"op": "trim", "start": 1, "end": 3})[0] == 2
    assert length({"op": "delete", "start": 1, "end": 2})[0] == 3
    assert length({"op": "silence", "at": 1, "seconds": 0.5})[0] == 4.5
    assert abs(length({"op": "stretch", "ratio": 2})[0] - 2) < 0.1
    assert abs(length({"op": "pitch", "semitones": 5})[0] - 4) < 0.1
    assert length({"op": "resample", "rate": 48000})[:2] == (4, 48000)
    assert length({"op": "channels", "count": 2})[2].shape[1] == 2
    assert abs(np.abs(length({"op": "normalize_peak", "db": -6})[2]).max() - 0.501) < 0.01
    _, sr, d = length({"op": "normalize_lufs", "lufs": -20, "true_peak": -1})
    assert abs(audio.loudness(d, sr)["lufs"] + 20) < 0.4
    f = length({"op": "fade_in", "seconds": 1})[2]
    assert abs(f[0, 0]) < 1e-6 and np.abs(f[:2400]).max() < 0.1
    assert src.read_bytes() == before
    for bad in ({"op": "trim", "start": 3, "end": 3}, {"op": "delete", "start": 0, "end": 9}, {"op": "gain", "db": "x"}, {"op": "nope"}):
        with pytest.raises(audio.AudioError):
            audio.render(src, [bad], tmp_path)


def test_pitch_really_changes(tmp_path):
    d, sr = audio.apply_op(tone(3, hz=220), 24000, {"op": "pitch", "semitones": 12})
    mid = d[sr // 2:-sr // 2, 0]
    assert abs(np.fft.rfftfreq(len(mid), 1 / sr)[np.abs(np.fft.rfft(mid)).argmax()] - 440) < 6


@pytest.mark.parametrize("fmt,codec,rate", [("wav", "pcm_s24le", 24000), ("flac", "flac", 24000), ("mp3", "mp3", 24000), ("m4a", "aac", 24000), ("opus", "opus", 48000)])
def test_exports_are_really_encoded(tmp_path, fmt, codec, rate):
    src = tmp_path / "a.wav"
    audio.save(src, tone(2), 24000)
    r = audio.export(src, tmp_path / f"wyjście ż.{audio.FORMATS[fmt]['ext']}", {"format": fmt, "bit_depth": 24, "metadata": {"title": "Zażółć"}})
    assert r["codec"] == codec and r["sample_rate"] == rate and abs(r["duration"] - 2) < 0.1


def test_loudness_target_respects_true_peak(tmp_path):
    rng = np.random.default_rng(1)
    x = tone(5, amp=0.05)
    x[::4000] += rng.uniform(0.5, 0.9, x[::4000].shape).astype(np.float32)
    audio.save(tmp_path / "p.wav", x, 24000)
    r = audio.export(tmp_path / "p.wav", tmp_path / "o.wav", {"format": "wav", "lufs": -14, "true_peak": -1})
    assert r["true_peak"] <= -0.7 and any("limited" in n for n in r["notes"])


def test_assembly_timing(tmp_path):
    for i, sr in enumerate((24000, 44100)):
        audio.save(tmp_path / f"{i}.wav", tone(1, sr=sr), sr)
    parts = [{"file": str(tmp_path / "0.wav"), "pause_after": 500}, {"file": str(tmp_path / "1.wav"), "pause_before": 250, "pause_after": 100}]
    d, sr, spans = audio.assemble(parts, gap_ms=100)
    assert sr == 44100 and abs(len(d) / sr - 2.95) < 0.01
    assert [round(x, 2) for s in spans for x in s] == [0, 1, 1.85, 2.85]
    d, sr, _ = audio.assemble([{"file": str(tmp_path / "0.wav")}, {"file": str(tmp_path / "1.wav")}], crossfade_ms=100)
    assert abs(len(d) / sr - 1.9) < 0.01


def test_file_names():
    assert audio.safe_name('a<b>:"/\\|?*c') == "a_b________c" and audio.safe_name("CON") == "_CON" and audio.safe_name("...") == "audio"
