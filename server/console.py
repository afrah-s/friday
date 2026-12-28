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
from fastapi.middleware.cors import CORSMiddleware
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
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"^(https://.*\.pages\.dev|http://(127\.0\.0\.1|localhost)(:\d+)?)$",
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"],
)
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
    cleaned = text.strip()
    if not cleaned or len(cleaned) > 60 or len(cleaned.split()) > 4:
        return False
    if re.search(r"[,।?!;\n]", cleaned):
        return False
    return not re.search(
        r"\b(from|to|how|what|where|why|route|fare|please|again|want|need|am|in|at|near)\b|"
        r"(मैं|में|मुझ|जाना|जाएं|कैसे|पहुंच|नज़दीकी|से|है|ಹೋಗ|ನಾನು|ನನಗೆ|ಹೇಗೆ|ಇಂದ|ನಲ್ಲಿ)",
        cleaned,
        re.I,
    )


def _localize_route_answer(
    language: str,
    journey: dict[str, Any],
    nearby_notes: list[dict[str, Any]],
) -> str:
    """Build Hindi or Kannada route text strictly from verified tool results."""
    lines: list[str] = []
    if language == "hi":
        for note in nearby_notes:
            lines.append(
                f"{note['area']} के सबसे नज़दीकी स्टेशन: {note['station']} "
                f"(लगभग {note['distance_km']:.1f} कि.मी.)।"
            )
        legs = journey.get("legs") or []
        interchanges = journey.get("interchanges") or []
        for idx, leg in enumerate(legs):
            st_count = leg.get("stations_in_leg", 0)
            st_word = "स्टेशन"
            if idx == 0:
                lines.append(
                    f"{leg['line']} लाइन पर {leg['from_station_name']} से "
                    f"{leg['to_station_name']} तक {st_count} {st_word} जाएँ।"
                )
            else:
                lines.append(
                    f"{leg['from_station_name']} पर {leg['line']} लाइन बदलें और "
                    f"{leg['to_station_name']} तक {st_count} {st_word} जाएँ।"
                )
        total = journey.get("stations_travelled")
        fare = journey.get("fare_rs")
        fare_part = (
            f"मूल किराया: ₹{fare} (स्मार्ट कार्ड / NCMC छूट से पहले)।"
            if fare is not None
            else "किराया उपलब्ध नहीं है।"
        )
        lines.append(f"कुल स्टेशन: {total}। {fare_part}")
        return "\n".join(lines)

    # Kannada (kn)
    for note in nearby_notes:
        lines.append(
            f"{note['area']} ಗೆ ಹತ್ತಿರದ ನಿಲ್ದಾಣ: {note['station']} "
            f"(ಸುಮಾರು {note['distance_km']:.1f} ಕಿ.ಮೀ.)."
        )
    legs = journey.get("legs") or []
    for idx, leg in enumerate(legs):
        st_count = leg.get("stations_in_leg", 0)
        st_word = "ನಿಲ್ದಾಣ" if st_count == 1 else "ನಿಲ್ದಾಣಗಳು"
        if idx == 0:
            lines.append(
                f"{leg['line']} ಲೈನ್‌ನಲ್ಲಿ {leg['from_station_name']} ನಿಂದ "
                f"{leg['to_station_name']} ವರೆಗೆ {st_count} {st_word} ಪ್ರಯಾಣಿಸಿ."
            )
        else:
            lines.append(
                f"{leg['from_station_name']} ನಲ್ಲಿ {leg['line']} ಲೈನ್ ಬದಲಿಸಿ, "
                f"{leg['to_station_name']} ವರೆಗೆ {st_count} {st_word} ಪ್ರಯಾಣಿಸಿ."
            )
    total = journey.get("stations_travelled")
    fare = journey.get("fare_rs")
    fare_part = (
        f"ಮೂಲ ದರ: ₹{fare} (ಸ್ಮಾರ್ಟ್ ಕಾರ್ಡ್ / NCMC ರಿಯಾಯಿತಿಗೆ ಮೊದಲು)."
        if fare is not None
        else "ದರ ಲಭ್ಯವಿಲ್ಲ."
    )
    lines.append(f"ಒಟ್ಟು ನಿಲ್ದಾಣಗಳು: {total}. {fare_part}")
    return "\n".join(lines)


