"""Read the newest trace events from a JSONL file and summarize them by run."""

import json
import os
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from .events import (
    ModelCallTraced,
    RunEnded,
    RunStarted,
    ToolCallTraced,
    TraceEvent,
    trace_event_adapter,
)

__all__ = ["RunSummary", "recent_events", "summarize_runs"]


class RunSummary(BaseModel):
    """What the traces say about one run. Like the events, it holds no prompts or content."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str
    first_event_at: datetime
    last_event_at: datetime
    agent_id: str | None = None
    """None when the run's start is not among the events read."""
    intent: str | None = None
    model: str | None = None
    model_calls: int = 0
    tool_calls: int = 0
    denied: int = 0
    """Tool calls whose policy outcome was deny."""
    escalated: int = 0
    """Tool calls that policy sent to a person."""
    tool_errors: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    end_reason: str | None = None
    """None while the run is in progress, or when its end is not among the events read."""


def recent_events(path: Path, *, max_bytes: int) -> list[TraceEvent]:
    """The events in the last ``max_bytes`` of a trace file, oldest first.

    Traces are best-effort, so a line that is cut off or doesn't validate is skipped. The
    first line in the window is dropped unless the window starts at the start of the file,
    because it may be the tail of a longer line. A file that doesn't exist has no events.
    """
    try:
        stream = path.open("rb")
    except FileNotFoundError:
        return []
    with stream:
        size = stream.seek(0, os.SEEK_END)
        start = max(0, size - max_bytes)
        stream.seek(start)
        lines = stream.read().split(b"\n")
    events: list[TraceEvent] = []
    for raw in lines[1:] if start > 0 else lines:
        if not raw:
            continue
        try:
            events.append(trace_event_adapter.validate_python(json.loads(raw)))
        except ValueError:
            continue
    return events


def summarize_runs(events: Iterable[TraceEvent]) -> list[RunSummary]:
    """One summary per run in ``events``, the run with the newest event first."""
    runs: dict[str, RunSummary] = {}
    for event in events:
        run = runs.get(event.run_id) or RunSummary(
            run_id=event.run_id, first_event_at=event.ts, last_event_at=event.ts
        )
        changes: dict[str, object] = {
            "first_event_at": min(run.first_event_at, event.ts),
            "last_event_at": max(run.last_event_at, event.ts),
        }
        if isinstance(event, RunStarted):
            changes.update(agent_id=event.agent_id, intent=event.intent, model=event.model)
        elif isinstance(event, ModelCallTraced) and run.end_reason is None:
            changes.update(
                model_calls=run.model_calls + 1,
                input_tokens=run.input_tokens + event.input_tokens,
                output_tokens=run.output_tokens + event.output_tokens,
            )
        elif isinstance(event, ModelCallTraced):
            changes.update(model_calls=run.model_calls + 1)
        elif isinstance(event, ToolCallTraced):
            changes.update(
                tool_calls=run.tool_calls + 1,
                denied=run.denied + (event.outcome == "deny"),
                escalated=run.escalated + (event.outcome == "escalate"),
                tool_errors=run.tool_errors + event.is_error,
            )
        elif isinstance(event, RunEnded):
            # The run's own totals are authoritative once its end is read.
            changes.update(
                end_reason=event.reason,
                input_tokens=event.input_tokens,
                output_tokens=event.output_tokens,
            )
        runs[event.run_id] = run.model_copy(update=changes)
    return sorted(runs.values(), key=lambda run: run.last_event_at, reverse=True)
