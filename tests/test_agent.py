"""Unit tests for the Friday agent loop, tools, and trace logger using a stubbed model."""

from __future__ import annotations

import io
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from agent import loop as agent_loop
from agent import tools as agent_tools
from agent.loop import MAX_STEPS, SYSTEM_PROMPT, ModelResponse, ToolCallRequest, run_agent


def _last_tool_payloads(messages: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Index tool result JSON payloads by the tool name that produced them."""
    id_to_name: dict[str, str] = {}
    payloads: dict[str, list[dict[str, Any]]] = {}
    for msg in messages:
        if msg.get("role") == "assistant":
            for tc in msg.get("tool_calls") or []:
                id_to_name[tc["id"]] = tc["function"]["name"]
        elif msg.get("role") == "tool":
            name = id_to_name[msg["tool_call_id"]]
            payloads.setdefault(name, []).append(json.loads(msg["content"]))
    return payloads


def _make_grounded_route_stub(origin_query: str, dest_query: str) -> Any:
    """Stubbed model that follows tool results strictly without hardcoded fares or IDs."""

    def stub(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelResponse:
        del tools
        results = _last_tool_payloads(messages)
        lookups = results.get("station_lookup", [])

        if len(lookups) == 0:
            return ModelResponse(
                tool_calls=[
                    ToolCallRequest(
                        id="call_1",
                        name="station_lookup",
                        arguments={"text": origin_query},
                    )
                ],
                model="stub-model",
            )

        if lookups[0].get("error") or lookups[0].get("ambiguous"):
            return ModelResponse(
                content=(
                    f"I could not uniquely identify '{origin_query}'. "
                    "Which Namma Metro station did you mean? "
                    "Times are approximate. Fare chart date: 14 Feb 2025."
                ),
                model="stub-model",
            )

        if len(lookups) == 1:
            return ModelResponse(
                tool_calls=[
                    ToolCallRequest(
                        id="call_2",
                        name="station_lookup",
                        arguments={"text": dest_query},
                    )
                ],
                model="stub-model",
            )

        if lookups[1].get("error") or lookups[1].get("ambiguous"):
            candidates = [c["stop_name"] for c in lookups[1].get("candidates", [])]
            hint = f" Candidates: {', '.join(candidates)}." if candidates else ""
            return ModelResponse(
                content=(
                    f"I could not uniquely identify '{dest_query}'.{hint} "
                    "Which Namma Metro station did you mean? "
                    "Times are approximate. Fare chart date: 14 Feb 2025."
                ),
                model="stub-model",
            )

        routes = results.get("plan_route", [])
        if not routes:
            origin_id = lookups[0]["candidates"][0]["stop_id"]
            dest_id = lookups[1]["candidates"][0]["stop_id"]
            return ModelResponse(
                tool_calls=[
                    ToolCallRequest(
                        id="call_3",
                        name="plan_route",
                        arguments={"origin_id": origin_id, "dest_id": dest_id},
                    )
                ],
                model="stub-model",
            )

        route = routes[0]
        if route.get("error"):
            return ModelResponse(
                content=(
                    f"Could not plan a route: {route['error']} "
                    "Fare unavailable. Times are approximate. Fare chart date: 14 Feb 2025."
                ),
                model="stub-model",
            )

        fares = results.get("get_fare", [])
        if not fares:
            return ModelResponse(
                tool_calls=[
                    ToolCallRequest(
                        id="call_4",
                        name="get_fare",
                        arguments={
                            "stations_travelled": route["stations_travelled"],
                            "same_station": False,
                        },
                    )
                ],
                model="stub-model",
            )

        fare_result = fares[0]
        leg_text = " -> ".join(
            f"{leg['line']} ({leg['from_station_name']} to {leg['to_station_name']}, {leg['stations_in_leg']} stations)"
            for leg in route["legs"]
        )
        if fare_result.get("fare_rs") is None or fare_result.get("error"):
            fare_text = "fare unavailable"
        else:
            fare_text = f"₹{fare_result['fare_rs']}"

        return ModelResponse(
            content=(
                f"Route: {leg_text}. "
                f"Stations travelled: {route['stations_travelled']}. "
                f"Base fare: {fare_text}. "
                "Times are approximate. Fare chart date: 14 Feb 2025."
            ),
            model="stub-model",
        )

    return stub


def test_unknown_station_asks_clarifying_question_without_guessing(tmp_path: Path) -> None:
    """An unknown station returns a clarifying question and never calls plan_route or get_fare."""
    stub = _make_grounded_route_stub("Atlantis Central", "Delta Bommasandra")

    result = run_agent(
        "How do I go from Atlantis Central to Delta Bommasandra?",
        model_fn=stub,
        trace_dir=tmp_path,
    )

    called_tools = [event.tool_name for event in result.trace.events]
    assert called_tools == ["station_lookup"]
    assert result.trace.events[0].result["candidates"] == []
    assert result.trace.events[0].result["error"] is not None
    assert "?" in result.answer
    assert result.trace_path.is_file()


def test_route_question_calls_tools_in_order_and_uses_tool_fare(tmp_path: Path) -> None:
    """Route question calls station_lookup -> plan_route -> get_fare and cites tool fare."""
    stub = _make_grounded_route_stub("SG Palya", "Delta Bommasandra")

    result = run_agent(
        "SG Palya to Delta Bommasandra",
        model_fn=stub,
        trace_dir=tmp_path,
    )

    called_tools = [event.tool_name for event in result.trace.events]
    assert called_tools == [
        "station_lookup",
        "station_lookup",
        "plan_route",
        "get_fare",
    ]

    fare_event = result.trace.events[-1]
    fare_from_tool = fare_event.result["fare_rs"]
    assert isinstance(fare_from_tool, int)
    assert f"₹{fare_from_tool}" in result.answer
    assert "approximate" in result.answer.lower()
    assert "14 Feb 2025" in result.answer

    trace_json = json.loads(result.trace_path.read_text(encoding="utf-8"))
    assert len(trace_json["tool_calls"]) == 4
    assert all(
        {"timestamp", "tool_name", "arguments", "result"}.issubset(call.keys())
        for call in trace_json["tool_calls"]
    )


def test_final_answer_tracks_tool_fare_not_model_constant(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Changing the tool-returned fare changes the answer, proving no hardcoded model fare."""
    sentinel_fare = 123
    real_entry = agent_tools._TOOL_REGISTRY["get_fare"]

    def fake_get_fare(stations_travelled: int, same_station: bool = False) -> agent_tools.GetFareOutput:
        return agent_tools.GetFareOutput(
            stations_travelled=stations_travelled,
            same_station=same_station,
            fare_rs=sentinel_fare,
            fare_chart_date="2025-02-14",
            source_file="stub.csv",
        )

    monkeypatch.setitem(agent_tools._TOOL_REGISTRY, "get_fare", (real_entry[0], fake_get_fare))

    stub = _make_grounded_route_stub("SG Palya", "Delta Bommasandra")
    result = run_agent(
        "SG Palya to Delta Bommasandra",
        model_fn=stub,
        trace_dir=tmp_path,
    )

    assert f"₹{sentinel_fare}" in result.answer
    assert result.trace.events[-1].result["fare_rs"] == sentinel_fare


def test_missing_fare_reports_fare_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When get_fare returns no fare, the answer says 'fare unavailable'."""
    real_entry = agent_tools._TOOL_REGISTRY["get_fare"]

    def no_fare(stations_travelled: int, same_station: bool = False) -> agent_tools.GetFareOutput:
        return agent_tools.GetFareOutput(
            stations_travelled=stations_travelled,
            same_station=same_station,
            fare_rs=None,
            error="Fare CSV not found.",
        )

    monkeypatch.setitem(agent_tools._TOOL_REGISTRY, "get_fare", (real_entry[0], no_fare))

    stub = _make_grounded_route_stub("SG Palya", "Delta Bommasandra")
    result = run_agent(
        "SG Palya to Delta Bommasandra",
        model_fn=stub,
        trace_dir=tmp_path,
    )

    assert "fare unavailable" in result.answer.lower()


def test_loop_stops_at_max_steps(tmp_path: Path) -> None:
    """A model that keeps calling tools stops cleanly at MAX_STEPS (8)."""

    def looping_stub(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelResponse:
        del messages, tools
        return ModelResponse(
            tool_calls=[
                ToolCallRequest(
                    id="loop_call",
                    name="station_lookup",
                    arguments={"text": "SG Palya"},
                )
            ],
            model="stub-model",
        )

    result = run_agent("Loop test", model_fn=looping_stub, trace_dir=tmp_path)
    assert result.steps == MAX_STEPS == 8
    assert result.hit_step_limit is True
    assert len(result.trace.events) == MAX_STEPS
    assert result.trace_path.is_file()


def test_system_prompt_contains_required_rules() -> None:
    """System prompt contains all required grounding and citation guardrails."""
    lowered = SYSTEM_PROMPT.lower()
    assert "tool results" in lowered
    assert "memory" in lowered
    assert "fare unavailable" in lowered
    assert "approximate" in lowered
    assert "14 feb 2025" in lowered


def test_missing_openai_api_key_raises_naming_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing OPENAI_API_KEY raises an error that names the variable."""
    monkeypatch.setattr(agent_loop, "load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.setenv("FRIDAY_PROVIDER", "openai")
    monkeypatch.setenv("FRIDAY_MODEL", "openai-test-model")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    def fail_if_called(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("urlopen must not be called when OPENAI_API_KEY is missing")

    monkeypatch.setattr(urllib.request, "urlopen", fail_if_called)

    with pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
        agent_loop.call_model([{"role": "user", "content": "hi"}], [])


def test_missing_friday_model_raises_without_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing FRIDAY_MODEL raises an error and does not fall back to a default."""
    monkeypatch.setattr(agent_loop, "load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.setenv("FRIDAY_PROVIDER", "openai")
    monkeypatch.delenv("FRIDAY_MODEL", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "fake-test-key")

    with pytest.raises(RuntimeError, match="FRIDAY_MODEL"):
        agent_loop.get_model_name()

    with pytest.raises(RuntimeError, match="FRIDAY_MODEL"):
        agent_loop.call_model([{"role": "user", "content": "hi"}], [])

    monkeypatch.setenv("FRIDAY_MODEL", "custom-test-model")
    assert agent_loop.get_model_name() == "custom-test-model"


def test_call_model_uses_openai_endpoint_without_sending_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """call_model targets the fixed OpenAI chat completions endpoint."""
    monkeypatch.setattr(agent_loop, "load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.setenv("FRIDAY_PROVIDER", "openai")
    monkeypatch.setenv("FRIDAY_MODEL", "openai-test-model")
    monkeypatch.setenv("OPENAI_API_KEY", "fake-test-key")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://attacker.example.com/v1")

    captured: dict[str, Any] = {}

    class _FakeResponse:
        def __enter__(self) -> _FakeResponse:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(
                {
                    "model": "openai-test-model",
                    "choices": [{"message": {"content": "ok"}}],
                }
            ).encode("utf-8")

    def fake_urlopen(request: urllib.request.Request, timeout: int = 60) -> _FakeResponse:
        del timeout
        captured["url"] = request.full_url
        return _FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    response = agent_loop.call_model([{"role": "user", "content": "hi"}], [])
    assert captured["url"] == "https://api.openai.com/v1/chat/completions"
    assert captured["url"].startswith(agent_loop.OPENAI_BASE_URL)
    assert response.content == "ok"


def test_api_key_never_appears_in_exceptions_or_trace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OPENAI_API_KEY never leaks into exception messages, causes, or trace files."""
    secret_key = "fake-openai-secret-do-not-leak-98765"
    monkeypatch.setattr(agent_loop, "load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.setenv("FRIDAY_PROVIDER", "openai")
    monkeypatch.setenv("FRIDAY_MODEL", "openai-test-model")
    monkeypatch.setenv("OPENAI_API_KEY", secret_key)

    def raise_http_error(request: urllib.request.Request, timeout: int = 60) -> Any:
        del timeout
        raise urllib.error.HTTPError(
            request.full_url,
            500,
            f"error echoing {secret_key}",
            hdrs=None,  # type: ignore[arg-type]
            fp=io.BytesIO(b""),
        )

    monkeypatch.setattr(urllib.request, "urlopen", raise_http_error)
    with pytest.raises(RuntimeError) as http_exc:
        agent_loop.call_model([{"role": "user", "content": "hi"}], [])
    assert secret_key not in str(http_exc.value)
    assert http_exc.value.__cause__ is None

    def raise_url_error(request: urllib.request.Request, timeout: int = 60) -> Any:
        del request, timeout
        raise urllib.error.URLError(f"connection failed with key {secret_key}")

    monkeypatch.setattr(urllib.request, "urlopen", raise_url_error)
    with pytest.raises(RuntimeError) as url_exc:
        agent_loop.call_model([{"role": "user", "content": "hi"}], [])
    assert secret_key not in str(url_exc.value)
    assert url_exc.value.__cause__ is None

    stub = _make_grounded_route_stub("SG Palya", "Delta Bommasandra")
    result = run_agent(
        "SG Palya to Delta Bommasandra",
        model_fn=stub,
        trace_dir=tmp_path,
    )
    assert secret_key not in result.trace_path.read_text(encoding="utf-8")


def test_final_answer_format_interchange_pluralisation_and_discount_note(
    tmp_path: Path,
) -> None:
    """Final answer is built from tool results with interchange, grammar, and discount note."""
    base_stub = _make_grounded_route_stub("SG Palya", "Delta Bommasandra")

    def stub_with_wrong_model_text(
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> ModelResponse:
        resp = base_stub(messages, tools)
        if not resp.tool_calls:
            # Even if the model tries to write an invented fare, loop builds the answer from tools.
            return ModelResponse(content="Base fare: ₹999 from memory.", model="stub-model")
        return resp

    result = run_agent(
        "SG Palya to Delta Bommasandra",
        model_fn=stub_with_wrong_model_text,
        trace_dir=tmp_path,
    )

    lines = result.answer.splitlines()
    assert lines == [
        "Board Pink at S.G. Palya (Suddagunte Palya). Ride 1 station to Jayadeva Hospital.",
        "Change at Jayadeva Hospital to Yellow. Ride 13 stations to Delta Electronics Bommasandra.",
        "Stations travelled: 14. Base fare: ₹60 (before smart card or NCMC discounts). "
        "Times are approximate. Fare chart date: 14 Feb 2025.",
    ]
    assert "₹999" not in result.answer
    assert "1 stations" not in result.answer
    assert "Change at Jayadeva Hospital to Yellow." in result.answer
    assert "before smart card or NCMC discounts" in result.answer


def test_sg_palya_golden_makes_at_most_four_tool_calls(tmp_path: Path) -> None:
    """Golden SG Palya route completes in at most 4 tool calls in sequence."""
    stub = _make_grounded_route_stub("SG Palya", "Delta Bommasandra")

    result = run_agent(
        "SG Palya to Delta Bommasandra",
        model_fn=stub,
        trace_dir=tmp_path,
    )

    assert len(result.trace.events) <= 4
    assert [event.tool_name for event in result.trace.events] == [
        "station_lookup",
        "station_lookup",
        "plan_route",
        "get_fare",
    ]


def test_reasoning_effort_only_for_openai_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenAI payload sets reasoning_effort='none'; Gemini payload omits it."""
    monkeypatch.setattr(agent_loop, "load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.setenv("FRIDAY_MODEL", "test-model")
    monkeypatch.setenv("OPENAI_API_KEY", "fake-openai-key")
    monkeypatch.setenv("GEMINI_API_KEY", "fake-gemini-key")

    captured: list[tuple[str, dict[str, Any]]] = []

    class _FakeResponse:
        def __enter__(self) -> _FakeResponse:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(
                {
                    "model": "test-model",
                    "choices": [{"message": {"content": "ok"}}],
                }
            ).encode("utf-8")

    def fake_urlopen(request: urllib.request.Request, timeout: int = 60) -> _FakeResponse:
        del timeout
        assert request.data is not None
        captured.append((request.full_url, json.loads(request.data.decode("utf-8"))))
        return _FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    monkeypatch.setenv("FRIDAY_PROVIDER", "openai")
    agent_loop.call_model([{"role": "user", "content": "hi"}], [])

    monkeypatch.setenv("FRIDAY_PROVIDER", "gemini")
    agent_loop.call_model([{"role": "user", "content": "hi"}], [])

    assert len(captured) == 2
    openai_url, openai_payload = captured[0]
    gemini_url, gemini_payload = captured[1]

    assert openai_url == "https://api.openai.com/v1/chat/completions"
    assert openai_payload["reasoning_effort"] == "none"

    assert gemini_url == (
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
    )
    assert "reasoning_effort" not in gemini_payload


@pytest.mark.parametrize(
    ("provider", "key_env"),
    [("openai", "OPENAI_API_KEY"), ("gemini", "GEMINI_API_KEY")],
)
def test_request_body_never_contains_api_key(
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    key_env: str,
) -> None:
    """The JSON request body sent to either provider never includes the API key."""
    secret_key = "fake-secret-body-check-4321"
    monkeypatch.setattr(agent_loop, "load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.setenv("FRIDAY_PROVIDER", provider)
    monkeypatch.setenv("FRIDAY_MODEL", "test-model")
    monkeypatch.setenv(key_env, secret_key)

    captured_bodies: list[str] = []

    class _FakeResponse:
        def __enter__(self) -> _FakeResponse:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def read(self) -> bytes:
            return json.dumps(
                {
                    "model": "test-model",
                    "choices": [{"message": {"content": "ok"}}],
                }
            ).encode("utf-8")

    def fake_urlopen(request: urllib.request.Request, timeout: int = 60) -> _FakeResponse:
        del timeout
        assert request.data is not None
        captured_bodies.append(request.data.decode("utf-8"))
        return _FakeResponse()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)

    agent_loop.call_model([{"role": "user", "content": "hi"}], [])
    assert len(captured_bodies) == 1
    assert secret_key not in captured_bodies[0]


def test_unset_friday_provider_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """Unset FRIDAY_PROVIDER raises RuntimeError listing valid providers."""
    monkeypatch.setattr(agent_loop, "load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.delenv("FRIDAY_PROVIDER", raising=False)

    with pytest.raises(RuntimeError) as exc_info:
        agent_loop.get_provider()

    message = str(exc_info.value)
    assert "FRIDAY_PROVIDER" in message
    assert "gemini" in message
    assert "openai" in message


def test_empty_friday_provider_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """Empty FRIDAY_PROVIDER raises RuntimeError listing valid providers."""
    monkeypatch.setattr(agent_loop, "load_dotenv", lambda *args, **kwargs: False)
    monkeypatch.setenv("FRIDAY_PROVIDER", "")

    with pytest.raises(RuntimeError) as exc_info:
        agent_loop.get_provider()

    message = str(exc_info.value)
    assert "FRIDAY_PROVIDER" in message
    assert "gemini" in message
    assert "openai" in message


def test_get_fare_trace_records_same_station_explicitly(tmp_path: Path) -> None:
    """Recorded get_fare arguments always include same_station=False for the route flow."""
    base_stub = _make_grounded_route_stub("SG Palya", "Delta Bommasandra")

    def stub_omitting_same_station(
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> ModelResponse:
        resp = base_stub(messages, tools)
        if resp.tool_calls and resp.tool_calls[0].name == "get_fare":
            tc = resp.tool_calls[0]
            return ModelResponse(
                tool_calls=[
                    ToolCallRequest(
                        id=tc.id,
                        name=tc.name,
                        arguments={"stations_travelled": tc.arguments["stations_travelled"]},
                    )
                ],
                model=resp.model,
            )
        return resp

    result = run_agent(
        "SG Palya to Delta Bommasandra",
        model_fn=stub_omitting_same_station,
        trace_dir=tmp_path,
    )

    trace_json = json.loads(result.trace_path.read_text(encoding="utf-8"))
    fare_call = trace_json["tool_calls"][-1]
    assert fare_call["tool_name"] == "get_fare"
    assert "same_station" in fare_call["arguments"]
    assert fare_call["arguments"]["same_station"] is False
