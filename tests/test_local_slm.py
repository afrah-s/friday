"""Stubbed tests for local Ollama SLM extraction and tool orchestration."""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from agent import local_slm
from agent.local_slm import ExtractedQuery, extract_with_ollama, run_local_agent


def test_local_route_runs_four_tools_and_formats_answer(tmp_path: Path) -> None:
    """Extracted origin/dest run station_lookup -> plan_route -> get_fare with same_station=False."""

    def stub_extract(question: str) -> tuple[ExtractedQuery, str]:
        assert "Bommasandra" in question
        return (
            ExtractedQuery(
                intent="route",
                origin="SG Palya",
                destination="Delta Bommasandra",
            ),
            "qwen3:1.7b",
        )

    result = run_local_agent(
        "How do I reach Delta Bommasandra from SG Palya?",
        extract_fn=stub_extract,
        trace_dir=tmp_path,
    )

    assert [e.tool_name for e in result.trace.events] == [
        "station_lookup",
        "station_lookup",
        "plan_route",
        "get_fare",
    ]
    assert result.trace.events[-1].arguments == {
        "stations_travelled": 14,
        "same_station": False,
    }
    assert result.answer.splitlines() == [
        "Board Pink at S.G. Palya (Suddagunte Palya). Ride 1 station to Jayadeva Hospital.",
        "Change at Jayadeva Hospital to Yellow. Ride 13 stations to Delta Electronics Bommasandra.",
        "Stations travelled: 14. Base fare: ₹60 (before smart card or NCMC discounts). "
        "Times are approximate. Fare chart date: 14 Feb 2025.",
    ]
    assert result.trace_path.is_file()


def test_unknown_station_asks_clarifying_question_without_routing(tmp_path: Path) -> None:
    """Unknown station stops after station_lookup and asks for clarification."""

    def stub_extract(question: str) -> tuple[ExtractedQuery, str]:
        del question
        return (
            ExtractedQuery(
                intent="route",
                origin="Atlantis Central",
                destination="Bommasandra",
            ),
            "qwen3:1.7b",
        )

    result = run_local_agent(
        "Atlantis Central to Bommasandra",
        extract_fn=stub_extract,
        trace_dir=tmp_path,
    )

    assert [e.tool_name for e in result.trace.events] == ["station_lookup"]
    assert "?" in result.answer
    assert "Atlantis Central" in result.answer


def test_ambiguous_station_lists_candidates_without_routing(tmp_path: Path) -> None:
    """Ambiguous station lists all candidates and never calls plan_route."""

    def stub_extract(question: str) -> tuple[ExtractedQuery, str]:
        del question
        return (
            ExtractedQuery(
                intent="route",
                origin="Indiranagar",
                destination="Kadugodi",
            ),
            "qwen3:1.7b",
        )

    result = run_local_agent(
        "How do I get to Kadugodi from Indiranagar?",
        extract_fn=stub_extract,
        trace_dir=tmp_path,
    )

    assert [e.tool_name for e in result.trace.events] == [
        "station_lookup",
        "station_lookup",
    ]
    assert "Kadugodi Tree Park" in result.answer
    assert "Whitefield (Kadugodi)" in result.answer
    assert "?" in result.answer


def test_unknown_intent_makes_no_tool_calls(tmp_path: Path) -> None:
    """Non-route questions make zero tool calls and prompt for two stations."""

    def stub_extract(question: str) -> tuple[ExtractedQuery, str]:
        del question
        return (
            ExtractedQuery(intent="unknown", origin=None, destination=None),
            "qwen3:1.7b",
        )

    result = run_local_agent(
        "What is the weather today?",
        extract_fn=stub_extract,
        trace_dir=tmp_path,
    )

    assert result.trace.events == []
    assert "two stations" in result.answer.lower()
    assert "14 Feb 2025" in result.answer


def test_extract_with_ollama_payload_and_invalid_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sends think=false with JSON schema to localhost Ollama and rejects invalid JSON."""
    captured: dict[str, Any] = {}
    reply_content = json.dumps(
        {"intent": "route", "origin": "SG Palya", "destination": "Bommasandra"}
    )

    class _FakeResp:
        def __enter__(self) -> _FakeResp:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(
                {"model": "qwen3:1.7b", "message": {"content": reply_content}}
            ).encode("utf-8")

    def fake_urlopen(req: urllib.request.Request, timeout: int = 120) -> _FakeResp:
        del timeout
        captured["url"] = req.full_url
        assert req.data is not None
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _FakeResp()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("FRIDAY_LOCAL_MODEL", "qwen3:1.7b")

    extracted, model = extract_with_ollama("SG Palya to Bommasandra")
    assert captured["url"] == local_slm.OLLAMA_CHAT_URL
    assert captured["body"]["think"] is False
    assert captured["body"]["stream"] is False
    assert extracted.intent == "route"
    assert model == "qwen3:1.7b"

    reply_content = "not-json"
    with pytest.raises(RuntimeError, match="invalid structured output"):
        extract_with_ollama("SG Palya to Bommasandra")


def test_fuzzy_station_match_handles_stt_typos_and_rejects_unknown(
    tmp_path: Path,
) -> None:
    """Strict fuzzy fallback resolves clear STT typos and notes the match in the answer."""
    def stub_extract(question: str) -> tuple[ExtractedQuery, str]:
        del question
        return (
            ExtractedQuery(
                intent="route",
                origin="Indira Nager",
                destination="Boma Sandra",
            ),
            "qwen3:1.7b",
        )

    result = run_local_agent(
        "Indira Nager to Boma Sandra",
        extract_fn=stub_extract,
        trace_dir=tmp_path,
    )

    assert 'Matched "Indira Nager" to Indiranagar.' in result.answer
    assert 'Matched "Boma Sandra" to Delta Electronics Bommasandra.' in result.answer
    assert any(e.tool_name == "fuzzy_station_match" for e in result.trace.events)
    assert any(e.tool_name == "plan_route" for e in result.trace.events)

    unknown = local_slm._fuzzy_station_match("Atlantis Central")
    assert unknown["candidates"] == []


def test_prepare_for_speech_strips_disclaimers_and_formats_rupees() -> None:
    """Spoken output drops disclaimers and reads ₹ as rupees."""
    from voice.tts import prepare_for_speech

    text = (
        "Board Pink at S.G. Palya. Ride 1 station to Jayadeva Hospital.\n"
        "Base fare: ₹60 (before smart card or NCMC discounts). "
        "Times are approximate. Fare chart date: 14 Feb 2025."
    )
    spoken = prepare_for_speech(text)
    assert "60 rupees" in spoken
    assert "₹" not in spoken
    assert "Times are approximate" not in spoken
    assert "Fare chart date" not in spoken
