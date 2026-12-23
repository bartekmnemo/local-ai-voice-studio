"""Isolated speech-to-text worker. argv: packages folder, model folder, audio file, language or 'auto'."""
import json
import sys

sys.path.insert(0, sys.argv[1])
sys.stdout.reconfigure(encoding="utf-8")
from faster_whisper import WhisperModel  # noqa: E402

model = WhisperModel(sys.argv[2], device="cpu", compute_type="int8", local_files_only=True)
segments, info = model.transcribe(sys.argv[3], language=None if sys.argv[4] == "auto" else sys.argv[4], beam_size=5)
print(json.dumps({"text": " ".join(s.text.strip() for s in segments), "language": info.language, "probability": info.language_probability}, ensure_ascii=False))
