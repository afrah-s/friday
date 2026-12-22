"""Offline push-to-talk recording and Faster Whisper speech-to-text."""

from __future__ import annotations

import time
from functools import lru_cache

import numpy as np
import sounddevice as sd
from faster_whisper import WhisperModel

from core.gtfs_loader import load_gtfs

SAMPLE_RATE = 16000
CHANNELS = 1
DEFAULT_WHISPER_MODEL = "small"
DEFAULT_DEVICE = "cpu"
DEFAULT_COMPUTE_TYPE = "int8"


@lru_cache(maxsize=1)
def build_station_prompt() -> str:
    """Build a compact Whisper prompt dynamically from GTFS parent station names.

    Whisper only attends to roughly the last ~224 tokens of initial_prompt, so
    keep each entry concise (drop generic prefixes/parentheticals) to fit all
    stations inside the prompt window.
    """
    gtfs = load_gtfs()
    names: set[str] = set()
    for stop in gtfs.stops:
        if stop.get("location_type", "").strip() != "1":
            continue
        raw = stop.get("stop_name", "").strip()
        if not raw:
            continue
        # Keep the concise station name after commas or parentheses if present.
        parts = [p.strip() for p in raw.split(",") if p.strip()]
        short = parts[-1] if len(parts) > 1 else raw
        short = short.split("(")[0].strip()
        # Strip long corporate/prefix words so all stations fit in ~224 tokens.
        for prefix in ("Delta Electronics ", "Infosys Foundation ", "Biocon ", "Mantri Square "):
            if short.startswith(prefix):
                short = short[len(prefix) :].strip()
        if short:
            names.add(short)
    return ", ".join(sorted(names))


def record_until_enter(sample_rate: int = SAMPLE_RATE) -> tuple[np.ndarray, float]:
    """Record mono float32 audio until the user presses Enter."""
    chunks: list[np.ndarray] = []
    start = time.perf_counter()

    def callback(indata: np.ndarray, frames: int, time_info: object, status: object) -> None:
        del frames, time_info, status
        chunks.append(indata.copy())

    with sd.InputStream(
        samplerate=sample_rate,
        channels=CHANNELS,
        dtype="float32",
        callback=callback,
    ):
        input("Recording... Press Enter to stop. ")

    duration = time.perf_counter() - start
    if not chunks:
        return np.zeros(0, dtype=np.float32), duration
    audio = np.concatenate(chunks, axis=0).reshape(-1)
    return audio, duration


class SpeechToText:
    """Lazy wrapper around Faster Whisper with Bengaluru station prompting."""

    def __init__(
        self,
        model_size: str = DEFAULT_WHISPER_MODEL,
        device: str = DEFAULT_DEVICE,
        compute_type: str = DEFAULT_COMPUTE_TYPE,
    ) -> None:
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        self._model = WhisperModel(model_size, device=device, compute_type=compute_type)
        self._initial_prompt = build_station_prompt()

    def transcribe(self, audio: np.ndarray) -> tuple[str, float]:
        """Transcribe a 16 kHz mono float32 waveform and return (text, seconds)."""
        if audio.size == 0:
            return "", 0.0
        t0 = time.perf_counter()
        segments, _ = self._model.transcribe(
            audio,
            language="en",
            vad_filter=False,
            initial_prompt=f"Namma Metro: {self._initial_prompt}.",
        )
        text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
        elapsed = time.perf_counter() - t0
        return text, elapsed