def _localize_non_route_answer(language: str, answer_text: str) -> str:
    """Translate standard clarification/unknown prompts into Hindi or Kannada."""
    not_found = re.search(r"Could not find a Namma Metro station matching '([^']+)'", answer_text, re.I)
    if language == "hi":
        if not_found:
            return f"मुझे '{not_found.group(1)}' से मेल खाने वाला कोई नम्मा मेट्रो स्टेशन नहीं मिला। आपका मतलब कौन सा स्टेशन था?"
        if "Which station did you mean?" in answer_text or "Which one did you mean?" in answer_text:
            return "एक से ज़्यादा स्टेशन मिले। कृपया सही स्टेशन का नाम बताएँ।"
        return "कृपया अपना शुरुआती और मंज़िल का मेट्रो स्टेशन बताएँ।"
    if not_found:
        return f"'{not_found.group(1)}' ಗೆ ಹೊಂದಾಣಿಕೆಯಾಗುವ ನಮ್ಮ ಮೆಟ್ರೋ ನಿಲ್ದಾಣ ಸಿಗಲಿಲ್ಲ. ನೀವು ಯಾವ ನಿಲ್ದಾಣವನ್ನು ಉದ್ದೇಶಿಸಿದ್ದೀರಿ?"
    if "Which station did you mean?" in answer_text or "Which one did you mean?" in answer_text:
        return "ಒಂದಕ್ಕಿಂತ ಹೆಚ್ಚು ನಿಲ್ದಾಣಗಳು ಕಂಡುಬಂದಿವೆ. ದಯವಿಟ್ಟು ಸರಿಯಾದ ನಿಲ್ದಾಣದ ಹೆಸರನ್ನು ತಿಳಿಸಿ."
    return "ದಯವಿಟ್ಟು ನಿಮ್ಮ ಪ್ರಾರಂಭ ಮತ್ತು ಗಮ್ಯಸ್ಥಾನದ ಮೆಟ್ರೋ ನಿಲ್ದಾಣಗಳನ್ನು ತಿಳಿಸಿ."


@app.get("/")
def home():
    return RedirectResponse("/index.html")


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


_FAST_PATTERNS: tuple[tuple[re.Pattern[str], bool], ...] = (
    # (pattern, is_reversed) — reversed means group(1)=destination, group(2)=origin
    (re.compile(r"\b(?:reach|get to|go to|travel to)\s+(.+?)\s+\bfrom\s+(.+?)(?:[?.!,]*$)", re.I), True),
    (re.compile(r"\bfrom\s+(.+?)\s+\bto\s+(.+?)(?:[?.!,]*$|\s+(?:by metro|please|where|how))", re.I), False),
    (re.compile(r"\bi(?:'m| am)\s+(?:in|at|near)\s+([^,?.!]+?)\s*[,;]\s*(?:take me|i want to go|want to go|need to go|go|going|head|heading)?\s*(?:to\s+)?(.+?)(?:[?.!,]*$)", re.I), False),
    # Hinglish ("SG Palya se Whitefield kaise jayein") & Kanglish ("SG Palya inda Whitefield ge hege hogodu")
    (re.compile(r"^([^,?.!]{2,45}?)\s+\bse\s+([^,?.!]{2,45}?)(?:\s+(?:kaise|jaana|jana|tak|metro|pahunche|jayein|jaye|route|fare|hai).*)?[?.!,]*$", re.I), False),
    (re.compile(r"^([^,?.!]{2,45}?)\s+\binda\s+([^,?.!]{2,45}?)(?:\s+(?:ge|ke|hege|hogodu|hogbeku|metro|route|fare).*)?[?.!,]*$", re.I), False),
    (re.compile(r"^([^,?.!]{2,45}?)\s*(?:\bto\b|→|->)\s*([^,?.!]{2,45}?)(?:[?.!,]*$)", re.I), False),
)


