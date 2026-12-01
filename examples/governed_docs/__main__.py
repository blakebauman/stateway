"""Run with ``uv run python -m examples.governed_docs [OUTPUT_DIR] [--select-intent]``."""

import asyncio
import sys
import tempfile
from pathlib import Path

from .run import PROMPT, choose_intent, run_example


def main() -> None:
    output = (
        Path(args[0])
        if (args := [a for a in sys.argv[1:] if not a.startswith("--")])
        else Path(tempfile.mkdtemp(prefix="stateway-example-"))
    )
    if "--select-intent" in sys.argv:
        opening = asyncio.run(choose_intent(PROMPT, output))
        print(f"Request: {PROMPT}\nIntent selection: {opening.selection.explain()}")
        if opening.session is None:
            print("No intent bound: confirm the intent with the user before running the agent.")
        return
    run = asyncio.run(run_example(output))
    print(f"Run {run.result.run_id}: {run.result.end_reason} after {run.result.turns} turns\n")
    for record in run.decisions:
        decision = record.decision
        print(f"  {record.request.tool:<11} {record.final_outcome:<5} {decision.explain()}")
    print(f"\nAnswer: {run.result.final_text}\n")
    print(f"Decision log (hash-chained, verified): {output / 'decisions.jsonl'}")
    print(f"Trace (no content): {output / 'trace.jsonl'}")
    print(f"Policy bundle: {output / 'policy-bundle.json'}")


if __name__ == "__main__":
    main()
