"""Offline Windows text-to-speech output using pyttsx3 (SAPI5)."""

from __future__ import annotations

import re

_RUPEE_RE = re.compile(r"₹\s*(\d+(?:\.\d+)?)")
_DISCLAIMER_RE = re.compile(
    r"\s*(?:Times are approximate\.|Fare chart date:\s*[^.]+\.)\s*",
    re.IGNORECASE,
)
_SPACES_RE = re.compile(r"\s+")


def prepare_for_speech(text: str) -> str:
    """Make verified Friday output natural for offline TTS voices."""
    spoken = _DISCLAIMER_RE.sub(" ", text)
    spoken = _RUPEE_RE.sub(r"\1 rupees", spoken)
    spoken = spoken.replace("→", " to ")
    spoken = spoken.replace("\n", ". ")
    spoken = re.sub(r"\bBase fare:\s*", ". Base fare ", spoken, flags=re.IGNORECASE)
    spoken = re.sub(r"\bNCMC\b", "N C M C", spoken)
    spoken = spoken.replace("(", ", ").replace(")", ", ")
    spoken = re.sub(r"\s*,\s*,+", ", ", spoken)
    spoken = re.sub(r"\.+\s*\.+", ". ", spoken)
    spoken = re.sub(r"\bS\.G\.\s*", "S G ", spoken)
    return _SPACES_RE.sub(" ", spoken).strip(" .")


def list_voices() -> list[tuple[str, str]]:
    """Return available offline SAPI5 voices as (voice_id, display_name)."""
    import pyttsx3

    engine = pyttsx3.init()
    try:
        voices = engine.getProperty("voices") or []
        return [(str(v.id), str(v.name)) for v in voices]
    finally:
        engine.stop()


def speak(text: str, *, rate: int = 175, voice_index: int | None = None) -> None:
    """Read text aloud offline via pyttsx3; skips gracefully if unavailable."""
    spoken_text = prepare_for_speech(text)
    if not spoken_text:
        return
    try:
        import pyttsx3

        engine = pyttsx3.init()
        engine.setProperty("rate", rate)
        if voice_index is not None:
            voices = engine.getProperty("voices") or []
            if 0 <= voice_index < len(voices):
                engine.setProperty("voice", voices[voice_index].id)
        engine.say(spoken_text)
        engine.runAndWait()
        engine.stop()
    except Exception as exc:
        print(f"(TTS unavailable: {exc})")
