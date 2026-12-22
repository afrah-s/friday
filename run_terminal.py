"""Terminal chat entry point for Friday Phase 1."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from agent.local_slm import run_local_agent
from agent.loop import run_agent

ENV_FILE = Path(__file__).resolve().parent / ".env"


def main(argv: list[str] | None = None) -> int:
    """Read a question from CLI args or stdin, run Friday, and print output.

    Pass --local (or set FRIDAY_MODE=local) to use local Ollama with no API key.
    """
    load_dotenv(ENV_FILE, override=False)
    raw_args = list(sys.argv[1:] if argv is None else argv)
    use_local = False
    if "--local" in raw_args:
        use_local = True
        raw_args = [arg for arg in raw_args if arg != "--local"]
    elif os.getenv("FRIDAY_MODE", "").strip().lower() == "local":
        use_local = True

    question = " ".join(raw_args).strip()
    if not question:
        question = input("Ask Friday: ").strip()
    if not question:
        print("Error: please provide a question.", file=sys.stderr)
        return 1

    try:
        result = run_local_agent(question) if use_local else run_agent(question)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(result.answer)
    print()
    print("--- Trace Summary ---")
    print(result.trace.summary())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
