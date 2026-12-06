"""Governed tool calls: the one path every call takes in the service.

The MCP handler uses it, and so does anything else in the service that runs a tool for an
agent. It checks visibility and arguments, asks the ``Enforcer`` once, runs the tool only
when the recorded decision allows it, and traces the call.
"""

import json
import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from time import monotonic

from jsonschema import Draft202012Validator
from mcp import types
from pydantic import JsonValue
from stateway_gateway import Gateway
from stateway_knowledge import present
from stateway_policy import SKILL_TOOL, DecisionLogError, DecisionRequest, Enforcer
from stateway_skills import SkillBundle, SkillError
from stateway_telemetry import ToolCallTraced, TraceRecorder, safe_identifier

__all__ = ["CallContext", "CallOutcome", "ToolCalls"]

_log = logging.getLogger(__name__)

_SKILL_SCHEMA: dict[str, JsonValue] = {
    "type": "object",
    "properties": {"skill": {"type": "string", "minLength": 1, "maxLength": 64}},
    "required": ["skill"],
    "additionalProperties": False,
}


@dataclass(frozen=True, slots=True)
class CallContext:
    """Who is calling and under what. Every field comes from verified identity or from the
    service itself, never from the model."""

    agent: str
    intent: str | None
    on_behalf_of: str | None = None
    run_id: str = "unknown"
    call_id: str = "unknown"
    turn: int = 1
    rejection: tuple[str, str] | None = None
    """A denial found before the call reached here, such as an intent that contradicts the
    caller's token. Still recorded."""
    trace: bool = True
    """Emit the ``tool_call`` trace event. False when the caller traces the call itself."""


@dataclass(frozen=True, slots=True)
class CallOutcome:
    text: str
    is_error: bool
    decision: Mapping[str, JsonValue] | None = None
    """The decision that governed the call. None only when it could not be recorded, in
    which case the call was denied."""


def _one_line(text: str, limit: int = 200) -> str:
    """Skill descriptions come from other teams: keep each to one bounded line."""
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _skill_tool(skills: SkillBundle, assigned: tuple[str, ...]) -> types.Tool | None:
    summaries = skills.summaries(assigned)
    if not summaries:
        return None
    listing = "\n".join(f"- {_one_line(s.name, 64)}: {_one_line(s.description)}" for s in summaries)
    return types.Tool(
        name=SKILL_TOOL,
        description=f"Load the full instructions for one of these skills:\n{listing}",
        input_schema=_SKILL_SCHEMA,
    )


def _skill_body(skills: SkillBundle, name: object) -> tuple[str, bool]:
    """The skill's text and whether it is an error."""
    if not isinstance(name, str):
        return "load_skill needs a skill name", True
    try:
        return skills.body(name), False
    except (SkillError, OSError) as error:
        # The detail can name files on this host; it goes to the operator's log only.
        _log.warning("Skill %r could not be served: %s", name[:64], error)
        return "Skill unavailable", True


