"""Guard hooks: the policy enforcement points before and after every tool call."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol

from stateway_policy import (
    Approver,
    DecisionLog,
    DecisionLogError,
    DecisionRequest,
    Enforcer,
    Outcome,
    PolicyDecisionPoint,
)

from .messages import ToolCall

__all__ = [
    "Guard",
    "GuardVerdict",
    "PolicyGuard",
    "ToolCallContext",
    "ToolResult",
    "VisibilityCheck",
]

type VisibilityCheck = Callable[[str, str], tuple[str, str] | None]


@dataclass(frozen=True, slots=True)
class ToolCallContext:
    run_id: str
    turn: int
    agent_id: str
    intent: str
    tenant_id: str
    call: ToolCall
    policy_inputs: Mapping[str, str | int]
    on_behalf_of: str | None = None
    rejection: tuple[str, str] | None = None
    """A denial found before policy, such as invalid arguments. Still recorded."""


@dataclass(frozen=True, slots=True)
class GuardVerdict:
    allowed: bool
    decision_id: str
    outcome: Outcome
    reason_code: str
    message: str
    policy_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ToolResult:
    content: str
    is_error: bool = False
    verdict: GuardVerdict | None = None
    """Set by a tool source that enforces policy itself, such as a central service. The agent
    then reports this verdict instead of the guard's provisional one."""


class Guard(Protocol):
    async def before_tool_call(self, context: ToolCallContext) -> GuardVerdict: ...

    async def after_tool_call(
        self, context: ToolCallContext, verdict: GuardVerdict, result: ToolResult
    ) -> ToolResult: ...


class PolicyGuard:
    """Ask the gateway, then the decision point; escalate when required; log, then return.

    The decision record is durable before this returns. If anything here fails, the call
    is denied. The decision logic itself is :class:`stateway_policy.Enforcer`, shared with
    the central service.
    """

    def __init__(
        self,
        pdp: PolicyDecisionPoint,
        log: DecisionLog,
        *,
        visibility: VisibilityCheck | None = None,
        approver: Approver | None = None,
        approval_timeout_seconds: float = 300,
        shadow: PolicyDecisionPoint | None = None,
        max_output_chars: int = 16_000,
    ) -> None:
        self._enforcer = Enforcer(
            pdp,
            log,
            approver=approver,
            approval_timeout_seconds=approval_timeout_seconds,
            shadow=shadow,
        )
        self._visibility = visibility
        self._max_output = max_output_chars

    async def before_tool_call(self, context: ToolCallContext) -> GuardVerdict:
        request = DecisionRequest(
            agent_id=context.agent_id,
            tool=context.call.name,
            intent=context.intent,
            inputs=dict(context.policy_inputs),
            on_behalf_of=context.on_behalf_of,
            tenant_id=context.tenant_id,
            run_id=context.run_id,
            call_id=context.call.id,
        )
        try:
            hidden = self._visibility(request.agent_id, request.tool) if self._visibility else None
            hidden = hidden or context.rejection
            enforcement = await self._enforcer.enforce(
                request, hidden=hidden, arguments=context.call.arguments
            )
        except DecisionLogError:
            return _refused("audit_unavailable", "the decision could not be recorded")
        except Exception as error:
            return _refused("guard_error", f"the guard failed ({type(error).__name__})")
        return GuardVerdict(
            allowed=enforcement.allowed,
            decision_id=enforcement.decision.decision_id,
            outcome=enforcement.decision.outcome,
            reason_code=enforcement.decision.reason_code,
            message=enforcement.explain(),
            policy_ids=enforcement.decision.policy_ids,
        )

    async def after_tool_call(
        self, context: ToolCallContext, verdict: GuardVerdict, result: ToolResult
    ) -> ToolResult:
        if len(result.content) > self._max_output:
            return ToolResult(
                content=result.content[: self._max_output] + "\n[output truncated by policy]",
                is_error=result.is_error,
            )
        return result


def _refused(code: str, reason: str) -> GuardVerdict:
    return GuardVerdict(
        allowed=False,
        decision_id="unrecorded",
        outcome="deny",
        reason_code=code,
        message=f"Denied: {reason}, so the action cannot run",
    )
