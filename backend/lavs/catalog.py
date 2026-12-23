"""Verified component catalogue: exact repositories, revisions, sizes and SHA-256 digests.

Sizes and digests were read from the Hugging Face and GitHub APIs on 2026-12-23.
"""
from __future__ import annotations

from typing import Any

GGUF_REPO = "audio-cpp/audio.cpp-gguf"
GGUF_REV = "11e3c47bb075d56ca5ecce2a71efd10a912188a9"
DRAMA_REPO = "Jmica/Drama-3-GGUF"
DRAMA_REV = "060acc8e5d9e5d16baf647c775dfe1a1438f5f35"
ENGINE_VERSION = "0.9.9"
_REL = f"https://github.com/0xShug0/audio.cpp/releases/download/v{ENGINE_VERSION}"

KINDS: dict[str, dict[str, Any]] = {
    "qwen_design": {"label": "Qwen3-TTS VoiceDesign", "engine": "qwen", "family": "qwen3_tts",
                    "purpose": "Creates original voices from a written description."},
    "qwen_base": {"label": "Qwen3-TTS Base", "engine": "qwen", "family": "qwen3_tts",
                  "purpose": "Clones a voice from a reference recording. No emotion instructions."},
    "qwen_custom": {"label": "Qwen3-TTS CustomVoice", "engine": "qwen", "family": "qwen3_tts",
                    "purpose": "Nine official preset speakers with natural-language style instructions."},
    "drama3": {"label": "Fish Audio Drama 3", "engine": "drama3", "family": "fish_drama3",
               "purpose": "Expressive cloning, performance directions and native multi-speaker scenes."},
}

QWEN_LANGUAGES = {"auto": "Auto-detect", "zh": "Chinese", "en": "English", "ja": "Japanese", "ko": "Korean",
                  "de": "German", "fr": "French", "ru": "Russian", "pt": "Portuguese", "es": "Spanish", "it": "Italian"}
PRESET_SPEAKERS = [
    {"id": "vivian", "label": "Vivian", "about": "Bright, slightly edgy young female voice", "language": "zh"},
    {"id": "serena", "label": "Serena", "about": "Warm, gentle young female voice", "language": "zh"},
    {"id": "uncle_fu", "label": "Uncle Fu", "about": "Seasoned male voice, low and mellow", "language": "zh"},
    {"id": "dylan", "label": "Dylan", "about": "Youthful Beijing male voice", "language": "zh"},
    {"id": "eric", "label": "Eric", "about": "Lively Chengdu male voice, slightly husky", "language": "zh"},
    {"id": "ryan", "label": "Ryan", "about": "Dynamic male voice with rhythmic drive", "language": "en"},
    {"id": "aiden", "label": "Aiden", "about": "Sunny American male voice", "language": "en"},
    {"id": "ono_anna", "label": "Ono Anna", "about": "Playful Japanese female voice", "language": "ja"},
    {"id": "sohee", "label": "Sohee", "about": "Warm Korean female voice", "language": "ko"},
]

QWEN_LICENSE = "Apache 2.0"
DRAMA_LICENSE = ("Fish Audio Community License v1.0: free for research and non-commercial use, and for commercial use "
                 "below US$500,000 annual revenue. Cloning a real person requires their consent.")


def _qwen(id_: str, kind: str, folder: str, file: str, size: int, sha: str, label: str, quality: str,
          recommended: bool = False) -> dict[str, Any]:
    return {"id": id_, "group": "model", "kind": kind, "label": label, "quality": quality, "repo": GGUF_REPO,
            "license": QWEN_LICENSE, "recommended": recommended, "folder": "qwen3-tts", "vram_gb": 3.0 if "q8" in id_ else 4.5,
            "files": [{"name": file, "size": size, "sha256": sha,
                       "url": f"https://huggingface.co/{GGUF_REPO}/resolve/{GGUF_REV}/{folder}/{file}"}]}


def _drama(id_: str, file: str, size: int, sha: str, label: str, quality: str, layers16: int, layers24: int,
           recommended: bool = False) -> dict[str, Any]:
    return {"id": id_, "group": "model", "kind": "drama3", "label": label, "quality": quality, "repo": DRAMA_REPO,
            "license": DRAMA_LICENSE, "recommended": recommended, "folder": "drama-3", "vram_gb": 13.4,
            "cpu_layers": {"16": layers16, "24": layers24},
            "files": [{"name": file, "size": size, "sha256": sha,
                       "url": f"https://huggingface.co/{DRAMA_REPO}/resolve/{DRAMA_REV}/{file}"}]}