class ToolCalls:
    def __init__(
        self,
        gateway: Gateway,
        enforcer: Enforcer,
        telemetry: TraceRecorder,
        *,
        tenant_id: str,
        skills: SkillBundle | None = None,
        max_calls_per_agent: int | None = None,
    ) -> None:
        self.gateway = gateway
        self.skills = skills
        """The served skill bundle; a reload swaps it with the rest of the policy state."""
        self._enforcer = enforcer
        self._telemetry = telemetry
        self._tenant = tenant_id
        self._limit = max_calls_per_agent
        self._in_flight: dict[str, int] = {}

    @contextmanager
    def slot(self, agent: str) -> Iterator[tuple[str, str] | None]:
        """Count one call in flight for ``agent``. Yields a denial when it has too many."""
        limit = self._limit
        if limit is not None and self._in_flight.get(agent, 0) >= limit:
            yield ("too_many_calls", f"Agent {agent!r} already has {limit} calls in flight")
            return
        self._in_flight[agent] = self._in_flight.get(agent, 0) + 1
        try:
            yield None
        finally:
            self._in_flight[agent] -= 1
            if not self._in_flight[agent]:
                del self._in_flight[agent]

    def tools(self, agent: str) -> list[types.Tool]:
        """The tools this agent may see, with ``load_skill`` when it has skills assigned."""
        tools = [
            types.Tool(
                name=entry.name,
                description=entry.descriptor.description,
                input_schema=dict(entry.descriptor.input_schema),
            )
            for entry in self.gateway.visible_tools(agent)
        ]
        record = self._enforcer.pdp.bundle.registry.agent(agent)
        skills = self.skills
        if skills is not None and record is not None and record.skills:
            skill_tool = _skill_tool(skills, record.skills)
            if skill_tool is not None:
                tools.append(skill_tool)
        return tools

    async def call(
        self, context: CallContext, tool: str, arguments: Mapping[str, JsonValue]
    ) -> CallOutcome:
        with self.slot(context.agent) as busy:
            return await self._call(context, tool, dict(arguments), busy)

    async def _call(
        self,
        context: CallContext,
        tool: str,
        arguments: dict[str, JsonValue],
        busy: tuple[str, str] | None,
    ) -> CallOutcome:
        started = monotonic()
        gateway = self.gateway
        agent = context.agent
        # load_skill is served from the skill bundle, not an upstream; policy decides which
        # skills an agent may load. The bundle is read once, so a reload never changes it
        # mid-call.
        skills = self.skills
        skill_call = skills is not None and tool == SKILL_TOOL
        entry = None if skill_call else gateway.catalog.get(tool)
        # Visibility first: a hidden tool's schema is never consulted, so its parameters
        # cannot be learned from validation errors.
        rejection: tuple[str, str] | None = None if skill_call else gateway.denial(agent, tool)
        schema = _SKILL_SCHEMA if skill_call else entry.descriptor.input_schema if entry else None
        errors: list[str] = []
        if rejection is None and schema is not None:
            validator = Draft202012Validator(schema)
            errors = [e.message for e in validator.iter_errors(arguments)][:10]
            if errors:
                # Recorded with a generic reason: validation messages can echo argument values.
                rejection = ("invalid_arguments", "Arguments do not match the tool schema")
        declared: Mapping[str, str] = (
            {"skill": "string"} if skill_call else entry.policy_inputs if entry else {}
        )
        inputs: dict[str, str | int] = {}
        for name, kind in declared.items():
            value = arguments.get(name)
            if (kind in ("string", "path") and isinstance(value, str)) or (
                kind == "long" and isinstance(value, int) and not isinstance(value, bool)
            ):
                inputs[name] = value
        request = DecisionRequest(
            agent_id=agent,
            tool=tool,
            intent=context.intent or "unspecified",
            inputs=inputs,
            on_behalf_of=context.on_behalf_of,
            tenant_id=self._tenant,
            run_id=context.run_id,
            call_id=context.call_id,
        )
        try:
            enforcement = await self._enforcer.enforce(
                request, hidden=busy or context.rejection or rejection, arguments=arguments
            )
        except DecisionLogError:
            return CallOutcome("Denied: the decision could not be recorded", is_error=True)
        detail = f"; {json.dumps(errors)}" if errors else ""
        decision_id = enforcement.decision.decision_id
        text = f"Denied: {enforcement.explain()}{detail} (decision {decision_id})"
        is_error = True
        if enforcement.allowed and skill_call and skills is not None:
            text, is_error = _skill_body(skills, arguments.get("skill"))
        elif enforcement.allowed:
            outcome = await gateway.call(agent, tool, arguments, user=context.on_behalf_of)
            text, is_error = outcome.text, outcome.is_error
            if entry is not None and entry.knowledge is not None and not is_error:
                try:
                    text = present(entry.knowledge, text)
                except ValueError:
                    # Not the knowledge format, or cut short: nothing of it reaches the model.
                    text = f"The {entry.knowledge} source did not answer in the knowledge format"
                    is_error = True
        if context.trace:
            self._telemetry.emit(
                ToolCallTraced(
                    run_id=safe_identifier(request.run_id or "unknown"),
                    tenant_id=request.tenant_id[:128] or "default",
                    turn=max(1, context.turn),
                    call_id=safe_identifier(request.call_id or "unknown"),
                    tool=safe_identifier(tool or "unknown"),
                    decision_id=enforcement.decision.decision_id,
                    outcome=enforcement.decision.outcome,
                    reason_code=enforcement.decision.reason_code,
                    policy_ids=enforcement.decision.policy_ids,
                    executed=enforcement.allowed,
                    is_error=is_error,
                    duration_ms=int((monotonic() - started) * 1000),
                )
            )
        # The decision travels with the result, so a client such as the harness can report
        # what the service decided without deciding again.
        return CallOutcome(
            text,
            is_error,
            decision={
                "decision_id": enforcement.decision.decision_id,
                "outcome": enforcement.decision.outcome,
                "final_outcome": enforcement.final_outcome,
                "reason_code": enforcement.decision.reason_code,
                "policy_ids": list(enforcement.decision.policy_ids),
                "message": enforcement.explain(),
            },
        )
