"""Terminal chat entry point for Friday Phase 1."""

from __future__ import annotations

import sys

from agent.loop import run_agent


def main(argv: list[str] | None = None) -> int:
    """Read a question from CLI args or stdin, run Friday, and print output."""
    args = sys.argv[1:] if argv is None else argv
    question = " ".join(args).strip()
    if not question:
        question = input("Ask Friday: ").strip()
    if not question:
        print("Error: please provide a question.", file=sys.stderr)
        return 1

    try:
        result = run_agent(question)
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