COMPONENTS: list[dict[str, Any]] = [
    {"id": "engine-cuda", "group": "engine", "label": f"audio.cpp {ENGINE_VERSION} for NVIDIA GPUs (CUDA 13.3)",
     "repo": "github.com/0xShug0/audio.cpp", "license": "See the LICENSE file in the package", "recommended": True,
     "quality": "Native engine that runs both model families. No Python or PyTorch install needed.",
     "folder": f"audiocpp-{ENGINE_VERSION}-cuda", "files": [
         {"name": f"audio-v{ENGINE_VERSION}-bin-windows-x64-cuda13.3.zip", "size": 289479192, "unzip": True,
          "sha256": "fa125a53e4218e71927d7aaa2e879e0c619fa911a4f56adf2c680632992cd3f0",
          "url": f"{_REL}/audio-v{ENGINE_VERSION}-bin-windows-x64-cuda13.3.zip"},
         {"name": f"audio-v{ENGINE_VERSION}-cudart-windows-x64-cuda13.3.zip", "size": 575457454, "unzip": True,
          "sha256": "a93baa4b3807e32eac5aa7024fbaff2a7a4091d1b65cfac15b84e91382375c89",
          "url": f"{_REL}/audio-v{ENGINE_VERSION}-cudart-windows-x64-cuda13.3.zip"}]},
    {"id": "engine-cpu", "group": "engine", "label": f"audio.cpp {ENGINE_VERSION} for CPU only",
     "repo": "github.com/0xShug0/audio.cpp", "license": "See the LICENSE file in the package", "recommended": False,
     "quality": "For computers without an NVIDIA GPU. Qwen3-TTS runs slowly; Drama 3 is not practical.",
     "folder": f"audiocpp-{ENGINE_VERSION}-cpu", "files": [
         {"name": f"audio-v{ENGINE_VERSION}-bin-windows-x64-cpu.zip", "size": 40423811, "unzip": True,
          "sha256": "a1c073ad7432b6be30cea5c0067faeb474f53464fcc0bbc9a615c4bb1debfd52",
          "url": f"{_REL}/audio-v{ENGINE_VERSION}-bin-windows-x64-cpu.zip"}]},
    {"id": "ffmpeg", "group": "tool", "label": "FFmpeg 9.1 essentials", "repo": "gyan.dev/ffmpeg/builds",
     "license": "GPL v3", "recommended": True, "quality": "Imports, edits, measures and exports audio.",
     "folder": "ffmpeg", "files": [
         {"name": "ffmpeg-9.1-essentials_build.zip", "size": 119467219, "unzip": True,
          "sha256": "b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd",
          "url": "https://www.gyan.dev/ffmpeg/builds/packages/ffmpeg-9.1-essentials_build.zip"}]},
    _qwen("qwen-design-q8", "qwen_design", "Qwen3-TTS-12Hz-1.7B-VoiceDesign-GGUF",
          "qwen3-tts-12hz-1.7b-voicedesign-q8_0.gguf", 2817000064,
          "b86e03d1d2077bbaed157ab7a7fc646c3e309e69afa52c5e1c86b622b4715057",
          "VoiceDesign 1.7B, 8-bit", "Recommended balance of size and quality", True),
    _qwen("qwen-design-bf16", "qwen_design", "Qwen3-TTS-12Hz-1.7B-VoiceDesign-GGUF",
          "qwen3-tts-12hz-1.7b-voicedesign-bf16.gguf", 4179100352,
          "f12c79e8c492f006b04f5ba823bebe512c9d46e13a7837081f1d34803b4bac0e",
          "VoiceDesign 1.7B, BF16", "Full precision"),
    _qwen("qwen-base-q8", "qwen_base", "Qwen3-TTS-12Hz-1.7B-Base-GGUF",
          "qwen3-tts-12hz-1.7b-base-q8_0_v2.gguf", 2695186240,
          "92641a8022d521efd79a5db45e952589b3f2b781680f9abfcf26f075d37b86c6",
          "Base 1.7B, 8-bit", "Recommended balance of size and quality", True),
    _qwen("qwen-base-bf16", "qwen_base", "Qwen3-TTS-12Hz-1.7B-Base-GGUF",
          "qwen3-tts-12hz-1.7b-base-bf16.gguf", 4203169600,
          "db237375e0f04d10fd0ac0afc2855e6844fdcb04a7d471e8a4b6c36bdb6030d7", "Base 1.7B, BF16", "Full precision"),
    _qwen("qwen-base-06-q8", "qwen_base", "Qwen3-TTS-12Hz-0.6B-Base-GGUF",
          "qwen3-tts-12hz-0.6b-base-q8_0.gguf", 1991217728,
          "c7d0e6c9485a25ae1f6a4c0796f0023230a0051c44cbd2bd05d73770f2cce637", "Base 0.6B, 8-bit",
          "Smallest and fastest"),
    _qwen("qwen-custom-q8", "qwen_custom", "Qwen3-TTS-12Hz-1.7B-CustomVoice-GGUF",
          "qwen3-tts-12hz-1.7b-customvoice-q8_0.gguf", 2817055200,
          "c8ac3f94b6e73f137c0e7ecc9270bc8faec7a476ff799b87e48844d1d0987ac3", "CustomVoice 1.7B, 8-bit",
          "Recommended balance of size and quality", True),
    _qwen("qwen-custom-bf16", "qwen_custom", "Qwen3-TTS-12Hz-1.7B-CustomVoice-GGUF",
          "qwen3-tts-12hz-1.7b-customvoice-bf16.gguf", 4179155488,
          "5be0742e196ea9cd9ce0d7d8b69b0fc4fa8181b06cb0bd0591fb1dcdfce6c5a5", "CustomVoice 1.7B, BF16", "Full precision"),
    _drama("drama3-q4", "drama-3-backbone-8bit-experts-Q4_K_S.gguf", 24603394560,
           "4ffc1028e0133497a551c5661a6b709639c4ac0da38b8d421ee51f52ab4b0574", "Drama 3, Q4 experts",
           "Highest quality for 16 GB cards. Also needs about 24 GB of free RAM.", 24, 4, True),
    _drama("drama3-q4-b4", "drama-3-backbone-4bit-experts-Q4_K_S.gguf", 23371670016,
           "5f71c8b52dc50ceaeb4c1fc99ba30db1333c0fbbaa4d6934fa6c7c7a3c9d3f62", "Drama 3, Q4 experts and backbone",
           "Slightly smaller. Experimental delivery quality.", 20, 0),
    _drama("drama3-q3", "drama-3-backbone-8bit-experts-Q3_K_S.gguf", 20325204480,
           "c3f86b7e831e05769f21561950d6604d48edda684aa123b7ca763314fc5a6223", "Drama 3, Q3 experts",
           "Smaller. Experimental delivery quality.", 12, 0),
    _drama("drama3-q2", "drama-3-backbone-8bit-experts-Q2_K.gguf", 17053647360,
           "5cb86588eff6404f4482830cfd3d69713f27115c02530a29f772535262fb7826", "Drama 3, Q2 experts",
           "Smallest and fastest on 16 GB cards.", 8, 0),
]


