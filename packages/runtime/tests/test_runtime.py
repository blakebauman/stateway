"""Hosted runs: event order, ownership, limits, cancellation and what stays out of traces."""

import asyncio
import json
from collections.abc import AsyncIterator, Mapping
from itertools import count
from pathlib import Path
from typing import Literal

import pytest
from pydantic import JsonValue
from stateway_harness import (
    Agent,
    AgentConfig,
    AssistantMessage,
    ChatRequest,
    ModelEvent,
    ModelProvider,
    PolicyGuard,
    RecordedProvider,
    RecordedResponse,
    Recording,
    ResponseEnd,
    Session,
    TextDelta,
    ToolCall,
    ToolDefinition,
    ToolResult,
)
from stateway_policy import (
    AgentRecord,
    DecisionLog,
    Intent,
    PolicyDecisionPoint,
    RegistrySnapshot,
    ToolPolicySpec,
    compile_bundle,
)
from stateway_runtime import (
    RunEvent,
    RunLimitExceeded,
    RunLimits,
    RunManager,
    RunNotFound,
    run_event_adapter,
)
from stateway_telemetry import MemoryTraceSink, TraceRecorder

FIXTURES = Path(__file__).parent / "fixtures"
CONTENT_MARKER = "SECRET-CONTENT"
_LOGS = count()


class FakeTools:
    def __init__(self) -> None:
        self.executed: list[str] = []

    def definitions(self, agent_id: str) -> list[ToolDefinition]:
        schema: dict[str, JsonValue] = {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
            "additionalProperties": False,
        }
        return [ToolDefinition(name=name, parameters=schema) for name in ("read_doc", "write_doc")]

    def policy_inputs(self, tool: str) -> Mapping[str, Literal["string", "path", "long"]]:
        return {"path": "string"}

    def denial(self, agent_id: str, tool: str) -> tuple[str, str] | None:
        return None

    async def call(
        self, agent_id: str, tool: str, arguments: Mapping[str, JsonValue]
    ) -> ToolResult:
        self.executed.append(tool)
        return ToolResult(content=f"{CONTENT_MARKER} result")


class WaitingProvider:
    """Emits one piece of text, then waits until the test releases it."""

    def __init__(self) -> None:
        self.release = asyncio.Event()

    async def stream(self, request: ChatRequest) -> AsyncIterator[ModelEvent]:
        yield TextDelta(text="thinking")
        await self.release.wait()
        yield ResponseEnd(message=AssistantMessage(content="thinking"))


def _registry() -> RegistrySnapshot:
    return RegistrySnapshot(
        version="1",
        tools=(
            ToolPolicySpec(name="read_doc", inputs={"path": "string"}),
            ToolPolicySpec(name="write_doc", inputs={"path": "string"}),
        ),
        agents=(
            AgentRecord(
                agent_id="docs",
                version="1",
                owner="o",
                persona="Docs helper.",
                risk_tier="low",
                model="m",
                intents=(Intent(name="answer", description="d", actions=("read_doc",)),),
            ),
        ),
    )


def _recording(*tools: str) -> Recording:
    responses = [
        RecordedResponse(
            message=AssistantMessage(
                tool_calls=(ToolCall(id=f"c{index}", name=name, arguments={"path": "docs/a.md"}),)
            )
        )
        for index, name in enumerate(tools)
    ]
    responses.append(RecordedResponse(message=AssistantMessage(content=f"{CONTENT_MARKER} done")))
    return Recording(model="m", responses=tuple(responses))


def _agent(
    tmp_path: Path, provider: ModelProvider, sink: MemoryTraceSink | None = None
) -> tuple[Agent, FakeTools]:
    bundle = compile_bundle(_registry())
    tools = FakeTools()
    # A decision log has one writer, so each agent in a test gets its own.
    log = DecisionLog(tmp_path / f"decisions-{next(_LOGS)}.jsonl")
    agent = Agent(
        provider,
        AgentConfig(
            agent_id="docs",
            agent_version="1",
            model="m",
            persona="Docs helper.",
            policy_bundle_digest=bundle.digest,
        ),
        tools=tools,
        guard=PolicyGuard(PolicyDecisionPoint(bundle), log),
        telemetry=TraceRecorder([sink or MemoryTraceSink()]),
    )
    return agent, tools


async def _collect(
    manager: RunManager, run_id: str, owner: str = "alice", after: int = 0
) -> list[RunEvent]:
    return [event async for event in manager.events(run_id, owner, after=after)]


