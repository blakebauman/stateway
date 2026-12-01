"""Guard hooks: the policy enforcement points before and after every tool call."""

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Literal, Protocol

from doris_policy import (
    ApprovalOutcome,
    ApprovalRequest,
    Approver,
    Decision,
    DecisionLog,
    DecisionLogError,
    DecisionRequest,
    DenyAllApprover,
    Outcome,
    PolicyDecisionPoint,
    request_approval,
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


class Guard(Protocol):
    async def before_tool_call(self, context: ToolCallContext) -> GuardVerdict: ...

    async def after_tool_call(
        self, context: ToolCallContext, verdict: GuardVerdict, result: ToolResult
    ) -> ToolResult: ...


class PolicyGuard:
    """Ask the gateway, then the decision point; escalate when required; log, then return.

    The decision record is durable before this returns. If anything here fails, the call
    is denied.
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
        self._pdp = pdp
        self._log = log
        self._visibility = visibility
        self._approver = approver if approver is not None else DenyAllApprover()
        self._timeout = approval_timeout_seconds
        self._shadow = shadow
        self._max_output = max_output_chars

    async def before_tool_call(self, context: ToolCallContext) -> GuardVerdict:
        request = DecisionRequest(
            agent_id=context.agent_id,
            tool=context.call.name,
            intent=context.intent,
            inputs=dict(context.policy_inputs),
            tenant_id=context.tenant_id,
            run_id=context.run_id,
            call_id=context.call.id,
        )
        try:
            return await self._decide(request)
        except DecisionLogError:
            return GuardVerdict(
                allowed=False,
                decision_id="unrecorded",
                outcome="deny",
                reason_code="audit_unavailable",
                message="Denied: the decision could not be recorded, so the action cannot run",
            )
        except Exception as error:
            return GuardVerdict(
                allowed=False,
                decision_id="unrecorded",
                outcome="deny",
                reason_code="guard_error",
                message=f"Denied: the guard failed ({type(error).__name__})",
            )

    async def _decide(self, request: DecisionRequest) -> GuardVerdict:
        decision_id = f"dec_{uuid.uuid4().hex}"
        hidden = self._visibility(request.agent_id, request.tool) if self._visibility else None
        if hidden is not None:
            code, reason = hidden
            decision = Decision(
                decision_id=decision_id,
                outcome="deny",
                reason_code=code,
                reasons=(reason,),
                policy_ids=(),
                bundle_version=self._pdp.bundle.version,
                bundle_digest=self._pdp.bundle.digest,
            )
        else:
            decision = self._pdp.decide(request, decision_id=decision_id)
        if self._shadow is not None:
            shadow = self._shadow.decide(request, decision_id=f"{decision_id}_shadow")
            self._log.append(request, shadow, final_outcome=_final(shadow.outcome, None))
        approval: ApprovalOutcome | None = None
        if decision.outcome == "escalate":
            approval = await request_approval(
                self._approver,
                ApprovalRequest(
                    decision_id=decision.decision_id,
                    agent_id=request.agent_id,
                    tool=request.tool,
                    intent=request.intent,
                    reasons=decision.reasons,
                    inputs=request.inputs,
                ),
                timeout_seconds=self._timeout,
            )
        final = _final(decision.outcome, approval)
        self._log.append(request, decision, final_outcome=final, approval=approval)
        message = decision.explain()
        if approval is not None:
            verdict = "approved" if approval.approved else "denied"
            message += f"; approval {verdict} by {approval.approver}: {approval.reason}"
        return GuardVerdict(
            allowed=final == "allow",
            decision_id=decision.decision_id,
            outcome=decision.outcome,
            reason_code=decision.reason_code,
            message=message,
            policy_ids=decision.policy_ids,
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


def _final(outcome: Outcome, approval: ApprovalOutcome | None) -> Literal["allow", "deny"]:
    if outcome == "allow":
        return "allow"
    if outcome == "escalate" and approval is not None and approval.approved:
        return "allow"
    return "deny"
