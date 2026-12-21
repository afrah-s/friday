"""Run golden questions through Friday and compare traces against tests/golden.json."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent.loop import ModelFn, ModelResponse, call_model, run_agent
from agent.trace import TraceEvent

DEFAULT_GOLDEN_PATH = Path(__file__).resolve().parent / "golden.json"
MAX_MODEL_CALLS = 6


class ModelCallLimitError(RuntimeError):
    """Raised when a single question would exceed MAX_MODEL_CALLS model invocations."""


@dataclass(frozen=True)
class CaseResult:
    """Result of running or reporting a single golden case."""

    case_id: str
    status: str  # "PASS", "FAIL", "OPEN", "ERROR", "SKIPPED"
    model_calls: int
    details: list[str]


@dataclass(frozen=True)
class GoldenSummary:
    """Aggregate summary across all golden cases."""

    results: list[CaseResult]
    passed: int
    failed: int
    open_count: int
    skipped: int
    stopped_early: bool


def _case_question(case: dict[str, Any]) -> str:
    question = case.get("question")
    if isinstance(question, str) and question.strip():
        return question.strip()
    origin = case.get("origin_station_name") or case.get("origin")
    destination = case.get("destination_station_name") or case.get("destination")
    if origin and destination:
        return f"How do I get from {origin} to {destination}?"
    raise ValueError(f"Golden case {case.get('id')!r} is missing a question.")


def _check_trace(case: dict[str, Any], events: list[TraceEvent]) -> list[str]:
    mismatches: list[str] = []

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
        return ["No successful plan_route call found in trace."]

    if "expected_legs" in case:
        actual_legs = [
            {
                "line": leg["line"],
                "from_station": leg["from_station"],
                "to_station": leg["to_station"],
            }
            for leg in route_result["legs"]
        ]
        expected_legs = [
            {
                "line": leg["line"],
                "from_station": leg["from_station"],
                "to_station": leg["to_station"],
            }
            for leg in case["expected_legs"]
        ]
        if actual_legs != expected_legs:
            mismatches.append(f"legs: expected {expected_legs}, got {actual_legs}")
    elif "expected_lines" in case:
        actual_lines = [leg["line"] for leg in route_result["legs"]]
        if actual_lines != case["expected_lines"]:
            mismatches.append(f"lines: expected {case['expected_lines']}, got {actual_lines}")

    if "expected_interchanges" in case:
        expected_interchanges = case["expected_interchanges"]
        actual_ids = [item["stop_id"] for item in route_result["interchanges"]]
        actual_names = [item["stop_name"] for item in route_result["interchanges"]]
        if "expected_legs" in case:
            if actual_ids != expected_interchanges:
                mismatches.append(
                    f"interchanges: expected {expected_interchanges}, got {actual_ids}"
                )
        else:
            if actual_ids != expected_interchanges and actual_names != expected_interchanges:
                mismatches.append(
                    f"interchanges: expected {expected_interchanges}, "
                    f"got ids={actual_ids} names={actual_names}"
                )

    actual_stations = route_result["stations_travelled"]
    if "expected_stations_travelled" in case:
        expected_stations = case["expected_stations_travelled"]
        if actual_stations != expected_stations:
            mismatches.append(
                f"stations_travelled: expected {expected_stations}, got {actual_stations}"
            )

    expected_fare = case.get("expected_base_fare_rs", case.get("expected_chart_fare_rs"))
    if expected_fare is not None:
        fare_result: dict[str, Any] | None = None
        for event in reversed(events):
            if (
                event.tool_name == "get_fare"
                and event.result.get("stations_travelled") == actual_stations
            ):
                fare_result = event.result
                break
        if fare_result is None:
            for event in reversed(events):
                if event.tool_name == "get_fare":
                    fare_result = event.result
                    break
        if fare_result is None:
            mismatches.append(f"base_fare_rs: expected {expected_fare}, no get_fare call in trace")
        elif fare_result.get("error") or fare_result.get("fare_rs") is None:
            mismatches.append(
                f"base_fare_rs: expected {expected_fare}, got error={fare_result.get('error')!r}"
            )
        elif fare_result["fare_rs"] != expected_fare:
            mismatches.append(
                f"base_fare_rs: expected {expected_fare}, got {fare_result['fare_rs']}"
            )

    return mismatches


def run_golden(
    cases: list[dict[str, Any]],
    *,
    model_fn: ModelFn | None = None,
    trace_dir: Path | str | None = None,
    max_model_calls: int = MAX_MODEL_CALLS,
) -> GoldenSummary:
    """Run golden cases through the agent and print pass/fail per question."""
    if max_model_calls < 1 or max_model_calls > MAX_MODEL_CALLS:
        raise ValueError(f"max_model_calls must be between 1 and {MAX_MODEL_CALLS}.")

    base_model: ModelFn = model_fn if model_fn is not None else call_model
    results: list[CaseResult] = []
    passed = 0
    failed = 0
    open_count = 0
    skipped = 0
    stopped_early = False

    for index, case in enumerate(cases):
        case_id = str(case.get("id", f"case_{index + 1}"))
        case_status = str(case.get("status", "expected")).upper()
        if case_status == "OPEN":
            note = str(case.get("open_item_note", "Marked as OPEN; not auto-passed or failed."))
            print(f"OPEN  {case_id}: {note}")
            results.append(CaseResult(case_id=case_id, status="OPEN", model_calls=0, details=[note]))
            open_count += 1
            continue

        question = _case_question(case)
        calls_used = 0

        def capped_model(
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
        ) -> ModelResponse:
            nonlocal calls_used
            if calls_used >= max_model_calls:
                raise ModelCallLimitError(
                    f"Exceeded max model calls ({max_model_calls}) for {case_id}."
                )
            calls_used += 1
            return base_model(messages, tools)

        try:
            agent_result = run_agent(
                question,
                model_fn=capped_model,
                trace_dir=trace_dir,
                max_steps=max_model_calls,
            )
        except ModelCallLimitError as exc:
            msg = str(exc)
            print(f"FAIL  {case_id} ({calls_used} call(s)): {msg}")
            results.append(
                CaseResult(case_id=case_id, status="FAIL", model_calls=calls_used, details=[msg])
            )
            failed += 1
            continue
        except (RuntimeError, OSError, TimeoutError) as exc:
            msg = f"Connection/model error: {exc}"
            print(f"ERROR {case_id} ({calls_used} call(s)): {msg}")
            results.append(
                CaseResult(case_id=case_id, status="ERROR", model_calls=calls_used, details=[msg])
            )
            failed += 1
            stopped_early = True
            remaining = cases[index + 1 :]
            for rem in remaining:
                rem_id = str(rem.get("id", "unknown"))
                print(f"SKIP  {rem_id}: stopped after earlier connection failure")
                results.append(
                    CaseResult(
                        case_id=rem_id,
                        status="SKIPPED",
                        model_calls=0,
                        details=["Stopped after earlier connection failure."],
                    )
                )
                skipped += 1
            break

        mismatches = _check_trace(case, agent_result.trace.events)
        if agent_result.hit_step_limit:
            mismatches.append(f"hit max_model_calls limit ({max_model_calls})")

        if not mismatches:
            print(f"PASS  {case_id} ({calls_used} call(s))")
            results.append(
                CaseResult(case_id=case_id, status="PASS", model_calls=calls_used, details=[])
            )
            passed += 1
        else:
            joined = "; ".join(mismatches)
            print(f"FAIL  {case_id} ({calls_used} call(s)): {joined}")
            results.append(
                CaseResult(
                    case_id=case_id,
                    status="FAIL",
                    model_calls=calls_used,
                    details=mismatches,
                )
            )
            failed += 1

    print(
        f"Summary: passed={passed} failed={failed} open={open_count} "
        f"skipped={skipped} stopped_early={stopped_early}"
    )
    return GoldenSummary(
        results=results,
        passed=passed,
        failed=failed,
        open_count=open_count,
        skipped=skipped,
        stopped_early=stopped_early,
    )


def load_golden_cases(golden_path: Path = DEFAULT_GOLDEN_PATH) -> list[dict[str, Any]]:
    """Load golden test cases from JSON."""
    payload = json.loads(golden_path.read_text(encoding="utf-8"))
    cases = payload.get("cases")
    if not isinstance(cases, list):
        raise ValueError(f"Expected 'cases' list in {golden_path}")
    return cases


def main(golden_path: Path = DEFAULT_GOLDEN_PATH) -> int:
    """Run all golden cases in golden_path against the configured live model."""
    cases = load_golden_cases(golden_path)
    summary = run_golden(cases)
    return 0 if summary.failed == 0 and not summary.stopped_early else 1


if __name__ == "__main__":
    raise SystemExit(main())
