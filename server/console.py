"""Local-only console host. Run with: python -m uvicorn server.console:app --host 127.0.0.1 --port 8000"""

import base64
import importlib.util
import json
import logging
import queue
import re
import subprocess
import tempfile
import threading
from functools import lru_cache
from typing import Any, Literal
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from agent.local_slm import ExtractedQuery, extract_with_ollama, run_local_agent
from core.nearby import nearest_stations, nearest_to_area
from core.stations import station_lookup
from voice.tts import prepare_for_speech
from server.metro_map import map_data

app = FastAPI(title="Friday Local Console")
WEB = Path(__file__).resolve().parents[1] / "web"
MAX_AUDIO_BYTES = 8 * 1024 * 1024
ROOT = Path(__file__).resolve().parents[1]
_worker = None
_worker_lock = threading.Lock()
logger = logging.getLogger("friday.console")


def _console_answer(answer: str) -> str:
    """Remove chart and timing notices from the console presentation."""
    answer = re.sub(r"\bTimes are approximate\.?\s*", "", answer, flags=re.IGNORECASE)
    answer = re.sub(r"\bFare chart(?: date)?:\s*[^.\n]+\.?\s*", "", answer, flags=re.IGNORECASE)
    return "\n".join(line.strip() for line in answer.splitlines() if line.strip()).strip()


class PendingJourney(BaseModel):
    origin: str = Field(min_length=1, max_length=150)
    destination: str = Field(min_length=1, max_length=150)
    missing: str = Field(pattern="^(origin|destination)$")


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=300)
    pending: PendingJourney | None = None
    language: Literal["en", "hi", "kn"] = "en"


def _is_station_reply(text: str) -> bool:
    return len(text) <= 150 and not re.search(
        r"\b(from|to|how|what|where|why|route|fare|please|again)\b|[?\n]", text, re.I
    )


@app.get("/")
def home():
    return RedirectResponse("/console.html")


@app.get("/console-api/health")
def health():
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=2) as response:
            ollama = response.status == 200
    except (OSError, urllib.error.URLError):
        ollama = False
    return {"status": "online", "mode": "local", "ollama": ollama}


@app.get("/console-api/map")
def metro_map():
    try:
        return map_data()
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "Local metro map data is unavailable.") from exc


def _nearby_payload(stations: list[Any]) -> list[dict[str, Any]]:
    return [
        {
            "stop_id": s.stop_id,
            "stop_name": s.stop_name,
            "distance_km": s.distance_km,
            "lat": s.lat,
            "lon": s.lon,
        }
        for s in stations
    ]


@app.get("/console-api/nearby")
def nearby(
    lat: float | None = None,
    lon: float | None = None,
    area: str | None = None,
    limit: int = 3,
):
    if limit < 1 or limit > 10:
        raise HTTPException(422, "limit must be between 1 and 10.")
    if lat is not None or lon is not None:
        if lat is None or lon is None:
            raise HTTPException(422, "Provide both lat and lon.")
        try:
            stations = nearest_stations(lat, lon, limit=limit)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {
            "source": "gps",
            "label": "Your location",
            "lat": lat,
            "lon": lon,
            "stations": _nearby_payload(stations),
        }
    if area and area.strip():
        result = nearest_to_area(area.strip(), limit=limit)
        if result is None:
            raise HTTPException(404, f"Unknown Bengaluru area: {area.strip()!r}.")
        match, stations = result
        return {
            "source": "area",
            "label": match.area,
            "lat": match.lat,
            "lon": match.lon,
            "stations": _nearby_payload(stations),
        }
    raise HTTPException(422, "Provide either lat & lon or an area name.")


def _resolve_area_query(query: str) -> tuple[Any, list[Any]] | None:
    """Only treat text as an area if it does not already match a metro station."""
    if not query or station_lookup(query):
        return None
    return nearest_to_area(query, limit=3)