def _whisper(id_: str, repo: str, rev: str, folder: str, label: str, quality: str, rec: bool) -> dict[str, Any]:
    return {"id": id_, "group": "stt-model", "label": label, "repo": repo, "license": "MIT", "recommended": rec,
            "quality": quality, "folder": folder, "hf": {"repo": repo, "revision": rev}, "files": []}


COMPONENTS += [
    {"id": "stt-runtime", "group": "stt", "label": "Speech-to-text helper (faster-whisper 1.2.1)",
     "repo": "pypi.org/project/faster-whisper", "license": "MIT", "recommended": False,
     "quality": "Optional. Writes a first draft of transcripts for imported recordings.",
     "folder": "stt", "pip": ["faster-whisper==1.2.1"], "approx_size": 210_000_000, "files": []},
    _whisper("whisper-small", "Systran/faster-whisper-small", "main", "faster-whisper-small", "Whisper small",
             "Good on CPU", True),
    _whisper("whisper-turbo", "mobiuslabsgmbh/faster-whisper-large-v3-turbo", "main", "faster-whisper-large-v3-turbo",
             "Whisper large v3 turbo", "Most accurate", False),
]

BY_ID = {c["id"]: c for c in COMPONENTS}
BY_FILE = {f["name"]: c for c in COMPONENTS if c["group"] == "model" for f in c["files"]}


def size_of(component: dict[str, Any]) -> int | None:
    return component.get("approx_size") or sum(f["size"] for f in component["files"]) or None


