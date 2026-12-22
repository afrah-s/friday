"""Local offline SLM route extractor using Ollama structured JSON output."""

from __future__ import annotations

import difflib
import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from dotenv import load_dotenv
from pydantic import BaseModel, ValidationError

from agent.loop import FARE_CHART_DATE_LABEL, AgentResult, format_route_answer
from agent.tools import execute_tool
from agent.trace import TraceLogger
from core.gtfs_loader import load_gtfs
from core.stations import normalise_name

FUZZY_MIN_SCORE = 0.72
FUZZY_MIN_GAP = 0.08

OLLAMA_CHAT_URL = "http://127.0.0.1:11434/api/chat"
DEFAULT_LOCAL_MODEL = "qwen3:1.7b"
LOCAL_MODEL_ENV_VAR = "FRIDAY_LOCAL_MODEL"
ENV_FILE = Path(__file__).resolve().parent.parent / ".env"

EXTRACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": ["route", "unknown"]},
        "origin": {"type": ["string", "null"]},
        "destination": {"type": ["string", "null"]},
    },
    "required": ["intent", "origin", "destination"],
}

EXTRACTION_PROMPT = (
    "You extract metro journey fields from a Bengaluru Namma Metro user message.\n"
    "Rules:\n"
    "- If the user asks about travelling between two stations (route, directions, interchanges, or fare), set intent='route'.\n"
    "- Otherwise set intent='unknown', origin=null, destination=null.\n"
    "- origin is where the journey STARTS (often after 'from').\n"
    "- destination is where the journey ENDS (often after 'to' or 'reach').\n"
    "- Pay close attention to reversed phrasing: 'reach B from A' means origin='A', destination='B'.\n"
    "- Copy station names verbatim from the user message. Never invent, expand, or correct station names."
)


class ExtractedQuery(BaseModel):
    """Structured output extracted by the local SLM."""

    intent: Literal["route", "unknown"]
    origin: str | None = None
    destination: str | None = None


ExtractFn = Callable[[str], tuple[ExtractedQuery, str]]


def get_local_model_name() -> str:
    """Load .env (if present) and return the local Ollama model name."""
    load_dotenv(ENV_FILE, override=False)
    return os.getenv(LOCAL_MODEL_ENV_VAR, "").strip() or DEFAULT_LOCAL_MODEL


def extract_with_ollama(question: str, *, language: str = "en") -> tuple[ExtractedQuery, str]:
    """Call local Ollama once with structured JSON output and think=false."""
    model = get_local_model_name()
    payload = {
        "model": model,
        "stream": False,
        "think": False,
        "format": EXTRACTION_SCHEMA,
        "options": {"temperature": 0, "num_ctx": 1024, "num_predict": 128},
        "messages": [
            {"role": "system", "content": EXTRACTION_PROMPT if language == "en" else (
                "Extract a Bengaluru Metro journey from the user's Hindi or Kannada message. "
                "Return intent route with origin and destination, or unknown with null fields. "
                "Transliterate station names into Latin-script English spelling. "
                "Preserve the station identity and never invent a station."
            )},
            {"role": "user", "content": question},
        ],
    }
    request = urllib.request.Request(
        OLLAMA_CHAT_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Ollama request failed with HTTP {exc.code}.") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(
            f"Could not reach local Ollama at {OLLAMA_CHAT_URL}: {exc.reason}"
        ) from None
    except TimeoutError:
        raise RuntimeError("Local Ollama request timed out.") from None

    raw_content = (body.get("message") or {}).get("content", "")
    if not isinstance(raw_content, str) or not raw_content.strip():
        raise RuntimeError("Local Ollama returned an empty response.")

    try:
        parsed_dict = json.loads(raw_content)
        extracted = ExtractedQuery.model_validate(parsed_dict)
    except (json.JSONDecodeError, ValidationError) as exc:
        raise RuntimeError(f"Local Ollama returned invalid structured output: {exc}") from None

    return extracted, str(body.get("model") or model)