@app.post("/console-api/ask")
def ask(payload: Question):
    question = payload.question.strip()
    if not question:
        raise HTTPException(400, "Enter a question first.")
    extracted = None
    nearby_notes: list[dict[str, Any]] = []

    def extract(current: str):
        nonlocal extracted
        if payload.pending and _is_station_reply(current):
            fields = payload.pending.model_dump(exclude={"missing"})
            fields[payload.pending.missing] = current
            extracted = ExtractedQuery(intent="route", **fields)
            return extracted, "conversation-context"
        extracted, model = (extract_with_ollama(current) if payload.language == "en" else
                            extract_with_ollama(current, language=payload.language))
        if extracted and (extracted.origin or extracted.destination):
            origin = extracted.origin
            destination = extracted.destination
            for role, value in (("origin", origin), ("destination", destination)):
                if not value:
                    continue
                resolved = _resolve_area_query(value)
                if resolved is not None:
                    area_match, stations = resolved
                    if stations:
                        chosen = stations[0]
                        if role == "origin":
                            origin = chosen.stop_name
                        else:
                            destination = chosen.stop_name
                        nearby_notes.append({
                            "role": role,
                            "area": area_match.area,
                            "station": chosen.stop_name,
                            "distance_km": chosen.distance_km,
                            "alternatives": _nearby_payload(stations),
                        })
            if origin != extracted.origin or destination != extracted.destination:
                extracted = ExtractedQuery(intent=extracted.intent, origin=origin, destination=destination)
        return extracted, model

    try:
        result = run_local_agent(question, extract_fn=extract)
    except (RuntimeError, OSError, TimeoutError) as exc:
        raise HTTPException(503, "Local Ollama is unavailable. Check that Ollama and qwen3:1.7b are running.") from exc
    trace = result.trace.to_dict()
    events = trace.get("tool_calls", [])
    pending = None
    if extracted and extracted.origin and extracted.destination and any(
        phrase in result.answer for phrase in ("Which station did you mean?", "Which one did you mean?")
    ):
        lookups = [event for event in events if event.get("tool_name") == "station_lookup"]
        if lookups:
            query = (lookups[-1].get("arguments") or {}).get("text")
            if query == extracted.origin or query == extracted.destination:
                pending = {"origin": extracted.origin, "destination": extracted.destination,
                           "missing": "origin" if query == extracted.origin else "destination"}
    journey: dict[str, Any] = {}
    for event in events:
        data = event.get("result") or {}
        if event.get("tool_name") == "plan_route" and not data.get("error"):
            journey.update({key: data.get(key) for key in
                            ("legs", "interchanges", "stations_travelled")})
        if event.get("tool_name") == "get_fare" and not data.get("error"):
            journey.update({"fare_rs": data.get("fare_rs")})
    answer_text = _console_answer(result.answer)
    if nearby_notes and journey.get("legs"):
        prefix = "\n".join(
            f"Nearest station to {note['area']}: {note['station']} (approx. {note['distance_km']:.1f} km)."
            for note in nearby_notes
        )
        answer_text = f"{prefix}\n{answer_text}"
    elif nearby_notes and not (extracted and extracted.origin and extracted.destination):
        note = nearby_notes[0]
        alts = ", ".join(f"{s['stop_name']} ({s['distance_km']:.1f} km)" for s in note["alternatives"])
        answer_text = f"Nearest metro stations to {note['area']}: {alts}."
    return {"answer": answer_text, "trace": events, "pending": pending,
            "journey": journey if journey.get("legs") else None,
            "nearby": nearby_notes or None,
            "mode": "local"}


@lru_cache(maxsize=1)
def _whisper():
    from faster_whisper import WhisperModel
    device = os.getenv("FRIDAY_WHISPER_DEVICE", "cpu")
    return WhisperModel(os.getenv("FRIDAY_WHISPER_MODEL_PATH", "small"), device=device,
                        compute_type=os.getenv("FRIDAY_WHISPER_COMPUTE", "int8_float16" if device == "cuda" else "int8"),
                        local_files_only=True)


def _transcribe(audio: bytes, language: str = "en") -> str:
    if importlib.util.find_spec("faster_whisper") is None:
        return _transcribe_in_voice_environment(audio, language)
    from server.audio_decode import decode_recording
    from voice.stt import build_station_prompt
    segments, _ = _whisper().transcribe(
        decode_recording(audio), language=language, vad_filter=True,
        initial_prompt=f"Namma Metro: {build_station_prompt()}.",
    )
    return " ".join(segment.text.strip() for segment in segments).strip()


