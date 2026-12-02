"""Fail-open trace recording to sinks and OpenTelemetry spans."""

import json
import logging
import os
from collections.abc import Sequence
from datetime import timedelta
from pathlib import Path
from typing import BinaryIO, Protocol

from opentelemetry import trace
from opentelemetry.util.types import AttributeValue

from . import attributes as attr
from .events import (
    ModelCallTraced,
    RunStarted,
    SkillLoaded,
    ToolCallTraced,
    TraceEvent,
    trace_event_adapter,
)

__all__ = [
    "JsonlTraceSink",
    "MemoryTraceSink",
    "TraceRecorder",
    "TraceSink",
    "encode",
    "read_jsonl",
]

_log = logging.getLogger(__name__)


class TraceSink(Protocol):
    def write(self, event: TraceEvent) -> None: ...


def encode(event: TraceEvent) -> str:
    return event.model_dump_json(by_alias=True)


class JsonlTraceSink:
    """Append one JSON object per line. Traces are best-effort, so there is no fsync.

    The file stays open between events. With ``max_bytes``, a file that would grow past it
    is renamed to ``<name>.1``, replacing an older one, and a new file is started, so traces
    use at most about twice ``max_bytes`` of disk.
    """

    def __init__(self, path: Path, *, max_bytes: int | None = None) -> None:
        self.path = path
        self._max = max_bytes
        self._stream: BinaryIO | None = None
        self._size = 0
        path.parent.mkdir(parents=True, exist_ok=True)
        self._open()

    def _open(self) -> BinaryIO:
        if self._stream is None:
            descriptor = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            self._size = os.fstat(descriptor).st_size
            self._stream = os.fdopen(descriptor, "ab")
        return self._stream

    def write(self, event: TraceEvent) -> None:
        line = (encode(event) + "\n").encode()
        stream = self._open()
        if self._max is not None and self._size and self._size + len(line) > self._max:
            self.close()
            os.replace(self.path, self.path.with_name(self.path.name + ".1"))
            stream = self._open()
        stream.write(line)
        stream.flush()
        self._size += len(line)

    def close(self) -> None:
        if self._stream is not None:
            self._stream.close()
            self._stream = None


class MemoryTraceSink:
    def __init__(self) -> None:
        self.events: list[TraceEvent] = []

    def write(self, event: TraceEvent) -> None:
        self.events.append(event)


class TraceRecorder:
    """Write each event to every sink and mirror it as an OpenTelemetry span.

    A failing sink never stops an agent: the event is dropped for that sink and counted.
    Audit durability belongs to the decision log, not to traces.
    """

    def __init__(
        self,
        sinks: Sequence[TraceSink] = (),
        *,
        tracer: trace.Tracer | None = None,
        agent_id: str | None = None,
    ) -> None:
        self._sinks = tuple(sinks)
        self._tracer = tracer if tracer is not None else trace.get_tracer("stateway")
        self._agent_id = agent_id
        self.dropped = 0

    def emit(self, event: TraceEvent) -> None:
        if isinstance(event, RunStarted):
            self._agent_id = event.agent_id
        for sink in self._sinks:
            try:
                sink.write(event)
            except Exception:
                self.dropped += 1
                _log.warning("Dropped trace event for %s", type(sink).__name__)
        try:
            self._span(event)
        except Exception:
            self.dropped += 1
            _log.warning("Dropped trace span")

    def _span(self, event: TraceEvent) -> None:
        name: str
        attributes: dict[str, AttributeValue] = {
            attr.GEN_AI_CONVERSATION_ID: event.run_id,
            "stateway.tenant.id": event.tenant_id,
        }
        if self._agent_id is not None:
            attributes[attr.GEN_AI_AGENT_ID] = self._agent_id
        duration_ms = 0
        match event:
            case ModelCallTraced():
                name = f"{attr.OPERATION_CHAT} {event.model}"
                duration_ms = event.duration_ms
                attributes |= {
                    attr.GEN_AI_OPERATION_NAME: attr.OPERATION_CHAT,
                    attr.GEN_AI_REQUEST_MODEL: event.model,
                    attr.GEN_AI_USAGE_INPUT_TOKENS: event.input_tokens,
                    attr.GEN_AI_USAGE_OUTPUT_TOKENS: event.output_tokens,
                }
            case ToolCallTraced():
                name = f"{attr.OPERATION_EXECUTE_TOOL} {event.tool}"
                duration_ms = event.duration_ms
                attributes |= {
                    attr.GEN_AI_OPERATION_NAME: attr.OPERATION_EXECUTE_TOOL,
                    attr.GEN_AI_TOOL_NAME: event.tool,
                    attr.GEN_AI_TOOL_CALL_ID: event.call_id,
                    attr.STATEWAY_DECISION_ID: event.decision_id,
                    attr.STATEWAY_DECISION_OUTCOME: event.outcome,
                    attr.STATEWAY_DECISION_REASON: event.reason_code,
                    attr.STATEWAY_POLICY_IDS: list(event.policy_ids),
                }
                if event.skill is not None and event.skill_version is not None:
                    attributes[attr.STATEWAY_SKILL_NAME] = event.skill
                    attributes[attr.STATEWAY_SKILL_VERSION] = event.skill_version
            case SkillLoaded():
                name = f"load_skill {event.skill}"
                attributes |= {
                    attr.STATEWAY_SKILL_NAME: event.skill,
                    attr.STATEWAY_SKILL_VERSION: event.skill_version,
                }
            case RunStarted():
                name = f"{attr.OPERATION_INVOKE_AGENT} {event.agent_id}"
                attributes |= {
                    attr.GEN_AI_OPERATION_NAME: attr.OPERATION_INVOKE_AGENT,
                    attr.GEN_AI_REQUEST_MODEL: event.model,
                    attr.STATEWAY_INTENT: event.intent,
                    attr.STATEWAY_POLICY_BUNDLE: event.policy_bundle_digest,
                }
                if event.skill_bundle_digest is not None:
                    attributes[attr.STATEWAY_SKILL_BUNDLE] = event.skill_bundle_digest
            case _:
                name = f"stateway {event.type}"
        end = int(event.ts.timestamp() * 1e9)
        start = end - int(timedelta(milliseconds=duration_ms).total_seconds() * 1e9)
        span = self._tracer.start_span(name, attributes=attributes, start_time=start)
        span.end(end_time=end)


def read_jsonl(path: Path) -> list[TraceEvent]:
    """Read and validate a ``stateway.trace.v1`` JSONL file."""
    with path.open(encoding="utf-8") as stream:
        return [trace_event_adapter.validate_python(json.loads(line)) for line in stream]