def _start(manager: RunManager, agent: Agent, run_id: str = "r1", **options: bool | str) -> str:
    owner = str(options.pop("owner", "alice"))
    status = manager.start(
        agent,
        f"{CONTENT_MARKER} please help",
        Session(intent="answer", run_id=run_id),
        agent_id="docs",
        owner=owner,
        tool_content=bool(options.get("tool_content", False)),
    )
    return status.run_id


@pytest.mark.asyncio
async def test_events_arrive_in_order_with_each_decision(tmp_path: Path) -> None:
    sink = MemoryTraceSink()
    agent, tools = _agent(tmp_path, RecordedProvider(_recording("read_doc", "write_doc")), sink)
    manager = RunManager()
    events = await _collect(manager, _start(manager, agent))

    assert [event.type for event in events] == [
        "run_started",
        "tool_call_proposed",
        "tool_call",
        "tool_call_proposed",
        "tool_call",
        "text",
        "run_ended",
    ]
    assert [event.sequence for event in events] == list(range(1, 8))
    allowed, denied = events[2], events[4]
    assert allowed.type == "tool_call" and denied.type == "tool_call"
    assert allowed.executed and allowed.decision.outcome == "allow"
    assert not denied.executed and denied.decision.reason_code == "out_of_intent"
    assert tools.executed == ["read_doc"]
    ended = events[-1]
    assert ended.type == "run_ended" and ended.end_reason == "completed" and ended.turns == 3
    assert manager.status("r1", "alice").state == "completed"
    # The run's content reached its owner, and none of it reached the trace.
    assert CONTENT_MARKER in events[5].model_dump_json()
    assert CONTENT_MARKER not in "".join(event.model_dump_json() for event in sink.events)
    await manager.aclose()


@pytest.mark.asyncio
async def test_tool_content_is_sent_only_when_the_run_allows_it(tmp_path: Path) -> None:
    manager = RunManager()
    hidden = await _collect(
        manager, _start(manager, _agent(tmp_path, RecordedProvider(_recording("read_doc")))[0])
    )
    shown = await _collect(
        manager,
        _start(
            manager,
            _agent(tmp_path, RecordedProvider(_recording("read_doc")))[0],
            "r2",
            tool_content=True,
        ),
    )
    assert hidden[1].type == "tool_call_proposed" and hidden[1].arguments is None
    assert hidden[2].type == "tool_call" and hidden[2].result is None
    assert shown[1].type == "tool_call_proposed" and shown[1].arguments == {"path": "docs/a.md"}
    assert shown[2].type == "tool_call" and shown[2].result == f"{CONTENT_MARKER} result"
    await manager.aclose()


@pytest.mark.asyncio
async def test_a_reader_resumes_after_the_last_event_it_saw(tmp_path: Path) -> None:
    agent, _ = _agent(tmp_path, RecordedProvider(_recording("read_doc")))
    manager = RunManager()
    run_id = _start(manager, agent)
    everything = await _collect(manager, run_id)
    resumed = await _collect(manager, run_id, after=3)
    assert resumed == everything[3:]
    await manager.aclose()


@pytest.mark.asyncio
async def test_only_the_owner_can_see_or_cancel_a_run(tmp_path: Path) -> None:
    provider = WaitingProvider()
    agent, _ = _agent(tmp_path, provider)
    manager = RunManager()
    run_id = _start(manager, agent)
    with pytest.raises(RunNotFound):
        manager.status(run_id, "mallory")
    with pytest.raises(RunNotFound):
        manager.cancel(run_id, "mallory")
    with pytest.raises(RunNotFound):
        await _collect(manager, run_id, owner="mallory")
    with pytest.raises(RunNotFound):
        manager.status("no-such-run", "alice")
    assert manager.status(run_id, "alice").state == "running"
    await manager.aclose()