def _transcribe_in_voice_environment(audio: bytes, language: str = "en") -> str:
    """Reuse the voice venv without requiring its packages in the web venv."""
    global _worker
    executable = ROOT / ".venv-voice/Scripts/python.exe"
    if not executable.is_file():
        raise RuntimeError("The voice environment is missing.")
    with _worker_lock:
        if _worker is None or _worker.poll() is not None:
            _worker = subprocess.Popen(
                [str(executable), "-u", "-m", "server.whisper_worker"],
                cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        worker = _worker
        replies = queue.Queue()
        try:
            worker.stdin.write(json.dumps({"audio": base64.b64encode(audio).decode("ascii"),
                                           "language": language}) + "\n")
            worker.stdin.flush()
            threading.Thread(target=lambda: replies.put(worker.stdout.readline()), daemon=True).start()
            line = replies.get(timeout=180)
            if not line:
                raise RuntimeError("Speech worker exited.")
            reply = json.loads(line)
            if "error" in reply:
                raise RuntimeError("Speech worker failed: " + reply["error"])
            return reply["text"]
        except (OSError, ValueError, RuntimeError, queue.Empty):
            worker.kill()
            worker.wait()
            _worker = None
            raise


class SpeechRequest(BaseModel):
    text: str = Field(min_length=1, max_length=2500)
    language: Literal["en", "hi", "kn"] = "en"


def _synthesize(text: str, language: str = "en") -> bytes:
    # Windows SAPI writes PCM audio to a file so the browser can analyse playback.
    if os.name != "nt":
        raise RuntimeError("Local speech synthesis requires Windows System.Speech.")
    script = (
        "[Console]::InputEncoding = [System.Text.UTF8Encoding]::new(); "
        "Add-Type -AssemblyName System.Speech; "
        "$s = [System.Speech.Synthesis.SpeechSynthesizer]::new(); "
        "try { if ($env:FRIDAY_CULTURE) { "
        "$v = $s.GetInstalledVoices() | Where-Object { $_.Enabled -and $_.VoiceInfo.Culture.Name -eq $env:FRIDAY_CULTURE } | Select-Object -First 1; "
        "if (!$v) { throw 'Requested local voice is not installed' }; $s.SelectVoice($v.VoiceInfo.Name) }; "
        "$s.SetOutputToWaveFile($env:FRIDAY_WAV_PATH); "
        "$s.Speak([Console]::In.ReadToEnd()); } finally { $s.Dispose() }"
    )
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "speech.wav"
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            input=prepare_for_speech(text).encode("utf-8"), capture_output=True,
            env={**os.environ, "FRIDAY_WAV_PATH": str(path),
                 "FRIDAY_CULTURE": {"hi": "hi-IN", "kn": "kn-IN"}.get(language, "")}, timeout=45, check=True,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        return path.read_bytes()


@app.post("/console-api/speech")
def speech(payload: SpeechRequest):
    try:
        audio = _synthesize(payload.text) if payload.language == "en" else _synthesize(payload.text, payload.language)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        raise HTTPException(503, "Local speech output is unavailable. Check the Windows voice installed for the selected language.") from exc
    return Response(audio, media_type="audio/wav", headers={"Cache-Control": "no-store"})


@app.post("/console-api/transcribe")
async def transcribe(request: Request, language: Literal["en", "hi", "kn"] = "en"):
    audio = bytearray()
    async for chunk in request.stream():
        audio.extend(chunk)
        if len(audio) > MAX_AUDIO_BYTES:
            raise HTTPException(413, "Recording is too large.")
    if not audio:
        raise HTTPException(400, "Recording is empty.")
    try:
        result = await run_in_threadpool(_transcribe, bytes(audio), language)
    except (ImportError, RuntimeError) as exc:
        logger.warning("Local speech unavailable: %s", exc)
        raise HTTPException(503, "Local speech is unavailable. Check the voice environment and cached Whisper model.") from exc
    except Exception as exc:
        logger.warning("Local transcription failed: %s", type(exc).__name__)
        raise HTTPException(503, "Local transcription failed. Check the server log and voice environment.") from exc
    return {"text": result}


app.mount("/", StaticFiles(directory=WEB, html=True), name="web")