# ---- Verified inference parameters. Source: the option contracts embedded in audio.cpp's model specs. ----
def _p(name: str, label: str, type_: str, default: Any, lo: Any = None, hi: Any = None, step: Any = None, help_: str = "",
       **extra: Any) -> dict[str, Any]:
    return {"name": name, "label": label, "type": type_, "default": default, "min": lo, "max": hi, "step": step,
            "help": help_, **extra}


QWEN_PARAMS = [
    _p("temperature", "Temperature", "float", 0.9, 0.05, 2.0, 0.05, "Higher is more varied, lower is more even."),
    _p("top_p", "Top-p", "float", 1.0, 0.05, 1.0, 0.01, "Nucleus sampling limit."),
    _p("top_k", "Top-k", "int", 50, 0, 1000, 1, "0 turns the limit off."),
    _p("repetition_penalty", "Repetition penalty", "float", 1.05, 1.0, 2.0, 0.01, "Discourages repeated sounds."),
    _p("do_sample", "Sampling", "bool", True, help_="Off always picks the most likely token."),
    _p("subtalker_do_sample", "Detail sampling", "bool", True, help_="Sampling for the fine-detail audio codebooks."),
    _p("subtalker_temperature", "Detail temperature", "float", 0.9, 0.05, 2.0, 0.05, "Temperature for the fine-detail codebooks."),
    _p("subtalker_top_k", "Detail top-k", "int", 50, 0, 1000, 1, "Top-k for the fine-detail codebooks."),
    _p("subtalker_top_p", "Detail top-p", "float", 1.0, 0.05, 1.0, 0.01, "Top-p for the fine-detail codebooks."),
]
DRAMA_PARAMS = [
    _p("temperature", "Temperature", "float", 1.0, 0.0, 2.0, 0.05, "Higher is more varied, lower is more even."),
    _p("top_p", "Top-p", "float", 0.9, 0.05, 1.0, 0.01, "Nucleus sampling limit."),
    _p("top_k", "Top-k", "int", 4097, 1, 4097, 1, "4097 means no limit. Low values can stall in long silences."),
]
SESSION_PARAMS = {
    "qwen": [
        _p("perf_mode", "Performance preset", "enum", "cuda_perf", values=["cuda_perf", "flash_attention", "off"],
           help_="cuda_perf is fastest on NVIDIA GPUs. A different preset can change a seeded result."),
        _p("attention", "Attention", "enum", "preset", values=["preset", "mixed", "auto", "eager", "flash"],
           help_="'preset' keeps whatever the performance preset selects."),
        _p("activation_type", "Activation precision", "enum", "f32", values=["f32", "bf16"], help_="bf16 may change a designed voice."),
        _p("mem_saver", "Memory saver", "bool", False, help_="Frees part of the working memory after each request."),
    ],
    "drama3": [
        _p("perf_mode", "Performance preset", "enum", "cuda_perf", values=["cuda_perf", "off"],
           help_="cuda_perf is much faster. A different preset can change a seeded result."),
        _p("cpu_expert_layers", "Layers kept on CPU", "int", -1, -1, 40, 1,
           "More layers on the CPU use less VRAM but run slower. -1 picks a value for your GPU."),
        _p("context_length", "Context length", "int", 4096, 1024, 16384, 256, "Room for references, history and new audio."),
        _p("codec_backend", "Audio decoder runs on", "enum", "same", values=["same", "cpu"], help_="'cpu' saves some VRAM."),
    ],
}
UNAVAILABLE = [
    {"engine": "qwen", "feature": "Emotion instructions while cloning",
     "why": "The official Base checkpoints have no instruction input. Use Drama 3, or a CustomVoice preset speaker."},
    {"engine": "qwen", "feature": "Emotion tags", "why": "Qwen3-TTS documents no tag syntax. Tags are removed before synthesis."},
    {"engine": "drama3", "feature": "Repetition penalty", "why": "The official server accepts it but ignores it."},
    {"engine": "drama3", "feature": "Voice design from text", "why": "Drama 3 clones voices. Design one with Qwen3-TTS first."},
    {"engine": "all", "feature": "Pausing inside one generation", "why": "The engine cannot suspend a running request. The queue pauses between jobs."},
    {"engine": "all", "feature": "Speaker similarity score",
     "why": "No local speaker-verification model is integrated, so no score is shown."},
]