@pytest.mark.asyncio
async def test_limits_refuse_new_runs_until_one_ends(tmp_path: Path) -> None:
    manager = RunManager(RunLimits(max_runs=2, max_runs_per_owner=1))
    first = WaitingProvider()
    _start(manager, _agent(tmp_path, first)[0], "r1")
    with pytest.raises(RunLimitExceeded) as per_owner:
        _start(manager, _agent(tmp_path, WaitingProvider())[0], "r2")
    assert per_owner.value.code == "too_many_runs_for_owner"
    _start(manager, _agent(tmp_path, WaitingProvider())[0], "r3", owner="bob")
    with pytest.raises(RunLimitExceeded) as total:
        _start(manager, _agent(tmp_path, WaitingProvider())[0], "r4", owner="carol")
    assert total.value.code == "too_many_runs"

    first.release.set()
    await _collect(manager, "r1")
    _start(manager, _agent(tmp_path, WaitingProvider())[0], "r5")
    with pytest.raises(ValueError, match="already exists"):
        _start(manager, _agent(tmp_path, WaitingProvider())[0], "r3", owner="dave")
    await manager.aclose()


@pytest.mark.asyncio
async def test_cancelling_ends_the_run_and_its_stream(tmp_path: Path) -> None:
    manager = RunManager()
    run_id = _start(manager, _agent(tmp_path, WaitingProvider())[0])
    reader = asyncio.create_task(_collect(manager, run_id))
    await asyncio.sleep(0.01)
    manager.cancel(run_id, "alice")
    events = await asyncio.wait_for(reader, timeout=2)
    assert [event.type for event in events] == ["run_started", "text", "run_ended"]
    assert events[-1].type == "run_ended" and events[-1].end_reason == "cancelled"
    # Cancelling again, or cancelling a run that never took a step, leaves one ending.
    assert manager.cancel(run_id, "alice").state == "cancelled"
    early = _start(manager, _agent(tmp_path, WaitingProvider())[0], "r2")
    manager.cancel(early, "alice")
    assert [event.type for event in await _collect(manager, early)] == ["run_started", "run_ended"]
    await manager.aclose()


@pytest.mark.asyncio
async def test_a_run_past_its_timeout_or_buffer_ends_in_error(tmp_path: Path) -> None:
    slow = RunManager(RunLimits(run_timeout_seconds=0.05))
    events = await _collect(slow, _start(slow, _agent(tmp_path, WaitingProvider())[0]))
    assert events[-1].type == "run_ended"
    assert (events[-1].end_reason, events[-1].error) == ("timeout", "run_timeout")
    await slow.aclose()

    class Flood:
        async def stream(self, request: ChatRequest) -> AsyncIterator[ModelEvent]:
            for _ in range(10):
                yield TextDelta(text="x" * 512)
            yield ResponseEnd(message=AssistantMessage(content="x"))

    small = RunManager(RunLimits(max_buffered_chars=1024))
    events = await _collect(small, _start(small, _agent(tmp_path, Flood())[0]))
    assert events[-1].type == "run_ended"
    assert (events[-1].end_reason, events[-1].error) == ("error", "event_buffer_full")
    assert sum(event.type == "text" for event in events) == 2
    await small.aclose()


@pytest.mark.asyncio
async def test_a_finished_run_is_forgotten_after_its_retention(tmp_path: Path) -> None:
    manager = RunManager(RunLimits(event_retention_seconds=0.05))
    run_id = _start(manager, _agent(tmp_path, RecordedProvider(_recording()))[0])
    await _collect(manager, run_id)
    assert manager.status(run_id, "alice").state == "completed"
    await asyncio.sleep(0.15)
    with pytest.raises(RunNotFound):
        manager.status(run_id, "alice")
    await manager.aclose()


@pytest.mark.asyncio
async def test_a_failure_inside_the_run_reports_a_code_not_its_message(tmp_path: Path) -> None:
    class Broken:
        async def stream(self, request: ChatRequest) -> AsyncIterator[ModelEvent]:
            raise RuntimeError(f"{CONTENT_MARKER} leaked")
            yield  # pragma: no cover

    manager = RunManager()
    events = await _collect(manager, _start(manager, _agent(tmp_path, Broken())[0]))
    assert events[-1].type == "run_ended"
    assert (events[-1].end_reason, events[-1].error) == ("error", "internal_error")
    await manager.aclose()


def test_golden_events_parse_and_round_trip() -> None:
    lines = (FIXTURES / "run-events.jsonl").read_text(encoding="utf-8").splitlines()
    events = [run_event_adapter.validate_json(line) for line in lines]
    assert [event.type for event in events] == [
        "run_started",
        "tool_call_proposed",
        "tool_call",
        "text",
        "run_ended",
    ]
    for line, event in zip(lines, events, strict=True):
        assert json.loads(event.model_dump_json(by_alias=True)) == json.loads(line)
