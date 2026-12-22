"""FastAPI server exposing Friday over GET /health and POST /ask."""

from __future__ import annotations

import json
import logging
import os
import re
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, Literal

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from agent.local_slm import run_local_agent
from agent.loop import run_agent

REPO_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = REPO_ROOT / ".env"
DEFAULT_RECORDED_DIR = REPO_ROOT / "demo" / "recorded"

MAX_QUESTION_LENGTH = 300
RATE_LIMIT_MAX_REQUESTS = 5
RATE_LIMIT_WINDOW_SECONDS = 60.0
DEFAULT_MODE = "recorded"
ALLOWED_MODES: frozenset[str] = frozenset({"recorded", "local", "live"})

logger = logging.getLogger("friday.server")

# Load .env using the same convention as agent/loop.py without printing values.
load_dotenv(ENV_FILE, override=False)

_WHITESPACE_RE = re.compile(r"\s+")


class AskRequest(BaseModel):
    """Input payload for POST /ask."""

    question: str = Field(..., min_length=1, max_length=MAX_QUESTION_LENGTH)

    @field_validator("question")
    @classmethod
    def _reject_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("question must not be empty.")
        if len(stripped) > MAX_QUESTION_LENGTH:
            raise ValueError(f"question must be at most {MAX_QUESTION_LENGTH} characters.")
        return stripped


class AskResponse(BaseModel):
    """Output payload for POST /ask."""

    answer: str
    trace: dict[str, Any]
    mode: Literal["live", "local", "recorded"]


def _scrub_secrets(text: str) -> str:
    cleaned = text
    for env_var in ("OPENAI_API_KEY", "GEMINI_API_KEY"):
        secret = os.getenv(env_var, "").strip()
        if secret:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


def _sanitize_value(value: Any) -> Any:
    if isinstance(value, str):
        return _scrub_secrets(value)
    if isinstance(value, list):
        return [_sanitize_value(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _sanitize_value(v) for k, v in value.items()}
    return value


def _normalise_question(text: str) -> str:
    collapsed = _WHITESPACE_RE.sub(" ", text.strip().lower())
    return collapsed.rstrip("?.!")


def _get_allowed_origins() -> list[str]:
    raw = os.getenv("FRIDAY_ALLOWED_ORIGINS", "")
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


def _get_mode() -> Literal["live", "local", "recorded"]:
    raw = os.getenv("FRIDAY_MODE", "").strip().lower()
    if not raw:
        return DEFAULT_MODE
    if raw not in ALLOWED_MODES:
        raise HTTPException(
            status_code=500,
            detail="Invalid FRIDAY_MODE configuration. Expected 'recorded', 'local', or 'live'.",
        )
    return raw  # type: ignore[return-value]


def _load_recorded_trace(question: str, recorded_dir: Path) -> dict[str, Any] | None:
    if not recorded_dir.is_dir():
        return None
    target = _normalise_question(question)
    for path in sorted(recorded_dir.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        saved_question = payload.get("question")
        if isinstance(saved_question, str) and _normalise_question(saved_question) == target:
            return _sanitize_value(payload)
    return None


def create_app(recorded_dir: Path | None = None) -> FastAPI:
    """Build the FastAPI application with current environment settings."""
    load_dotenv(ENV_FILE, override=False)
    target_recorded_dir = recorded_dir if recorded_dir is not None else DEFAULT_RECORDED_DIR

    fastapi_app = FastAPI(title="Friday Metro Assistant")
    fastapi_app.add_middleware(
        CORSMiddleware,
        allow_origins=_get_allowed_origins(),
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type"],
        allow_credentials=False,
    )

    request_timestamps: dict[str, deque[float]] = defaultdict(deque)

    def _enforce_rate_limit(request: Request) -> None:
        client_ip = request.client.host if request.client and request.client.host else "unknown"
        now = time.monotonic()
        bucket = request_timestamps[client_ip]
        cutoff = now - RATE_LIMIT_WINDOW_SECONDS
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= RATE_LIMIT_MAX_REQUESTS:
            raise HTTPException(
                status_code=429,
                detail=(
                    f"Rate limit exceeded. Maximum {RATE_LIMIT_MAX_REQUESTS} "
                    "requests per minute per client IP."
                ),
            )
        bucket.append(now)

    @fastapi_app.exception_handler(Exception)
    async def _unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        del request
        logger.error("Unhandled server error: %s", type(exc).__name__)
        return JSONResponse(status_code=500, content={"detail": "Internal server error."})

    @fastapi_app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @fastapi_app.post("/ask", response_model=AskResponse)
    def ask(payload: AskRequest, request: Request) -> AskResponse:
        _enforce_rate_limit(request)
        mode = _get_mode()

        if mode == "recorded":
            trace = _load_recorded_trace(payload.question, target_recorded_dir)
            if trace is None:
                raise HTTPException(
                    status_code=404,
                    detail="No recorded trace found for that question.",
                )
            answer = trace.get("final_answer")
            if not isinstance(answer, str):
                answer = ""
            return AskResponse(answer=answer, trace=trace, mode="recorded")

        if mode == "local":
            try:
                result = run_local_agent(payload.question)
            except (RuntimeError, OSError, TimeoutError) as exc:
                safe_detail = _scrub_secrets(str(exc))
                logger.warning("Local agent request failed: %s", type(exc).__name__)
                raise HTTPException(status_code=502, detail=safe_detail) from None

            return AskResponse(
                answer=_scrub_secrets(result.answer),
                trace=_sanitize_value(result.trace.to_dict()),
                mode="local",
            )

        try:
            result = run_agent(payload.question)
        except (RuntimeError, OSError, TimeoutError) as exc:
            safe_detail = _scrub_secrets(str(exc))
            logger.warning("Agent request failed: %s", type(exc).__name__)
            raise HTTPException(status_code=502, detail=safe_detail) from None

        return AskResponse(
            answer=_scrub_secrets(result.answer),
            trace=_sanitize_value(result.trace.to_dict()),
            mode="live",
        )

    return fastapi_app


app = create_app()
