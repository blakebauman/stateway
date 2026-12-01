"""Run with ``uv run python -m examples.governed_docs [OUTPUT_DIR]``."""

import asyncio
import sys
import tempfile
from pathlib import Path

from .run import run_example


def main() -> None:
    output = (
        Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="doris-example-"))
    )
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