def _clean_place(text: str) -> str:
    cleaned = re.sub(r"^(?:the|metro|station)\s+", "", text.strip(), flags=re.I)
    cleaned = re.sub(r"\s+(?:metro|station|stop)$", "", cleaned, flags=re.I)
    return cleaned.strip(" ,.?!;:")


def _fast_parse_route(text: str) -> ExtractedQuery | None:
    """Zero-LLM fast path for clean English route queries.

    Only returns a match when BOTH endpoints resolve via GTFS stations or
    the offline Bengaluru areas CSV; otherwise falls through to Ollama.
    """
    cleaned = text.strip()
    if not cleaned or len(cleaned) > 160:
        return None
    for pattern, is_reversed in _FAST_PATTERNS:
        m = pattern.search(cleaned)
        if not m:
            continue
        g1, g2 = _clean_place(m.group(1)), _clean_place(m.group(2))
        origin, dest = (g2, g1) if is_reversed else (g1, g2)
        if not origin or not dest or origin.lower() == dest.lower():
            continue
        ok_origin = bool(station_lookup(origin)) or _resolve_area_query(origin) is not None
        ok_dest = bool(station_lookup(dest)) or _resolve_area_query(dest) is not None
        if ok_origin and ok_dest:
            return ExtractedQuery(intent="route", origin=origin, destination=dest)
    return None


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
        fast = _fast_parse_route(current)
        if fast is not None:
            extracted, model = fast, "fast-parser"
        elif payload.language == "en":
            extracted, model = extract_with_ollama(current)
        else:
            extracted, model = extract_with_ollama(current, language=payload.language)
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
        raise HTTPException(
            503,
            "Try a route like 'SG Palya to Whitefield' or 'I am in Koramangala, go to Electronic City'. "
            "Local Ollama AI is not connected right now.",
        ) from exc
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
    if payload.language in ("hi", "kn"):
        if journey.get("legs"):
            answer_text = _localize_route_answer(payload.language, journey, nearby_notes)
        elif nearby_notes and not (extracted and extracted.origin and extracted.destination):
            note = nearby_notes[0]
            alts = ", ".join(f"{s['stop_name']} ({s['distance_km']:.1f} km)" for s in note["alternatives"])
            answer_text = (
                f"{note['area']} के सबसे नज़दीकी मेट्रो स्टेशन: {alts}।"
                if payload.language == "hi"
                else f"{note['area']} ಗೆ ಹತ್ತಿರದ ಮೆಟ್ರೋ ನಿಲ್ದಾಣಗಳು: {alts}."
            )
        else:
            answer_text = _localize_non_route_answer(payload.language, answer_text)
    elif nearby_notes and journey.get("legs"):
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
    fallback_text: str | None = Field(default=None, max_length=2500)


_tts_worker: subprocess.Popen[str] | None = None
_tts_lock = threading.Lock()
_tts_cache: dict[tuple[str, str, str], tuple[bytes, bool]] = {}

_TTS_WORKER_SCRIPT = (
    "[Console]::InputEncoding = [System.Text.UTF8Encoding]::new(); "
    "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new(); "
    "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
    "[Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime] | Out-Null; "
    "$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]; "
    "$voices = [Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices; "
    "$synth = New-Object Windows.Media.SpeechSynthesis.SpeechSynthesizer; "
    "while ($null -ne ($line = [Console]::In.ReadLine())) { "
    "  try { "
    "    $req = $line | ConvertFrom-Json; "
    "    $usedFallback = $false; "
    "    $voice = $voices | Where-Object { $_.Language -eq $req.culture -and $_.DisplayName -like ('*' + $req.voice + '*') } | Select-Object -First 1; "
    "    if (-not $voice) { $voice = $voices | Where-Object { $_.Language -eq $req.culture } | Select-Object -First 1 }; "
    "    if (-not $voice -and $req.culture -ne 'en-IN') { "
    "      $usedFallback = $true; "
    "      $voice = $voices | Where-Object { $_.Language -eq 'en-IN' -and $_.DisplayName -like ('*' + $req.voice + '*') } | Select-Object -First 1; "
    "      if (-not $voice) { $voice = $voices | Where-Object { $_.Language -eq 'en-IN' } | Select-Object -First 1 } "
    "    }; "
    "    if ($voice) { $synth.Voice = $voice }; "
    "    $msg = if ($usedFallback -and $req.fallback) { $req.fallback } else { $req.text }; "
    "    $op = $synth.SynthesizeTextToStreamAsync($msg); "
    "    $stream = $asTask.MakeGenericMethod([Windows.Media.SpeechSynthesis.SpeechSynthesisStream]).Invoke($null, @($op)).GetAwaiter().GetResult(); "
    "    $netStream = [System.IO.WindowsRuntimeStreamExtensions]::AsStreamForRead($stream); "
    "    $fs = [System.IO.File]::Create($req.out); "
    "    try { $netStream.CopyTo($fs) } finally { $fs.Dispose(); $netStream.Dispose(); $stream.Dispose() }; "
    "    [Console]::Out.WriteLine((@{ ok = $true; fallback = $usedFallback } | ConvertTo-Json -Compress)); "
    "    [Console]::Out.Flush(); "
    "  } catch { "
    "    [Console]::Out.WriteLine((@{ ok = $false; error = $_.Exception.Message } | ConvertTo-Json -Compress)); "
    "    [Console]::Out.Flush(); "
    "  } "
    "}"
)


