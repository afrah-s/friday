"""Trace event logger recording every Friday tool call and result per run."""

from __future__ import annotations

import copy
import json
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_TRACE_DIR: Path = Path(__file__).resolve().parent.parent / "traces"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class TraceEvent:
    """Single recorded tool invocation."""

    timestamp: str
    tool_name: str
    arguments: dict[str, Any]
    result: dict[str, Any]


class TraceLogger:
    """Records tool calls for a single agent run and writes a JSON trace file."""

    def __init__(
        self,
        trace_dir: Path | str | None = None,
        *,
        run_id: str | None = None,
        question: str | None = None,
    ) -> None:
        self.trace_dir = Path(trace_dir) if trace_dir is not None else DEFAULT_TRACE_DIR
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        self.run_id = run_id or f"{stamp}_{uuid.uuid4().hex[:8]}"
        self.question = question
        self.started_at = _utc_now_iso()
        self.finished_at: str | None = None
        self.model: str | None = None
        self.final_answer: str | None = None
        self.hit_step_limit: bool = False
        self.events: list[TraceEvent] = []
        self.trace_path: Path | None = None

    def record(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        result: dict[str, Any],
    ) -> TraceEvent:
        """Append a tool call event with timestamp, arguments, and result."""
        event = TraceEvent(
            timestamp=_utc_now_iso(),
            tool_name=tool_name,
            arguments=copy.deepcopy(arguments),
            result=copy.deepcopy(result),
        )
        self.events.append(event)
        return event

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable snapshot of the trace."""
        return {
            "run_id": self.run_id,
            "question": self.question,
            "model": self.model,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "hit_step_limit": self.hit_step_limit,
            "tool_calls": [asdict(event) for event in self.events],
            "final_answer": self.final_answer,
        }

    def write(
        self,
        *,
        final_answer: str | None = None,
        model: str | None = None,
        hit_step_limit: bool = False,
    ) -> Path:
        """Persist the trace for this run to a JSON file."""
        self.final_answer = final_answer
        self.model = model
        self.hit_step_limit = hit_step_limit
        self.finished_at = _utc_now_iso()

        self.trace_dir.mkdir(parents=True, exist_ok=True)
        path = self.trace_dir / f"{self.run_id}.json"
        path.write_text(
            json.dumps(self.to_dict(), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        self.trace_path = path
        return path

    def summary(self) -> str:
        """Return a concise human-readable summary of all recorded tool calls."""
        lines = [f"Trace run_id={self.run_id} ({len(self.events)} tool call(s))"]
        for idx, event in enumerate(self.events, start=1):
            status = "error" if event.result.get("error") else "ok"
            lines.append(
                f"  {idx}. [{event.timestamp}] {event.tool_name}({event.arguments}) -> {status}"
            )
        if self.hit_step_limit:
            lines.append("  Status: stopped at step limit")
        if self.trace_path is not None:
            lines.append(f"  Trace file: {self.trace_path}")
        return "\n".join(lines)
