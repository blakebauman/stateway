"""Hosted runs (ADR-0009): the service runs an agent for a verified caller.

The caller names an agent it is allowed to run and the intent to bind. The run's tool calls go
through :class:`~stateway_service.calls.ToolCalls`, the same path ``/mcp`` uses, so each call
is decided once and recorded before it runs. Prompts, model output and tool results stay in
memory; see ``stateway_runtime``.
"""

from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue
from stateway_harness import (
    Agent,
    AgentConfig,
    AssistantMessage,
    GuardVerdict,
    ModelProvider,
    Session,
    ToolCallContext,
    ToolDefinition,
    ToolResult,
    UserMessage,
)
from stateway_policy import AgentRecord
from stateway_runtime import RunManager, RunStatus, run_event_adapter
from stateway_telemetry import TraceRecorder

from .calls import CallContext, ToolCalls

__all__ = ["CallerGrant", "HostedRuns", "RunRequest", "build_agent", "sse", "status_body"]


@dataclass(frozen=True, slots=True)
class CallerGrant:
    """What one verified subject may do with hosted runs."""

    agents: frozenset[str]
    tool_content: bool = False
    """Send tool arguments and results in this caller's run events."""
    relays_users: bool = False
    """The caller is a channel that states, per request, the user it relays for."""


@dataclass(frozen=True, slots=True)
class HostedRuns:
    manager: RunManager
    providers: Mapping[str, ModelProvider]
    """Model providers by the model ID pinned in agent records."""
    max_turns: int = 8


class _Turn(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1)


class RunRequest(BaseModel):
    """Body of ``POST /v1/runs``. There is no user field: the user is the verified caller, or
    the user its token says it acts for."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    agent: str = Field(min_length=1, max_length=128)
    intent: str | None = Field(default=None, min_length=1, max_length=128)
    """Required unless the caller's token binds the intent; then it may only repeat it."""
    input: str = Field(min_length=1)
    history: tuple[_Turn, ...] = Field(default=(), max_length=200)
    """Earlier user and assistant text from the same conversation, oldest first."""

    def turns(self) -> tuple[UserMessage | AssistantMessage, ...]:
        return tuple(
            UserMessage(content=turn.content)
            if turn.role == "user"
            else AssistantMessage(content=turn.content)
            for turn in self.history
        )


class _GovernedRun:
    """The run's tool source and guard, both backed by the service's own call path.

    The guard lets every call through to the tool source, and the tool source hands it to
    ``ToolCalls``, which decides, records and only then runs it. The agent reports that
    decision, so nothing is decided twice.
    """

    def __init__(
        self, calls: ToolCalls, *, agent: str, intent: str, on_behalf_of: str, run_id: str
    ) -> None:
        self._calls = calls
        self._agent = agent
        self._intent = intent
        self._user = on_behalf_of
        self._run_id = run_id
        # The agent runs one tool call at a time, so the call being decided is the last one
        # the guard saw.
        self._pending: tuple[int, str] = (1, "unknown")

    def definitions(self, agent_id: str) -> list[ToolDefinition]:
        return [
            ToolDefinition(
                name=tool.name,
                description=tool.description or "",
                parameters=dict(tool.input_schema),
            )
            for tool in self._calls.tools(self._agent)
        ]

    def policy_inputs(self, tool: str) -> Mapping[str, Literal["string", "path", "long"]]:
        # ToolCalls extracts the declared policy inputs from the arguments itself.
        return {}

    def denial(self, agent_id: str, tool: str) -> tuple[str, str] | None:
        # Visibility is checked, and a hidden tool's denial recorded, by ToolCalls.
        return None

    async def before_tool_call(self, context: ToolCallContext) -> GuardVerdict:
        self._pending = (context.turn, context.call.id)
        return GuardVerdict(
            allowed=True,
            decision_id="pending",
            outcome="allow",
            reason_code="decided_by_service",
            message="Decided by the service",
        )

    async def after_tool_call(
        self, context: ToolCallContext, verdict: GuardVerdict, result: ToolResult
    ) -> ToolResult:
        return result

    async def call(
        self, agent_id: str, tool: str, arguments: Mapping[str, JsonValue]
    ) -> ToolResult:
        turn, call_id = self._pending
        outcome = await self._calls.call(
            CallContext(
                agent=self._agent,
                intent=self._intent,
                on_behalf_of=self._user,
                run_id=self._run_id,
                call_id=call_id,
                turn=turn,
                # The agent traces the call itself, with the active skill.
                trace=False,
            ),
            tool,
            arguments,
        )
        return ToolResult(
            content=outcome.text, is_error=outcome.is_error, verdict=_verdict(outcome.decision)
        )


def _verdict(decision: Mapping[str, JsonValue] | None) -> GuardVerdict:
    if decision is None:
        return GuardVerdict(
            allowed=False,
            decision_id="unrecorded",
            outcome="deny",
            reason_code="audit_unavailable",
            message="Denied: the decision could not be recorded",
        )
    outcome = decision.get("outcome")
    policy_ids = decision.get("policy_ids")
    return GuardVerdict(
        allowed=decision.get("final_outcome") == "allow",
        decision_id=str(decision.get("decision_id", "unknown")),
        outcome=outcome if outcome in ("allow", "deny", "escalate") else "deny",  # type: ignore[arg-type]
        reason_code=str(decision.get("reason_code", "unknown")),
        message=str(decision.get("message", "")),
        policy_ids=tuple(str(p) for p in policy_ids) if isinstance(policy_ids, list) else (),
    )


def build_agent(
    record: AgentRecord,
    provider: ModelProvider,
    calls: ToolCalls,
    telemetry: TraceRecorder,
    session: Session,
    *,
    policy_bundle_digest: str,
    max_turns: int,
) -> Agent:
    """An agent whose every tool call goes through ``calls`` under ``session``."""
    if session.on_behalf_of is None:
        raise ValueError("A hosted run always acts for a verified user")
    governed = _GovernedRun(
        calls,
        agent=record.agent_id,
        intent=session.intent,
        on_behalf_of=session.on_behalf_of,
        run_id=session.run_id,
    )
    return Agent(
        provider,
        AgentConfig(
            agent_id=record.agent_id,
            agent_version=record.version,
            model=record.model,
            persona=record.persona,
            skills=record.skills,
            max_turns=max_turns,
            policy_bundle_digest=policy_bundle_digest,
        ),
        tools=governed,
        guard=governed,
        telemetry=telemetry,
        # Used for the skill summaries and skill telemetry. Skill bodies are still served,
        # and decided, by ToolCalls.
        skills=calls.skills,
    )


def status_body(status: RunStatus) -> dict[str, JsonValue]:
    return {
        "run_id": status.run_id,
        "agent": status.agent_id,
        "intent": status.intent,
        "state": status.state,
        "events": status.events,
    }


async def sse(manager: RunManager, run_id: str, owner: str, after: int) -> AsyncIterator[bytes]:
    """The run's events as server-sent events. Each event's ``id`` is its sequence, which a
    reader sends back as ``Last-Event-ID`` to resume."""
    async for event in manager.events(run_id, owner, after=after):
        data = run_event_adapter.dump_json(event, by_alias=True).decode()
        yield f"id: {event.sequence}\nevent: {event.type}\ndata: {data}\n\n".encode()