def _synthesize(text: str, language: str = "en", fallback_text: str | None = None) -> tuple[bytes, bool]:
    # Warm persistent WinRT SpeechSynthesizer worker (en-IN Heera/Ravi) + small cache.
    if os.name != "nt":
        raise RuntimeError("Local speech synthesis requires Windows SpeechSynthesis.")
    global _tts_worker
    culture = {"hi": "hi-IN", "kn": "kn-IN"}.get(language, "en-IN")
    preferred_name = os.getenv("FRIDAY_TTS_VOICE", "Heera").strip() or "Heera"
    spoken = prepare_for_speech(text)
    fallback = prepare_for_speech(fallback_text) if fallback_text else ""
    cache_key = (spoken, culture, preferred_name)
    if cache_key in _tts_cache:
        return _tts_cache[cache_key]

    with _tts_lock:
        if cache_key in _tts_cache:
            return _tts_cache[cache_key]
        if _tts_worker is None or _tts_worker.poll() is not None:
            _tts_worker = subprocess.Popen(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", _TTS_WORKER_SCRIPT],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8",
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        worker = _tts_worker
        with tempfile.TemporaryDirectory() as directory:
            out_path = Path(directory) / "speech.wav"
            payload = json.dumps({
                "text": spoken,
                "fallback": fallback,
                "culture": culture,
                "voice": preferred_name,
                "out": str(out_path),
            }, ensure_ascii=False)
            try:
                assert worker.stdin is not None and worker.stdout is not None
                worker.stdin.write(payload + "\n")
                worker.stdin.flush()
                line = worker.stdout.readline()
                if not line:
                    raise RuntimeError("Speech synthesis worker exited.")
                reply = json.loads(line)
                if not reply.get("ok"):
                    raise RuntimeError(reply.get("error") or "Speech synthesis failed.")
                result = (out_path.read_bytes(), bool(reply.get("fallback")))
            except Exception:
                try:
                    worker.kill()
                    worker.wait(timeout=3)
                except Exception:
                    pass
                _tts_worker = None
                raise
        if len(_tts_cache) >= 32:
            _tts_cache.pop(next(iter(_tts_cache)))
        _tts_cache[cache_key] = result
        return result


@app.post("/console-api/speech")
def speech(payload: SpeechRequest):
    try:
        result = (
            _synthesize(payload.text)
            if payload.language == "en"
            else _synthesize(payload.text, payload.language, payload.fallback_text)
        )
        if isinstance(result, tuple):
            audio, used_fallback = result
        else:
            audio, used_fallback = result, False
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        raise HTTPException(503, "Local speech output is unavailable. Check the Windows voice installed for the selected language.") from exc
    headers = {"Cache-Control": "no-store"}
    if used_fallback:
        headers["X-Friday-Voice-Fallback"] = "1"
    return Response(audio, media_type="audio/wav", headers=headers)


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