@lru_cache(maxsize=1)
def _parent_station_variants() -> tuple[tuple[str, str, tuple[str, ...]], ...]:
    """Load (stop_id, stop_name, normalised_compact_variants) from GTFS stops.txt."""
    gtfs = load_gtfs()
    items: list[tuple[str, str, tuple[str, ...]]] = []
    for stop in gtfs.stops:
        if stop.get("location_type", "").strip() != "1":
            continue
        stop_id = stop["stop_id"]
        stop_name = stop["stop_name"].strip()
        raw_parts = [p.strip() for p in stop_name.split(",") if p.strip()]
        base = stop_name.split("(")[0].strip()
        candidates = {stop_name, base, raw_parts[-1]}
        if "(" in stop_name and ")" in stop_name:
            candidates.add(stop_name[stop_name.find("(") + 1 : stop_name.find(")")].strip())
        # Include short name without corporate prefixes (e.g. "Bommasandra").
        for word_prefix in ("Delta Electronics ", "Infosys Foundation ", "Biocon "):
            if base.startswith(word_prefix):
                candidates.add(base[len(word_prefix) :].strip())
        compact = tuple(
            sorted(
                {
                    normalise_name(c).replace(" ", "")
                    for c in candidates
                    if normalise_name(c)
                }
            )
        )
        items.append((stop_id, stop_name, compact))
    return tuple(items)


def _fuzzy_station_match(raw_name: str) -> dict[str, Any]:
    """Return a high-confidence fuzzy match (or ambiguity) for STT/spelling typos."""
    query_compact = normalise_name(raw_name).replace(" ", "")
    if len(query_compact) < 4:
        return {"candidates": [], "ambiguous": False, "error": f"No match for {raw_name!r}."}

    scored: list[tuple[float, str, str]] = []
    for stop_id, stop_name, variants in _parent_station_variants():
        best = max(
            difflib.SequenceMatcher(None, query_compact, variant).ratio()
            for variant in variants
        )
        if best >= FUZZY_MIN_SCORE:
            scored.append((best, stop_id, stop_name))

    if not scored:
        return {"candidates": [], "ambiguous": False, "error": f"No match for {raw_name!r}."}

    scored.sort(key=lambda item: item[0], reverse=True)
    top_score, top_id, top_name = scored[0]
    if len(scored) > 1 and (top_score - scored[1][0]) < FUZZY_MIN_GAP:
        close = [
            {
                "stop_id": sid,
                "stop_name": sname,
                "match_type": "fuzzy",
                "score": round(score, 3),
                "ambiguous": True,
            }
            for score, sid, sname in scored
            if (top_score - score) < FUZZY_MIN_GAP
        ]
        return {"candidates": close, "ambiguous": True, "error": None}

    return {
        "candidates": [
            {
                "stop_id": top_id,
                "stop_name": top_name,
                "match_type": "fuzzy",
                "score": round(top_score, 3),
                "ambiguous": False,
            }
        ],
        "ambiguous": False,
        "error": None,
    }


def _resolve_station_with_fuzzy(
    raw_name: str,
    trace: TraceLogger,
    notes: list[str],
) -> tuple[dict[str, Any], bool]:
    """Run station_lookup, falling back to strict fuzzy matching only on empty results."""
    args = {"text": raw_name}
    result = execute_tool("station_lookup", args)
    trace.record("station_lookup", args, result)

    if not result.get("error"):
        return result, False

    fuzzy = _fuzzy_station_match(raw_name)
    if not fuzzy.get("candidates"):
        return result, False

    trace.record("fuzzy_station_match", args, fuzzy)
    if not fuzzy.get("ambiguous"):
        matched_name = fuzzy["candidates"][0]["stop_name"]
        notes.append(f'Matched "{raw_name}" to {matched_name}.')
    return fuzzy, True


