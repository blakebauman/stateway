"""One enforcement path for every policy enforcement point.

Used by the in-process guard hooks (stateway-harness) and the central service (stateway-service),
so both apply the same order: visibility, decision, approval, then a durable audit record.
"""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from pydantic import JsonValue

from .approvals import ApprovalOutcome, ApprovalRequest, Approver, DenyAllApprover, request_approval
from .decision_log import DecisionLog, DecisionRecord
from .pdp import Decision, DecisionRequest, Outcome, PolicyDecisionPoint

__all__ = ["Enforcement", "Enforcer"]


@dataclass(frozen=True, slots=True)
class Enforcement:
    decision: Decision
    final_outcome: Literal["allow", "deny"]
    approval: ApprovalOutcome | None
    record: DecisionRecord

    @property
    def allowed(self) -> bool:
        return self.final_outcome == "allow"

    def explain(self) -> str:
        message = self.decision.explain()
        if self.approval is not None:
            verdict = "approved" if self.approval.approved else "denied"
            message += f"; approval {verdict} by {self.approval.approver}: {self.approval.reason}"
        return message


class Enforcer:
    """Decide, escalate when required, and append the record before returning.

    A failed append raises ``DecisionLogError``; callers must treat that as a denial.
    """

    def __init__(
        self,
        pdp: PolicyDecisionPoint,
        log: DecisionLog,
        *,
        approver: Approver | None = None,
        approval_timeout_seconds: float = 300,
        shadow: PolicyDecisionPoint | None = None,
    ) -> None:
        self.pdp = pdp
        self.log = log
        self._approver = approver if approver is not None else DenyAllApprover()
        self._timeout = approval_timeout_seconds
        self._shadow = shadow

    async def enforce(
        self,
        request: DecisionRequest,
        *,
        hidden: tuple[str, str] | None = None,
        arguments: Mapping[str, JsonValue] | None = None,
    ) -> Enforcement:
        """``hidden`` is a capability-plane denial (code, reason) from the tool gateway."""
        decision_id = f"dec_{uuid.uuid4().hex}"
        if hidden is not None:
            code, reason = hidden
            decision = Decision(
                decision_id=decision_id,
                outcome="deny",
                reason_code=code,
                reasons=(reason,),
                policy_ids=(),
                bundle_version=self.pdp.bundle.version,
                bundle_digest=self.pdp.bundle.digest,
            )
        else:
            decision = self.pdp.decide(request, decision_id=decision_id)
        if self._shadow is not None:
            shadow = self._shadow.decide(request, decision_id=f"{decision_id}_shadow")
            self.log.append(request, shadow, final_outcome=_final(shadow.outcome, None))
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
                    on_behalf_of=request.on_behalf_of,
                    arguments=dict(arguments) if arguments is not None else None,
                ),
                timeout_seconds=self._timeout,
            )
        final = _final(decision.outcome, approval)
        record = self.log.append(request, decision, final_outcome=final, approval=approval)
        return Enforcement(decision, final, approval, record)


def _final(outcome: Outcome, approval: ApprovalOutcome | None) -> Literal["allow", "deny"]:
    if outcome == "allow":
        return "allow"
    if outcome == "escalate" and approval is not None and approval.approved:
        return "allow"
    return "deny"
