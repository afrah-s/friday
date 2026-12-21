"""Run golden questions through Friday and compare traces against tests/golden.json."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from agent.loop import ModelFn, ModelResponse, ToolCallRequest, call_model, get_model_name, get_provider, run_agent
from agent.trace import TraceEvent

DEFAULT_GOLDEN_PATH = Path(__file__).resolve().parent / "golden.json"
DEFAULT_RECORD_DIR = REPO_ROOT / "traces"
MAX_MODEL_CALLS = 6
PROVISIONAL_FARE_STATUS = "provisional_interchange_rule"


class ModelCallLimitError(RuntimeError):
    """Raised when a single question would exceed MAX_MODEL_CALLS model invocations."""


@dataclass(frozen=True)
class CaseResult:
    """Result of running or reporting a single golden case."""

    case_id: str
    status: str  # "PASS", "PASS (provisional fare)", "FAIL", "OPEN", "ERROR", "SKIPPED"
    model_calls: int
    fare_status: str | None
    route: dict[str, Any] | None
    fare: dict[str, Any] | None
    details: list[str]


@dataclass(frozen=True)
class GoldenSummary:
    """Aggregate summary across all golden cases."""

    results: list[CaseResult]
    passed: int
    passed_provisional: int
    failed: int
    open_count: int
    skipped: int
    stopped_early: bool
    record_path: Path | None = None


def _scrub_secrets(text: str) -> str:
    cleaned = text
    for env_var in ("OPENAI_API_KEY", "GEMINI_API_KEY"):
        secret = os.getenv(env_var, "").strip()
        if secret:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


def _safe_provider_and_model(is_stub: bool) -> tuple[str | None, str | None]:
    if is_stub:
        return "stub", "stub"
    provider: str | None = None
    model: str | None = None
    try:
        provider = get_provider()
    except RuntimeError:
        provider = None
    try:
        model = get_model_name()
    except RuntimeError:
        model = None
    return provider, model


def _case_question(case: dict[str, Any]) -> str:
    question = case.get("question")
    if isinstance(question, str) and question.strip():
        return question.strip()
    origin = case.get("origin_station_name") or case.get("origin")
    destination = case.get("destination_station_name") or case.get("destination")
    if origin and destination:
        return f"How do I get from {origin} to {destination}?"
    raise ValueError(f"Golden case {case.get('id')!r} is missing a question.")


def _extract_route_and_fare(
    events: list[TraceEvent],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    route_result: dict[str, Any] | None = None
    for event in reversed(events):
        if (
            event.tool_name == "plan_route"
            and not event.result.get("error")
            and event.result.get("legs")
        ):
            route_result = event.result
            break

    fare_result: dict[str, Any] | None = None
    if route_result is not None:
        actual_stations = route_result["stations_travelled"]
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

    return route_result, fare_result


def _check_trace(
    case: dict[str, Any],
    route_result: dict[str, Any] | None,
    fare_result: dict[str, Any] | None,
) -> list[str]:
    mismatches: list[str] = []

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


def _write_run_record(
    *,
    record_dir: Path,
    timestamp_iso: str,
    file_stamp: str,
    provider: str | None,
    model: str | None,
    max_model_calls: int,
    passed: int,
    passed_provisional: int,
    failed: int,
    open_count: int,
    skipped: int,
    stopped_early: bool,
    results: list[CaseResult],
) -> Path:
    record_dir.mkdir(parents=True, exist_ok=True)
    path = record_dir / f"golden_run_{file_stamp}.json"
    if path.exists():
        path = record_dir / f"golden_run_{file_stamp}_{uuid.uuid4().hex[:6]}.json"

    payload = {
        "timestamp": timestamp_iso,
        "provider": provider,
        "model": model,
        "max_model_calls": max_model_calls,
        "summary": {
            "passed": passed,
            "passed_provisional": passed_provisional,
            "failed": failed,
            "open": open_count,
            "skipped": skipped,
            "stopped_early": stopped_early,
        },
        "questions": [
            {
                "id": item.case_id,
                "status": item.status,
                "fare_status": item.fare_status,
                "model_calls": item.model_calls,
                "route": item.route,
                "fare": item.fare,
                "details": [_scrub_secrets(detail) for detail in item.details],
            }
            for item in results
        ],
    }
    path.write_text(
        _scrub_secrets(json.dumps(payload, indent=2, ensure_ascii=False)),
        encoding="utf-8",
    )
    return path


def run_golden(
    cases: list[dict[str, Any]],
    *,
    model_fn: ModelFn | None = None,
    trace_dir: Path | str | None = None,
    record_dir: Path | str | None = None,
    max_model_calls: int = MAX_MODEL_CALLS,
) -> GoldenSummary:
    """Run golden cases through the agent, print results, and save a JSON run record."""
    if max_model_calls < 1 or max_model_calls > MAX_MODEL_CALLS:
        raise ValueError(f"max_model_calls must be between 1 and {MAX_MODEL_CALLS}.")

    now = datetime.now(timezone.utc)
    timestamp_iso = now.isoformat()
    file_stamp = now.strftime("%Y%m%dT%H%M%SZ")

    base_model: ModelFn = model_fn if model_fn is not None else call_model
    provider, model_name = _safe_provider_and_model(is_stub=model_fn is not None)
    target_record_dir = Path(record_dir) if record_dir is not None else DEFAULT_RECORD_DIR

    results: list[CaseResult] = []
    passed = 0
    passed_provisional = 0
    failed = 0
    open_count = 0
    skipped = 0
    stopped_early = False

    for index, case in enumerate(cases):
        case_id = str(case.get("id", f"case_{index + 1}"))
        case_status = str(case.get("status", "expected")).upper()
        fare_status = case.get("fare_status")

        if case_status == "OPEN":
            note = str(case.get("open_item_note", "Marked as OPEN; not auto-passed or failed."))
            print(f"OPEN  {case_id}: {note}")
            results.append(
                CaseResult(
                    case_id=case_id,
                    status="OPEN",
                    model_calls=0,
                    fare_status=fare_status,
                    route=None,
                    fare=None,
                    details=[note],
                )
            )
            open_count += 1
            continue

        question = _case_question(case)
        calls_used = 0

        def capped_model(
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
        ) -> ModelResponse:
            nonlocal calls_used, model_name
            if calls_used >= max_model_calls:
                raise ModelCallLimitError(
                    f"Exceeded max model calls ({max_model_calls}) for {case_id}."
                )
            calls_used += 1
            response = base_model(messages, tools)
            if response.model and model_name in (None, "stub"):
                model_name = response.model
            return response

        try:
            agent_result = run_agent(
                question,
                model_fn=capped_model,
                trace_dir=trace_dir,
                max_steps=max_model_calls,
            )
        except ModelCallLimitError as exc:
            msg = _scrub_secrets(str(exc))
            print(f"FAIL  {case_id} ({calls_used} call(s)): {msg}")
            results.append(
                CaseResult(
                    case_id=case_id,
                    status="FAIL",
                    model_calls=calls_used,
                    fare_status=fare_status,
                    route=None,
                    fare=None,
                    details=[msg],
                )
            )
            failed += 1
            continue
        except (RuntimeError, OSError, TimeoutError) as exc:
            msg = _scrub_secrets(f"Connection/model error: {exc}")
            print(f"ERROR {case_id} ({calls_used} call(s)): {msg}")
            results.append(
                CaseResult(
                    case_id=case_id,
                    status="ERROR",
                    model_calls=calls_used,
                    fare_status=fare_status,
                    route=None,
                    fare=None,
                    details=[msg],
                )
            )
            failed += 1
            stopped_early = True
            for rem in cases[index + 1 :]:
                rem_id = str(rem.get("id", "unknown"))
                rem_fare_status = rem.get("fare_status")
                print(f"SKIP  {rem_id}: stopped after earlier connection failure")
                results.append(
                    CaseResult(
                        case_id=rem_id,
                        status="SKIPPED",
                        model_calls=0,
                        fare_status=rem_fare_status,
                        route=None,
                        fare=None,
                        details=["Stopped after earlier connection failure."],
                    )
                )
                skipped += 1
            break

        route_result, fare_result = _extract_route_and_fare(agent_result.trace.events)
        mismatches = _check_trace(case, route_result, fare_result)
        if agent_result.hit_step_limit:
            mismatches.append(f"hit max_model_calls limit ({max_model_calls})")

        if not mismatches:
            if fare_status == PROVISIONAL_FARE_STATUS:
                print(f"PASS (provisional fare)  {case_id} ({calls_used} call(s))")
                results.append(
                    CaseResult(
                        case_id=case_id,
                        status="PASS (provisional fare)",
                        model_calls=calls_used,
                        fare_status=fare_status,
                        route=route_result,
                        fare=fare_result,
                        details=[],
                    )
                )
                passed_provisional += 1
            else:
                print(f"PASS  {case_id} ({calls_used} call(s))")
                results.append(
                    CaseResult(
                        case_id=case_id,
                        status="PASS",
                        model_calls=calls_used,
                        fare_status=fare_status,
                        route=route_result,
                        fare=fare_result,
                        details=[],
                    )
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
                    fare_status=fare_status,
                    route=route_result,
                    fare=fare_result,
                    details=mismatches,
                )
            )
            failed += 1

    record_path = _write_run_record(
        record_dir=target_record_dir,
        timestamp_iso=timestamp_iso,
        file_stamp=file_stamp,
        provider=provider,
        model=model_name,
        max_model_calls=max_model_calls,
        passed=passed,
        passed_provisional=passed_provisional,
        failed=failed,
        open_count=open_count,
        skipped=skipped,
        stopped_early=stopped_early,
        results=results,
    )
    print(
        f"Summary: passed={passed} passed_provisional={passed_provisional} "
        f"failed={failed} open={open_count} skipped={skipped} stopped_early={stopped_early}"
    )
    print(f"Run record: {record_path}")
    return GoldenSummary(
        results=results,
        passed=passed,
        passed_provisional=passed_provisional,
        failed=failed,
        open_count=open_count,
        skipped=skipped,
        stopped_early=stopped_early,
        record_path=record_path,
    )


def load_golden_cases(golden_path: Path = DEFAULT_GOLDEN_PATH) -> list[dict[str, Any]]:
    """Load golden test cases from JSON."""
    payload = json.loads(golden_path.read_text(encoding="utf-8"))
    cases = payload.get("cases")
    if not isinstance(cases, list):
        raise ValueError(f"Expected 'cases' list in {golden_path}")
    return cases


def _make_stub_for_cases(cases: list[dict[str, Any]]) -> ModelFn:
    """Build a deterministic 4-call stub model mapped to the given golden cases."""
    by_question = {
        _case_question(case): (
            case.get("origin_station_name") or case.get("origin"),
            case.get("destination_station_name") or case.get("destination"),
        )
        for case in cases
        if str(case.get("status", "expected")).upper() != "OPEN"
    }

    def stub(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelResponse:
        del tools
        question = messages[1]["content"]
        origin_name, dest_name = by_question[question]
        tool_payloads = [json.loads(m["content"]) for m in messages if m.get("role") == "tool"]
        if not tool_payloads:
            return ModelResponse(
                tool_calls=[
                    ToolCallRequest(id="c1", name="station_lookup", arguments={"text": origin_name}),
                    ToolCallRequest(id="c2", name="station_lookup", arguments={"text": dest_name}),
                ],
                model="stub-model",
            )
        if len(tool_payloads) == 2:
            return ModelResponse(
                tool_calls=[
                    ToolCallRequest(
                        id="c3",
                        name="plan_route",
                        arguments={
                            "origin_id": tool_payloads[0]["candidates"][0]["stop_id"],
                            "dest_id": tool_payloads[1]["candidates"][0]["stop_id"],
                        },
                    )
                ],
                model="stub-model",
            )
        if len(tool_payloads) == 3:
            return ModelResponse(
                tool_calls=[
                    ToolCallRequest(
                        id="c4",
                        name="get_fare",
                        arguments={
                            "stations_travelled": tool_payloads[2]["stations_travelled"],
                            "same_station": False,
                        },
                    )
                ],
                model="stub-model",
            )
        return ModelResponse(content="done", model="stub-model")

    return stub


def test_provisional_labelling_and_summary() -> None:
    """Stubbed test: provisional cases print separately and are not merged into passed."""
    cases = load_golden_cases()
    stub = _make_stub_for_cases(cases)
    buf = io.StringIO()
    with tempfile.TemporaryDirectory() as tmp:
        with contextlib.redirect_stdout(buf):
            summary = run_golden(
                cases,
                model_fn=stub,
                trace_dir=Path(tmp) / "traces",
                record_dir=Path(tmp) / "records",
            )

    output = buf.getvalue()
    assert summary.passed == 1, f"Expected passed=1, got {summary.passed}"
    assert summary.passed_provisional == 3, (
        f"Expected passed_provisional=3, got {summary.passed_provisional}"
    )
    assert summary.failed == 0
    assert summary.open_count == 1
    assert output.count("PASS (provisional fare)") == 3
    assert "passed=1 passed_provisional=3" in output


def test_golden_run_record_excludes_api_key() -> None:
    """Stubbed test: run record captures required fields and never contains API keys."""
    fake_openai = "fake-openai-golden-key-do-not-write-111"
    fake_gemini = "fake-gemini-golden-key-do-not-write-222"
    old_openai = os.environ.get("OPENAI_API_KEY")
    old_gemini = os.environ.get("GEMINI_API_KEY")
    os.environ["OPENAI_API_KEY"] = fake_openai
    os.environ["GEMINI_API_KEY"] = fake_gemini
    try:
        cases = load_golden_cases()
        stub = _make_stub_for_cases(cases)
        with tempfile.TemporaryDirectory() as tmp:
            summary = run_golden(
                cases,
                model_fn=stub,
                trace_dir=Path(tmp) / "traces",
                record_dir=Path(tmp) / "records",
            )
            assert summary.record_path is not None and summary.record_path.is_file()
            assert summary.record_path.name.startswith("golden_run_")
            raw_json = summary.record_path.read_text(encoding="utf-8")
            record = json.loads(raw_json)

            assert fake_openai not in raw_json
            assert fake_gemini not in raw_json
            assert record["provider"] == "stub"
            assert record["model"] == "stub-model"
            assert record["summary"]["passed"] == 1
            assert record["summary"]["passed_provisional"] == 3
            assert len(record["questions"]) == len(cases)
            q1 = next(q for q in record["questions"] if q["id"] == "Q1")
            assert q1["status"] == "PASS (provisional fare)"
            assert q1["model_calls"] == 4
            assert q1["route"]["stations_travelled"] == 40
            assert q1["fare"]["fare_rs"] == 90

        # Also verify key scrubbing when an exception message echoes a key.
        def echoing_failure(
            messages: list[dict[str, Any]],
            tools: list[dict[str, Any]],
        ) -> ModelResponse:
            del messages, tools
            raise RuntimeError(f"boom echoing {fake_openai} and {fake_gemini}")

        with tempfile.TemporaryDirectory() as tmp:
            fail_summary = run_golden(
                cases[:1],
                model_fn=echoing_failure,
                trace_dir=Path(tmp) / "traces",
                record_dir=Path(tmp) / "records",
            )
            assert fail_summary.record_path is not None
            fail_raw = fail_summary.record_path.read_text(encoding="utf-8")
            assert fake_openai not in fail_raw
            assert fake_gemini not in fail_raw
            assert "[REDACTED]" in fail_raw
    finally:
        if old_openai is None:
            os.environ.pop("OPENAI_API_KEY", None)
        else:
            os.environ["OPENAI_API_KEY"] = old_openai
        if old_gemini is None:
            os.environ.pop("GEMINI_API_KEY", None)
        else:
            os.environ["GEMINI_API_KEY"] = old_gemini


def main(argv: list[str] | None = None, golden_path: Path = DEFAULT_GOLDEN_PATH) -> int:
    """Run all golden cases live, or stubbed self-tests when --self-test is passed."""
    args = sys.argv[1:] if argv is None else argv
    if "--self-test" in args:
        test_provisional_labelling_and_summary()
        test_golden_run_record_excludes_api_key()
        print("Self-tests passed: labelling and run-record key exclusion.")
        return 0
    cases = load_golden_cases(golden_path)
    summary = run_golden(cases)
    return 0 if summary.failed == 0 and not summary.stopped_early else 1


if __name__ == "__main__":
    raise SystemExit(main())
