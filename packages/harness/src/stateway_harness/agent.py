"""The governed agent loop."""

import json
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Literal

from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field, JsonValue
from stateway_skills import SkillBundle
from stateway_telemetry import (
    ModelCallTraced,
    RunEnded,
    RunStarted,
    SkillLoaded,
    ToolCallTraced,
    TraceRecorder,
    safe_identifier,
)

from .guard import Guard, GuardVerdict, ToolCallContext, ToolResult
from .messages import (
    AssistantMessage,
    ChatRequest,
    Message,
    ResponseEnd,
    SystemMessage,
    TextDelta,
    ToolCall,
    ToolDefinition,
    ToolMessage,
    Usage,
    UserMessage,
)
from .prompting import system_prompt
from .providers import ModelProvider, ProviderError
from .tools import SKILL_TOOL_NAME, PolicyInputType, ToolSource

__all__ = [
    "Agent",
    "AgentConfig",
    "AgentEvent",
    "CompositeToolSource",
    "RunResult",
    "Session",
    "TextEmitted",
    "ToolCallFinished",
    "ToolCallProposed",
    "ToolCallRecord",
]


class AgentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    agent_id: str
    agent_version: str
    model: str
    persona: str
    skills: tuple[str, ...] = ()
    max_turns: int = Field(default=8, ge=1, le=64)
    policy_bundle_digest: str


