"""Agent loop connecting the LLM, Friday's three tools, and trace logging."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from agent.tools import TOOL_SCHEMAS, execute_tool
from agent.trace import TraceEvent, TraceLogger

MAX_STEPS = 8
FARE_CHART_DATE_LABEL = "14 Feb 2025"
MODEL_ENV_VAR = "FRIDAY_MODEL"
PROVIDER_ENV_VAR = "FRIDAY_PROVIDER"
OPENAI_BASE_URL = "https://api.openai.com/v1/"
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
PROVIDERS: dict[str, tuple[str, str]] = {
    "openai": ("OPENAI_API_KEY", OPENAI_BASE_URL),
    "gemini": ("GEMINI_API_KEY", GEMINI_BASE_URL),
}
ENV_FILE = Path(__file__).resolve().parent.parent / ".env"

SYSTEM_PROMPT = (
    "You are Friday, a Bengaluru Namma Metro assistant.\n"
    "Follow these rules strictly:\n"
    "1. Answer only from tool results (station_lookup, plan_route, get_fare).\n"
    "2. Never state a fare, station name, stop ID, route, interchange, or station count from memory. "
    "Never compute or estimate fares yourself.\n"
    "3. Call station_lookup for every station mentioned before planning a route. "
    "If a station is unknown or ambiguous, ask the user a clarifying question (listing any candidate stations) "
    "and do not guess a route.\n"
    "4. Call plan_route with resolved parent stop IDs, then call get_fare with stations_travelled from plan_route and same_station set to false.\n"
    "5. If a tool returns no fare (fare_rs is null or an error is returned), say \"fare unavailable\".\n"
    "6. Every answer must state that times are approximate and cite the fare chart date 14 Feb 2025."
)


@dataclass(frozen=True)
class ToolCallRequest:
    """A single tool call requested by the model."""

    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ModelResponse:
    """Normalised model output from call_model or a test stub."""

    content: str | None = None
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    model: str | None = None


@dataclass(frozen=True)
class AgentResult:
    """Result returned by run_agent."""

    answer: str
    trace_path: Path
    trace: TraceLogger
    steps: int
    model: str
    hit_step_limit: bool = False


ModelFn = Callable[[list[dict[str, Any]], list[dict[str, Any]]], ModelResponse]


def get_provider() -> str:
    """Load .env (if present) and return the configured provider ('gemini' or 'openai')."""
    load_dotenv(ENV_FILE, override=False)
    value = os.getenv(PROVIDER_ENV_VAR, "").strip().lower()
    if not value:
        raise RuntimeError(
            f"{PROVIDER_ENV_VAR} is not set. Set {PROVIDER_ENV_VAR} in your environment "
            "or uncommitted .env file to 'gemini' or 'openai'."
        )
    if value not in PROVIDERS:
        raise RuntimeError(
            f"Unsupported {PROVIDER_ENV_VAR}: {value!r}. Expected 'gemini' or 'openai'."
        )
    return value


def get_model_name() -> str:
    """Load .env (if present) and return the configured model name."""
    load_dotenv(ENV_FILE, override=False)
    value = os.getenv(MODEL_ENV_VAR, "").strip()
    if not value:
        raise RuntimeError(
            f"{MODEL_ENV_VAR} is not set. Set {MODEL_ENV_VAR} in your environment "
            "or uncommitted .env file to the exact model name for your provider."
        )
    return value


def call_model(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
) -> ModelResponse:
    """Send messages and tool schemas to the configured provider endpoint.

    Reads provider from FRIDAY_PROVIDER ('openai' or 'gemini'), model name from
    FRIDAY_MODEL, and the provider's API key from the environment or uncommitted
    .env file. Never falls back to a default model.
    """
    provider = get_provider()
    api_key_env_var, base_url = PROVIDERS[provider]
    model = get_model_name()
    api_key = os.getenv(api_key_env_var, "").strip()
    if not api_key:
        raise RuntimeError(
            f"{api_key_env_var} is not set. Add it to your environment or uncommitted .env file."
        )

    endpoint = f"{base_url.rstrip('/')}/chat/completions"

    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "tools": tools,
        "tool_choice": "auto",
    }
    if provider == "openai":
        payload["reasoning_effort"] = "none"
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Model request failed with HTTP {exc.code}.") from None
    except urllib.error.URLError as exc:
        safe_reason = str(exc.reason).replace(api_key, "[REDACTED]")
        raise RuntimeError(f"Model request failed: {safe_reason}") from None

    choices = body.get("choices") or []
    if not choices:
        raise RuntimeError("Model response contained no choices.")

    message = choices[0].get("message") or {}
    parsed_calls: list[ToolCallRequest] = []
    for raw_call in message.get("tool_calls") or []:
        func = raw_call.get("function") or {}
        raw_args = func.get("arguments", "{}")
        if isinstance(raw_args, str):
            try:
                args = json.loads(raw_args) if raw_args.strip() else {}
            except json.JSONDecodeError:
                args = {"__invalid_json__": raw_args}
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            args = {"__invalid_arguments__": raw_args}

        parsed_calls.append(
            ToolCallRequest(
                id=str(raw_call.get("id", "")),
                name=str(func.get("name", "")),
                arguments=args if isinstance(args, dict) else {"__invalid_arguments__": args},
            )
        )

    content = message.get("content")
    return ModelResponse(
        content=content if isinstance(content, str) else None,
        tool_calls=parsed_calls,
        model=str(body.get("model") or model),
    )


def _format_station_count(count: int) -> str:
    return "1 station" if count == 1 else f"{count} stations"


def _format_chart_date(iso_date: str | None) -> str:
    if not iso_date:
        return FARE_CHART_DATE_LABEL
    try:
        parsed = date.fromisoformat(iso_date)
    except ValueError:
        return iso_date
    return f"{parsed.day} {parsed.strftime('%b %Y')}"


def format_route_answer(events: list[TraceEvent]) -> str | None:
    """Build the final route answer strictly from recorded tool results.

    Returns None when no successful plan_route result is present (for example,
    when the agent is asking a clarifying question about an unknown or
    ambiguous station).
    """
    route_result: dict[str, Any] | None = None
    for event in reversed(events):
        if (
            event.tool_name == "plan_route"
            and not event.result.get("error")
            and event.result.get("legs")
        ):
            route_result = event.result
            break

    if route_result is None:
        return None

    total_stations = route_result["stations_travelled"]
    fare_result: dict[str, Any] | None = None
    for event in reversed(events):
        if (
            event.tool_name == "get_fare"
            and event.result.get("stations_travelled") == total_stations
        ):
            fare_result = event.result
            break
    if fare_result is None:
        for event in reversed(events):
            if event.tool_name == "get_fare":
                fare_result = event.result
                break

    lines: list[str] = []
    for idx, leg in enumerate(route_result["legs"]):
        ride_text = _format_station_count(leg["stations_in_leg"])
        if idx == 0:
            lines.append(
                f"Board {leg['line']} at {leg['from_station_name']}. "
                f"Ride {ride_text} to {leg['to_station_name']}."
            )
        else:
            lines.append(
                f"Change at {leg['from_station_name']} to {leg['line']}. "
                f"Ride {ride_text} to {leg['to_station_name']}."
            )

    if (
        fare_result is not None
        and fare_result.get("fare_rs") is not None
        and not fare_result.get("error")
    ):
        fare_clause = (
            f"Base fare: ₹{fare_result['fare_rs']} "
            "(before smart card or NCMC discounts)"
        )
    else:
        fare_clause = "Base fare: fare unavailable"

    chart_date = _format_chart_date(
        fare_result.get("fare_chart_date") if fare_result is not None else None
    )
    lines.append(
        f"Stations travelled: {total_stations}. "
        f"{fare_clause}. "
        f"Times are approximate. Fare chart date: {chart_date}."
    )
    return "\n".join(lines)


def run_agent(
    question: str,
    *,
    model_fn: ModelFn | None = None,
    trace_dir: Path | str | None = None,
    max_steps: int = MAX_STEPS,
) -> AgentResult:
    """Run the model <-> tool loop up to max_steps and write a JSON trace file."""
    if max_steps < 1:
        raise ValueError("max_steps must be at least 1.")

    invoke_model: ModelFn = model_fn if model_fn is not None else call_model
    trace = TraceLogger(trace_dir=trace_dir, question=question)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": question},
    ]

    active_model = get_model_name() if model_fn is None else "stub"
    for step in range(1, max_steps + 1):
        response = invoke_model(messages, TOOL_SCHEMAS)
        if response.model:
            active_model = response.model

        if response.tool_calls:
            messages.append(
                {
                    "role": "assistant",
                    "content": response.content,
                    "tool_calls": [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {
                                "name": tc.name,
                                "arguments": json.dumps(tc.arguments),
                            },
                        }
                        for tc in response.tool_calls
                    ],
                }
            )
            for tc in response.tool_calls:
                tool_args = dict(tc.arguments)
                if tc.name == "get_fare" and "same_station" not in tool_args:
                    tool_args["same_station"] = False
                result = execute_tool(tc.name, tool_args)
                trace.record(tc.name, tool_args, result)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": json.dumps(result),
                    }
                )
            continue

        tool_answer = format_route_answer(trace.events)
        if tool_answer is not None:
            answer = tool_answer
        else:
            answer = (response.content or "").strip()
            if not answer:
                answer = (
                    "Unable to produce an answer from the tool results. "
                    "Fare unavailable. Times are approximate. Fare chart date: 14 Feb 2025."
                )
        trace_path = trace.write(final_answer=answer, model=active_model, hit_step_limit=False)
        return AgentResult(
            answer=answer,
            trace_path=trace_path,
            trace=trace,
            steps=step,
            model=active_model,
            hit_step_limit=False,
        )

    limit_answer = (
        f"Stopped after reaching the {max_steps}-step limit without a final answer. "
        "Please rephrase your question. Fare unavailable. "
        "Times are approximate. Fare chart date: 14 Feb 2025."
    )
    trace_path = trace.write(final_answer=limit_answer, model=active_model, hit_step_limit=True)
    return AgentResult(
        answer=limit_answer,
        trace_path=trace_path,
        trace=trace,
        steps=max_steps,
        model=active_model,
        hit_step_limit=True,
    )
