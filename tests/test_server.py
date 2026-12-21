"""Tests for the FastAPI server using TestClient and stubs (no live model calls)."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agent.trace import TraceLogger
from server import app as server_app


def _make_stub_result(question: str, answer: str, model: str = "stub-model") -> Any:
    trace = TraceLogger(question=question)
    trace.record(
        "station_lookup",
        {"text": question},
        {"text": question, "candidates": [], "ambiguous": False, "error": None},
    )
    trace.final_answer = answer
    trace.model = model
    trace.finished_at = trace.started_at
    return SimpleNamespace(answer=answer, trace=trace)


def test_health_returns_ok_without_keys_or_versions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /health returns only {'status': 'ok'} with no keys or versions."""
    secret_openai = "fake-openai-health-secret-111"
    secret_gemini = "fake-gemini-health-secret-222"
    monkeypatch.setenv("OPENAI_API_KEY", secret_openai)
    monkeypatch.setenv("GEMINI_API_KEY", secret_gemini)

    client = TestClient(server_app.create_app())
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    body_text = response.text.lower()
    assert secret_openai.lower() not in body_text
    assert secret_gemini.lower() not in body_text
    assert "version" not in body_text


@pytest.mark.parametrize(
    "bad_question",
    ["", "   ", "a" * 301],
)
def test_invalid_questions_return_422(bad_question: str) -> None:
    """Empty, whitespace-only, and >300-character questions return HTTP 422."""
    client = TestClient(server_app.create_app())
    response = client.post("/ask", json={"question": bad_question})
    assert response.status_code == 422


