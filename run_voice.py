"""Offline push-to-talk voice & text assistant for Friday (Whisper + Ollama + pyttsx3)."""

from __future__ import annotations

import argparse
import sys
import time
import urllib.error
import urllib.request

from agent.local_slm import get_local_model_name, run_local_agent
from voice.stt import (
    DEFAULT_COMPUTE_TYPE,
    DEFAULT_DEVICE,
    DEFAULT_WHISPER_MODEL,
    SpeechToText,
    record_until_enter,
)
from voice.tts import list_voices, speak

OLLAMA_TAGS_URL = "http://127.0.0.1:11434/api/tags"


def _check_ollama(model_name: str) -> tuple[bool, str]:
    """Verify local Ollama is reachable before loading Whisper."""
    try:
        with urllib.request.urlopen(OLLAMA_TAGS_URL, timeout=3) as resp:
            if resp.status == 200:
                return True, f"Ollama ready (model: {model_name})"
            return False, f"Ollama returned HTTP {resp.status}"
    except (urllib.error.URLError, TimeoutError, OSError):
        return False, (
            "Ollama is not reachable at http://127.0.0.1:11434. "
            "Start Ollama first, then re-run."
        )


def _print_result(
    *,
    transcript: str | None,
    answer: str,
    trace_summary: str,
    stt_s: float | None,
    agent_s: float,
    show_trace: bool,
) -> None:
    print()
    if transcript is not None:
        print(f"  You:    {transcript}")
    print("  Friday:")
    for line in answer.splitlines():
        print(f"          {line}")
    timing = f"agent {agent_s:.2f}s"
    if stt_s is not None:
        timing = f"stt {stt_s:.2f}s | {timing} | total {stt_s + agent_s:.2f}s"
    print(f"  [{timing}]")
    if show_trace:
        print()
        print("  --- Trace Summary ---")
        for line in trace_summary.splitlines():
            print(f"  {line}")
    print()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Friday Offline Voice Assistant")
    parser.add_argument(
        "--model",
        default=DEFAULT_WHISPER_MODEL,
        help=f"Whisper model size (default: {DEFAULT_WHISPER_MODEL})",
    )
    parser.add_argument(
        "--device",
        default=DEFAULT_DEVICE,
        choices=["cpu", "cuda"],
        help="Whisper device (default: cpu)",
    )
    parser.add_argument(
        "--compute-type",
        default=None,
        help="CTranslate2 compute_type (default: int8 on cpu, int8_float16 on cuda)",
    )
    parser.add_argument("--no-tts", action="store_true", help="Disable spoken output")
    parser.add_argument("--voice-index", type=int, default=None, help="Offline TTS voice index")
    parser.add_argument("--rate", type=int, default=175, help="Speech rate (default: 175)")
    parser.add_argument("--list-voices", action="store_true", help="List offline TTS voices and exit")
    parser.add_argument("--no-trace", action="store_true", help="Hide trace summary in terminal")
    args = parser.parse_args(argv)

    if args.list_voices:
        voices = list_voices()
        if not voices:
            print("No offline TTS voices found.")
            return 0
        for idx, (_, name) in enumerate(voices):
            print(f"  [{idx}] {name}")
        return 0

    local_model = get_local_model_name()
    print("=" * 56)
    print("  Friday Offline — Bengaluru Namma Metro Assistant")
    print("=" * 56)

    ok, status_msg = _check_ollama(local_model)
    print(f"  {'[OK]' if ok else '[WARN]'} {status_msg}")
    if not ok:
        print("  (Continuing anyway; queries will fail until Ollama is running.)")

    compute_type = args.compute_type or (
        "int8_float16" if args.device == "cuda" else DEFAULT_COMPUTE_TYPE
    )
    print(f"  Loading Whisper '{args.model}' on {args.device} ({compute_type})...")
    stt = SpeechToText(model_size=args.model, device=args.device, compute_type=compute_type)
    print("  Ready.")
    print("  Press Enter to talk, type a question directly, or 'q' to quit.\n")

    while True:
        try:
            raw = input("Friday> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nGoodbye.")
            return 0

        if raw.lower() in {"q", "quit", "exit"}:
            print("Goodbye.")
            return 0

        if raw:
            question = raw
            transcript = None
            stt_seconds: float | None = None
        else:
            audio, rec_seconds = record_until_enter()
            if rec_seconds < 0.3 or audio.size == 0:
                print("  Too short — please try again.\n")
                continue

            question, stt_seconds = stt.transcribe(audio)
            if not question:
                print("  Did not catch any speech — please try again.\n")
                continue
            transcript = question

        t0 = time.perf_counter()
        try:
            result = run_local_agent(question)
        except Exception as exc:
            print(f"  Error: {exc}\n", file=sys.stderr)
            continue
        agent_seconds = time.perf_counter() - t0

        _print_result(
            transcript=transcript,
            answer=result.answer,
            trace_summary=result.trace.summary(),
            stt_s=stt_seconds,
            agent_s=agent_seconds,
            show_trace=not args.no_trace,
        )

        if not args.no_tts:
            speak(result.answer, rate=args.rate, voice_index=args.voice_index)


if __name__ == "__main__":
    raise SystemExit(main())