class Session(BaseModel):
    """One run bound to exactly one declared intent."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    intent: str
    run_id: str = Field(default_factory=lambda: f"run_{uuid.uuid4().hex}")
    tenant_id: str = "default"
    on_behalf_of: str | None = Field(default=None, min_length=1, max_length=256)
    """The verified user this run acts for. The embedding application sets it from its own
    authentication; the model cannot."""


@dataclass(frozen=True, slots=True)
class ToolCallRecord:
    turn: int
    call_id: str
    tool: str
    verdict: GuardVerdict
    executed: bool
    is_error: bool


@dataclass(frozen=True, slots=True)
class TextEmitted:
    """Model text as it streams."""

    turn: int
    text: str


@dataclass(frozen=True, slots=True)
class ToolCallProposed:
    """The model asked for a tool call. No decision has been made yet."""

    turn: int
    call: ToolCall


@dataclass(frozen=True, slots=True)
class ToolCallFinished:
    """A tool call was decided and, if allowed, run. ``content`` is what the model receives."""

    record: ToolCallRecord
    call: ToolCall
    content: str


type AgentEvent = TextEmitted | ToolCallProposed | ToolCallFinished
"""What a run reports to its observer while it runs. Events carry prompts' answers and tool
content, so an observer must treat them like the conversation itself: they never belong in a
trace or a decision record."""


@dataclass(slots=True)
class RunResult:
    run_id: str
    end_reason: Literal["completed", "max_turns", "error"]
    final_text: str
    turns: int
    usage: Usage
    messages: list[Message] = field(default_factory=list)
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    error: str | None = None


class CompositeToolSource:
    """Route calls to the source that offers the tool to this agent."""

    def __init__(self, sources: Sequence[ToolSource]) -> None:
        self._sources = tuple(sources)

    def definitions(self, agent_id: str) -> list[ToolDefinition]:
        seen: dict[str, ToolDefinition] = {}
        for source in self._sources:
            for definition in source.definitions(agent_id):
                if definition.name in seen:
                    raise ValueError(f"Two tool sources offer {definition.name!r}")
                seen[definition.name] = definition
        return list(seen.values())

    def _route(self, agent_id: str, tool: str) -> ToolSource | None:
        for source in self._sources:
            if any(d.name == tool for d in source.definitions(agent_id)):
                return source
        return None

    def policy_inputs(self, tool: str) -> Mapping[str, PolicyInputType]:
        for source in self._sources:
            if inputs := source.policy_inputs(tool):
                return inputs
        return {}

    def denial(self, agent_id: str, tool: str) -> tuple[str, str] | None:
        if self._route(agent_id, tool) is not None:
            return None
        for source in self._sources:
            if (reason := source.denial(agent_id, tool)) is not None and reason[
                0
            ] != "unknown_tool":
                return reason
        return "unknown_tool", f"Tool {tool!r} is not available to agent {agent_id!r}"

    async def call(
        self, agent_id: str, tool: str, arguments: Mapping[str, JsonValue]
    ) -> ToolResult:
        source = self._route(agent_id, tool)
        if source is None:
            return ToolResult(content=f"Tool {tool!r} is not available", is_error=True)
        return await source.call(agent_id, tool, arguments)


def _argument_errors(definition: ToolDefinition, arguments: Mapping[str, JsonValue]) -> list[str]:
    validator = Draft202012Validator(definition.parameters)
    return [
        f"{'/'.join(map(str, error.absolute_path)) or '(root)'}: {error.message}"
        for error in sorted(validator.iter_errors(dict(arguments)), key=lambda e: str(e.path))
    ][:10]


def _policy_inputs(
    declared: Mapping[str, PolicyInputType], arguments: Mapping[str, JsonValue]
) -> dict[str, str | int]:
    """Copy only the declared policy inputs. Values of the wrong type are left out so the
    decision point denies the call as an invalid input."""
    inputs: dict[str, str | int] = {}
    for name, kind in declared.items():
        value = arguments.get(name)
        if kind in ("string", "path") and isinstance(value, str):
            inputs[name] = value
        elif kind == "long" and isinstance(value, int) and not isinstance(value, bool):
            inputs[name] = value
    return inputs


class Agent:
    def __init__(
        self,
        provider: ModelProvider,
        config: AgentConfig,
        *,
        tools: ToolSource,
        guard: Guard,
        telemetry: TraceRecorder,
        skills: SkillBundle | None = None,
    ) -> None:
        self._provider = provider
        self._config = config
        self._tools = tools
        self._guard = guard
        self._telemetry = telemetry
        self._skills = skills

    async def run(
        self,
        prompt: str,
        session: Session,
        *,
        history: Sequence[UserMessage | AssistantMessage] = (),
        observer: Callable[[AgentEvent], None] | None = None,
    ) -> RunResult:
        """Run one session. ``history`` is earlier user and assistant text from the same
        conversation, held by the caller. ``observer`` is called with each event as it
        happens; if it raises, the run stops with that exception."""
        config = self._config
        if any(isinstance(turn, AssistantMessage) and turn.tool_calls for turn in history):
            # A tool call without its result isn't a conversation a provider accepts, and a
            # caller must not be able to put tool activity into the model's context.
            raise ValueError("History may hold only user and assistant text")
        summaries = self._skills.summaries(config.skills) if self._skills is not None else []
        messages: list[Message] = [
            SystemMessage(content=system_prompt(config.persona, session.intent, summaries)),
            *history,
            UserMessage(content=prompt),
        ]
        result = RunResult(
            run_id=session.run_id, end_reason="max_turns", final_text="", turns=0, usage=Usage()
        )
        common = {
            "run_id": safe_identifier(session.run_id),
            "tenant_id": safe_identifier(session.tenant_id),
        }
        self._telemetry.emit(
            RunStarted(
                **common,
                agent_id=config.agent_id,
                agent_version=config.agent_version,
                model=config.model,
                intent=safe_identifier(session.intent),
                policy_bundle_digest=config.policy_bundle_digest,
                skill_bundle_digest=self._skills.digest if self._skills is not None else None,
                skill_bundle_key_id=self._skills.signature.key_id
                if self._skills is not None and self._skills.signature is not None
                else None,
            )
        )
        active_skill: tuple[str, str] | None = None
        for turn in range(1, config.max_turns + 1):
            result.turns = turn
            definitions = self._tools.definitions(config.agent_id)
            started = time.monotonic()
            try:
                response = await self._complete(
                    ChatRequest(
                        model=config.model, messages=tuple(messages), tools=tuple(definitions)
                    ),
                    turn,
                    observer,
                )
            except ProviderError as error:
                result.end_reason, result.error = "error", str(error)
                break
            result.usage = result.usage + response.usage
            self._telemetry.emit(
                ModelCallTraced(
                    **common,
                    turn=turn,
                    model=config.model,
                    input_tokens=response.usage.input_tokens,
                    output_tokens=response.usage.output_tokens,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    finish_reason=safe_identifier(response.finish_reason or "unknown"),
                )
            )
            messages.append(response.message)
            if not response.message.tool_calls:
                result.end_reason = "completed"
                result.final_text = response.message.content
                break
            by_name = {definition.name: definition for definition in definitions}
            for call in response.message.tool_calls:
                if observer is not None:
                    observer(ToolCallProposed(turn=turn, call=call))
                active_skill = await self._tool_call(
                    call, by_name, session, turn, active_skill, messages, result
                )
                if observer is not None:
                    observer(
                        ToolCallFinished(
                            record=result.tool_calls[-1],
                            call=call,
                            content=messages[-1].content,
                        )
                    )
        self._telemetry.emit(
            RunEnded(
                **common,
                reason=result.end_reason,
                turns=result.turns,
                input_tokens=result.usage.input_tokens,
                output_tokens=result.usage.output_tokens,
            )
        )
        result.messages = messages
        return result

    async def _complete(
        self,
        request: ChatRequest,
        turn: int,
        observer: Callable[[AgentEvent], None] | None,
    ) -> ResponseEnd:
        final: ResponseEnd | None = None
        async for event in self._provider.stream(request):
            if isinstance(event, ResponseEnd):
                final = event
            elif isinstance(event, TextDelta) and observer is not None and event.text:
                observer(TextEmitted(turn=turn, text=event.text))
        if final is None:
            raise ProviderError("The model stream ended without a final response")
        return final

    async def _tool_call(
        self,
        call: ToolCall,
        definitions: Mapping[str, ToolDefinition],
        session: Session,
        turn: int,
        active_skill: tuple[str, str] | None,
        messages: list[Message],
        result: RunResult,
    ) -> tuple[str, str] | None:
        config = self._config
        started = time.monotonic()
        definition = definitions.get(call.name)
        errors = _argument_errors(definition, call.arguments) if definition is not None else []
        context = ToolCallContext(
            run_id=session.run_id,
            turn=turn,
            agent_id=config.agent_id,
            intent=session.intent,
            tenant_id=session.tenant_id,
            on_behalf_of=session.on_behalf_of,
            call=call,
            policy_inputs=_policy_inputs(self._tools.policy_inputs(call.name), call.arguments),
        )
        if errors:
            # Recorded like any denial, with a generic reason: validation messages can echo
            # argument values. The details go back to the model only.
            context = replace(
                context,
                rejection=("invalid_arguments", "Arguments do not match the tool schema"),
            )
        verdict = await self._guard.before_tool_call(context)
        if errors and not verdict.allowed:
            verdict = replace(verdict, message=f"{verdict.message}; {json.dumps(errors)}")
        executed = False
        if verdict.allowed:
            raw = await self._tools.call(config.agent_id, call.name, call.arguments)
            if raw.verdict is not None:
                # The tool source decided and recorded the call itself (central mode).
                verdict = raw.verdict
            executed = verdict.allowed
            tool_result = (
                await self._guard.after_tool_call(context, verdict, raw) if executed else raw
            )
        else:
            tool_result = ToolResult(
                content=f"Denied: {verdict.message} (decision {verdict.decision_id})",
                is_error=True,
            )
        messages.append(
            ToolMessage(
                tool_call_id=call.id, content=tool_result.content, is_error=tool_result.is_error
            )
        )
        if executed and call.name == SKILL_TOOL_NAME and not tool_result.is_error:
            name = call.arguments.get("skill")
            entry = self._skills.entry(name) if self._skills and isinstance(name, str) else None
            if entry is not None:
                active_skill = (entry.name, entry.version)
                self._telemetry.emit(
                    SkillLoaded(
                        run_id=safe_identifier(session.run_id),
                        tenant_id=safe_identifier(session.tenant_id),
                        turn=turn,
                        skill=entry.name,
                        skill_version=entry.version,
                        skill_digest=entry.digest,
                    )
                )
        self._telemetry.emit(
            ToolCallTraced(
                run_id=safe_identifier(session.run_id),
                tenant_id=safe_identifier(session.tenant_id),
                turn=turn,
                call_id=safe_identifier(call.id),
                tool=safe_identifier(call.name),
                # In central mode these come from the service's reply: bound them like any
                # value this process didn't produce, so a trace event can always be built.
                decision_id=safe_identifier(verdict.decision_id),
                outcome=verdict.outcome,
                reason_code=safe_identifier(verdict.reason_code),
                policy_ids=tuple(policy_id[:256] for policy_id in verdict.policy_ids),
                executed=executed,
                is_error=tool_result.is_error,
                duration_ms=int((time.monotonic() - started) * 1000),
                skill=active_skill[0] if active_skill else None,
                skill_version=active_skill[1] if active_skill else None,
            )
        )
        result.tool_calls.append(
            ToolCallRecord(
                turn=turn,
                call_id=call.id,
                tool=call.name,
                verdict=verdict,
                executed=executed,
                is_error=tool_result.is_error,
            )
        )
        return active_skill