def test_recorded_mode_returns_404_and_never_calls_model(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Recorded mode (default when unset) returns 404 on miss and never calls run_agent."""
    monkeypatch.delenv("FRIDAY_MODE", raising=False)

    def fail_if_called(question: str) -> Any:
        raise AssertionError(f"run_agent must not be called in recorded mode ({question!r})")

    monkeypatch.setattr(server_app, "run_agent", fail_if_called)

    client = TestClient(server_app.create_app(recorded_dir=tmp_path))
    response = client.post("/ask", json={"question": "SG Palya to Delta Bommasandra"})

    assert response.status_code == 404
    assert "no recorded trace" in response.json()["detail"].lower()


def test_recorded_mode_returns_saved_trace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Recorded mode serves a matching JSON trace file without calling run_agent."""
    monkeypatch.setenv("FRIDAY_MODE", "recorded")
    saved = _make_stub_result(
        "SG Palya to Delta Bommasandra",
        "Saved answer. Times are approximate. Fare chart date: 14 Feb 2025.",
    ).trace.to_dict()
    (tmp_path / "sg_palya.json").write_text(json.dumps(saved), encoding="utf-8")

    def fail_if_called(question: str) -> Any:
        raise AssertionError(f"run_agent must not be called in recorded mode ({question!r})")

    monkeypatch.setattr(server_app, "run_agent", fail_if_called)

    client = TestClient(server_app.create_app(recorded_dir=tmp_path))
    response = client.post("/ask", json={"question": "  sg palya to delta bommasandra? "})

    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "recorded"
    assert body["answer"] == saved["final_answer"]
    assert body["trace"] == saved


def test_live_mode_calls_stubbed_run_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Live mode delegates to run_agent and returns its answer, trace, and mode='live'."""
    monkeypatch.setenv("FRIDAY_MODE", "live")
    captured: list[str] = []

    def stub_run_agent(question: str) -> Any:
        captured.append(question)
        return _make_stub_result(
            question,
            "Stubbed route answer. Times are approximate. Fare chart date: 14 Feb 2025.",
        )

    monkeypatch.setattr(server_app, "run_agent", stub_run_agent)

    client = TestClient(server_app.create_app())
    response = client.post("/ask", json={"question": "SG Palya to Delta Bommasandra"})

    assert response.status_code == 200
    assert captured == ["SG Palya to Delta Bommasandra"]
    body = response.json()
    assert body["mode"] == "live"
    assert body["answer"].startswith("Stubbed route answer.")
    assert body["trace"]["question"] == "SG Palya to Delta Bommasandra"
    assert len(body["trace"]["tool_calls"]) == 1


def test_rate_limit_returns_429_on_sixth_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /ask allows 5 requests per minute per client IP and returns 429 on the 6th."""
    monkeypatch.setenv("FRIDAY_MODE", "recorded")
    client = TestClient(server_app.create_app(recorded_dir=tmp_path))

    statuses = [
        client.post("/ask", json={"question": "Unknown station query"}).status_code
        for _ in range(6)
    ]
    assert statuses[:5] == [404, 404, 404, 404, 404]
    assert statuses[5] == 429


def test_cors_allows_only_configured_origins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CORS allows only origins listed in FRIDAY_ALLOWED_ORIGINS, and none when unset."""
    monkeypatch.delenv("FRIDAY_ALLOWED_ORIGINS", raising=False)
    default_client = TestClient(server_app.create_app())
    disallowed_default = default_client.options(
        "/ask",
        headers={
            "Origin": "https://evil.example.com",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert "access-control-allow-origin" not in disallowed_default.headers

    monkeypatch.setenv(
        "FRIDAY_ALLOWED_ORIGINS",
        "https://allowed.example.com, https://second.example.com",
    )
    configured_client = TestClient(server_app.create_app())

    allowed_resp = configured_client.options(
        "/ask",
        headers={
            "Origin": "https://allowed.example.com",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert allowed_resp.headers.get("access-control-allow-origin") == "https://allowed.example.com"

    blocked_resp = configured_client.options(
        "/ask",
        headers={
            "Origin": "https://evil.example.com",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert "access-control-allow-origin" not in blocked_resp.headers


def test_no_key_in_responses_errors_or_logs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """API keys never appear in response bodies, error messages, or log lines."""
    secret_openai = "fake-openai-server-secret-999111"
    secret_gemini = "fake-gemini-server-secret-888222"
    monkeypatch.setenv("OPENAI_API_KEY", secret_openai)
    monkeypatch.setenv("GEMINI_API_KEY", secret_gemini)
    monkeypatch.setenv("FRIDAY_MODE", "live")
    caplog.set_level(logging.DEBUG)

    def leaking_runtime_error(question: str) -> Any:
        del question
        raise RuntimeError(f"upstream failed echoing {secret_openai} and {secret_gemini}")

    monkeypatch.setattr(server_app, "run_agent", leaking_runtime_error)
    client = TestClient(server_app.create_app(recorded_dir=tmp_path))
    err_resp = client.post("/ask", json={"question": "SG Palya to Delta Bommasandra"})
    assert err_resp.status_code == 502
    assert secret_openai not in err_resp.text
    assert secret_gemini not in err_resp.text

    def leaking_unhandled_error(question: str) -> Any:
        del question
        raise ZeroDivisionError(f"boom {secret_openai} {secret_gemini}")

    monkeypatch.setattr(server_app, "run_agent", leaking_unhandled_error)
    crash_client = TestClient(
        server_app.create_app(recorded_dir=tmp_path),
        raise_server_exceptions=False,
    )
    crash_resp = crash_client.post("/ask", json={"question": "SG Palya to Delta Bommasandra"})
    assert crash_resp.status_code == 500
    assert crash_resp.json() == {"detail": "Internal server error."}
    assert secret_openai not in crash_resp.text
    assert secret_gemini not in crash_resp.text

    def leaking_success(question: str) -> Any:
        return _make_stub_result(
            question,
            f"echo {secret_openai} and {secret_gemini}",
        )

    monkeypatch.setattr(server_app, "run_agent", leaking_success)
    ok_resp = client.post("/ask", json={"question": "SG Palya to Delta Bommasandra"})
    assert ok_resp.status_code == 200
    assert secret_openai not in ok_resp.text
    assert secret_gemini not in ok_resp.text

    assert secret_openai not in caplog.text
    assert secret_gemini not in caplog.text