def _clarify_station_message(raw_name: str, result: dict[str, Any]) -> str:
    candidates = result.get("candidates") or []
    if result.get("ambiguous") and candidates:
        names = ", ".join(
            f"{c['stop_name']} ({c['stop_id']})" for c in candidates
        )
        return (
            f"Multiple stations match '{raw_name}': {names}. "
            "Which one did you mean? "
            f"Times are approximate. Fare chart date: {FARE_CHART_DATE_LABEL}."
        )
    return (
        f"I could not find a Namma Metro station matching '{raw_name}'. "
        "Which station did you mean? "
        f"Times are approximate. Fare chart date: {FARE_CHART_DATE_LABEL}."
    )


def run_local_agent(
    question: str,
    *,
    extract_fn: ExtractFn | None = None,
    trace_dir: Path | str | None = None,
) -> AgentResult:
    """Extract origin/destination via local Ollama, then run verified Python tools."""
    extractor: ExtractFn = extract_fn if extract_fn is not None else extract_with_ollama
    trace = TraceLogger(trace_dir=trace_dir, question=question)

    extracted, model_name = extractor(question)
    origin_text = (extracted.origin or "").strip()
    dest_text = (extracted.destination or "").strip()

    if extracted.intent != "route" or not origin_text or not dest_text:
        answer = (
            "Please ask about a Namma Metro journey between two stations "
            "(for example, 'SG Palya to Bommasandra'). "
            f"Times are approximate. Fare chart date: {FARE_CHART_DATE_LABEL}."
        )
        trace_path = trace.write(final_answer=answer, model=model_name, hit_step_limit=False)
        return AgentResult(
            answer=answer,
            trace_path=trace_path,
            trace=trace,
            steps=1,
            model=model_name,
            hit_step_limit=False,
        )

    notes: list[str] = []
    origin_result, _ = _resolve_station_with_fuzzy(origin_text, trace, notes)
    if origin_result.get("error") or origin_result.get("ambiguous"):
        answer = _clarify_station_message(origin_text, origin_result)
        trace_path = trace.write(final_answer=answer, model=model_name, hit_step_limit=False)
        return AgentResult(
            answer=answer,
            trace_path=trace_path,
            trace=trace,
            steps=1,
            model=model_name,
            hit_step_limit=False,
        )

    dest_result, _ = _resolve_station_with_fuzzy(dest_text, trace, notes)
    if dest_result.get("error") or dest_result.get("ambiguous"):
        answer = _clarify_station_message(dest_text, dest_result)
        trace_path = trace.write(final_answer=answer, model=model_name, hit_step_limit=False)
        return AgentResult(
            answer=answer,
            trace_path=trace_path,
            trace=trace,
            steps=1,
            model=model_name,
            hit_step_limit=False,
        )

    origin_id = origin_result["candidates"][0]["stop_id"]
    dest_id = dest_result["candidates"][0]["stop_id"]

    route_args = {"origin_id": origin_id, "dest_id": dest_id}
    route_result = execute_tool("plan_route", route_args)
    trace.record("plan_route", route_args, route_result)
    if route_result.get("error"):
        answer = (
            f"Could not plan a route: {route_result['error']} "
            "Base fare: fare unavailable. "
            f"Times are approximate. Fare chart date: {FARE_CHART_DATE_LABEL}."
        )
        trace_path = trace.write(final_answer=answer, model=model_name, hit_step_limit=False)
        return AgentResult(
            answer=answer,
            trace_path=trace_path,
            trace=trace,
            steps=1,
            model=model_name,
            hit_step_limit=False,
        )

    fare_args = {
        "stations_travelled": route_result["stations_travelled"],
        "same_station": False,
    }
    fare_result = execute_tool("get_fare", fare_args)
    trace.record("get_fare", fare_args, fare_result)

    answer = format_route_answer(trace.events) or (
        "Base fare: fare unavailable. "
        f"Times are approximate. Fare chart date: {FARE_CHART_DATE_LABEL}."
    )
    if notes:
        answer = "\n".join(notes) + "\n" + answer
    trace_path = trace.write(final_answer=answer, model=model_name, hit_step_limit=False)
    return AgentResult(
        answer=answer,
        trace_path=trace_path,
        trace=trace,
        steps=1,
        model=model_name,
        hit_step_limit=False,
    )
