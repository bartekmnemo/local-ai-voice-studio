"""Capability registry: which performance controls exist, for which engine, and how official each one is."""
from __future__ import annotations

from typing import Any

FISH_DOC = "https://docs.fish.audio/features/text-to-speech/drama-3"
FISH_CARD = "https://huggingface.co/fishaudio/drama-3"
QWEN_DOC = "https://github.com/QwenLM/Qwen3-TTS"
CLASSES = {
    "native": "Official native tag",
    "instruction": "Official natural-language instruction",
    "processing": "Application-level audio processing",
    "experimental": "Experimental instruction",
    "unsupported": "Unsupported",
}
items: list[dict[str, Any]] = []


def add(id_: str, label: str, group: str, mode: str, insert: str, drama: str, qwen: str, desc: str,
        example: str = "", instruct: str = "", source: str = "") -> None:
    """drama / qwen hold the support class. `instruct` is the phrase used for Qwen instruction models."""
    items.append({"id": id_, "label": label, "group": group, "mode": mode, "insert": insert,
                  "support": {"drama3": drama, "qwen_instruct": qwen, "qwen_base": "processing" if drama == "processing" else "unsupported"},
                  "description": desc, "example": example or f"{insert} ...", "instruct": instruct, "source": source})


# Sounds and pauses: written in the official documentation or model card.
for i, label, tag, desc in [
    ("sigh", "Sigh", "[sighs]", "An audible sigh at this point."),
    ("laugh", "Laugh", "[laughs]", "A laugh at this point."),
    ("small-laugh", "Small laugh", "[small laugh]", "A short, quiet laugh."),
    ("laughing", "Laughing", "[laughing]", "Laughing while speaking."),
    ("shaky-breath", "Shaky breath", "[shaky breath]", "An unsteady breath."),
    ("pause", "Pause", "[pause]", "A natural pause whose length the model decides."),
]:
    add(i, label, "Sounds and pauses", "point", tag, "native", "unsupported", desc, f"I'm fine. {tag} Really.", source=FISH_CARD)
add("timed-pause", "Timed pause", "Sounds and pauses", "point", "{pause 600ms}", "processing", "processing",
    "Exact silence added by this app. The model never sees it.", "First part. {pause 600ms} Second part.")

for i, desc in [("whisper", "Whisper only these words."), ("emphasis", "Emphasise these words."), ("soft", "Say these words softly."),
                ("fast", "Say these words faster."), ("slow", "Say these words slower."), ("stress", "Stress these words."),
                ("forceful", "Say these words with force.")]:
    add(f"pair-{i}", i.capitalize(), "Selected words", "pair", f"<{i}>|</{i}>", "native", "unsupported", desc,
        f"Please <{i}>listen to me</{i}>.", source=FISH_DOC)
for i in ("french", "spanish", "german", "japanese", "chinese", "korean", "italian"):
    add(f"lang-{i}", f"{i.capitalize()} phrase", "Language switch", "pair", f"<{i}>|</{i}>", "experimental", "unsupported",
        "Switches language for these words. Fish Audio marks this as experimental.", source=FISH_DOC)

NATIVE_POINT = {"excited", "angry"}
for i, phrase in [("happy", "happy, smiling"), ("sad", "sad, subdued"), ("angry", "angry"), ("excited", "excited"), ("calm", "calm, measured"),
                  ("curious", "curious"), ("sarcastic", "sarcastic, dry"), ("playful", "playful, teasing"), ("nervous", "nervous, hesitant"),
                  ("embarrassed", "embarrassed, awkward"), ("confident", "confident"), ("warm", "warm, friendly"), ("empathetic", "gentle, empathetic"),
                  ("frustrated", "frustrated"), ("deadpan", "deadpan, flat"), ("surprised", "surprised"), ("fearful", "frightened, tense"),
                  ("tender", "tender, intimate")]:
    add(f"emo-{i}", i.capitalize(), "Emotions", "point", f"[{phrase}]", "native" if i in NATIVE_POINT else "instruction", "instruction",
        f"Delivers the following words in a {phrase} way.", f"[{phrase}] I can't believe you did that.",
        f"Speak in a {phrase} tone.", FISH_DOC if i not in NATIVE_POINT else FISH_CARD)
for i, label, phrase in [("whispering", "Whispering", "whispering"), ("asmr", "Soft, close-up", "very soft, close to the microphone"),
                         ("story", "Storytelling", "calm, measured storyteller voice"), ("shouting", "Shouting", "shouting"),
                         ("laughing", "Laughing through it", "laughing while speaking"), ("crying", "Crying", "crying, voice breaking"),
                         ("sighing", "Weary", "sighing, weary"), ("breathless", "Breathless", "breathless"), ("tired", "Tired", "tired, low energy"),
                         ("fast", "Fast", "speaking fast"), ("slow", "Slow", "slow, deliberate"), ("chat", "Conversational", "casual, conversational"),
                         ("formal", "Formal", "formal, precise")]:
    add(f"dlv-{i}", label, "Delivery", "point", f"[{phrase}]", "instruction", "instruction",
        f"Delivery direction: {phrase}.", f"[{phrase}] Let me tell you what happened.", f"Delivery: {phrase}.", FISH_DOC)


def registry() -> dict[str, Any]:
    return {
        "classes": CLASSES, "items": items,
        "notes": {
            "drama3": "Directions in [square brackets] are free-form: any language, any wording. They apply from that point on. "
                      "The local port is experimental, and some directions can produce long reactions or drop words.",
            "qwen_instruct": "VoiceDesign and CustomVoice take one written instruction for the whole passage. Tags are not part of Qwen3-TTS.",
            "qwen_base": "This model cannot act out emotions. It speaks the way the voice's main recording sounds.",
        },
        "sources": {"drama3": [FISH_DOC, FISH_CARD], "qwen": [QWEN_DOC]},
    }
