"""One enforcement path for every policy enforcement point.

Used by the in-process guard hooks (stateway-harness) and the central service (stateway-service),
so both apply the same order: visibility, decision, approval, then a durable audit record.

Requests are made recordable before anything else: undeclared inputs are dropped, and
identifiers that are not identifier-like are replaced by a digest. A caller or model therefore
cannot carry prompt or tool content into the append-only decision log.
"""

import asyncio
import hashlib
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from pydantic import JsonValue

from .approvals import ApprovalOutcome, ApprovalRequest, Approver, DenyAllApprover, request_approval
from .decision_log import DecisionLog, DecisionRecord
from .pdp import Decision, DecisionRequest, Outcome, PolicyDecisionPoint, undeclared_inputs_reason
from .registry import RegistrySnapshot

__all__ = [
    "Enforcement",
    "Enforcer",
    "Revocations",
    "recordable_identifier",
    "recordable_request",
]


@dataclass(frozen=True, slots=True)
class Revocations:
    """Agents and tools that are denied immediately, before policy is evaluated.

    This is the fast kill switch: the central service reloads it on ``SIGHUP`` without a
    restart. A revocation compiled into the policy bundle has the same effect but needs a
    new bundle.
    """

    agents: frozenset[str] = frozenset()
    tools: frozenset[str] = frozenset()

    def denial(self, request: DecisionRequest) -> tuple[str, str] | None:
        if request.agent_id in self.agents:
            return "revoked_agent", f"Agent {request.agent_id!r} is revoked"
        if request.tool in self.tools:
            return "revoked_tool", f"Tool {request.tool!r} is revoked"
        return None


# Letters, digits and ``._:-``: enough for every registered name, run and call ID and digest.
# Characters that make up email addresses and base64 (``@ / + =``) are left out, so a caller
# can't put an address or encoded content into a record as an "identifier".
_IDENTIFIER = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def recordable_identifier(value: str) -> str:
    """Keep identifier-like values; replace anything else with a short digest. Registered
    agent, tool and intent names always match, so a replaced value can only be denied."""
    if _IDENTIFIER.fullmatch(value):
        return value
    return "sha256:" + hashlib.sha256(value.encode()).hexdigest()[:32]


def recordable_request(
    request: DecisionRequest, registry: RegistrySnapshot
) -> tuple[DecisionRequest, tuple[str, str] | None]:
    """Return the request as it may be recorded, and a denial when inputs were dropped.

    Only inputs the tool declares are kept. Undeclared inputs make the call invalid, so the
    caller gets ``invalid_policy_input`` instead of a decision on the remaining inputs.
    """
    tool = recordable_identifier(request.tool)
    spec = registry.tool(tool)
    declared = spec.inputs if spec is not None else {}
    undeclared = [name for name in request.inputs if name not in declared]
    clean = request.model_copy(
        update={
            "agent_id": recordable_identifier(request.agent_id),
            "tool": tool,
            "intent": recordable_identifier(request.intent),
            "inputs": {k: v for k, v in request.inputs.items() if k in declared},
            "tenant_id": recordable_identifier(request.tenant_id),
            "run_id": recordable_identifier(request.run_id),
            "call_id": recordable_identifier(request.call_id),
        }
    )
    problem = None
    if undeclared and spec is not None:
        problem = ("invalid_policy_input", undeclared_inputs_reason(undeclared))
    return clean, problem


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
        revocations: Revocations | None = None,
    ) -> None:
        self.pdp = pdp
        """Replace to apply a new policy bundle; calls already deciding keep the old one."""
        self.revocations = revocations if revocations is not None else Revocations()
        """Replace to revoke or restore agents and tools; takes effect on the next call."""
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
        """``hidden`` is a capability-plane denial (code, reason) from the tool gateway.

        Every decision and record uses the recordable form of ``request``. A revocation
        outranks every other outcome, and it is checked again after an approval wait, so an
        approval cannot release a call whose agent or tool was revoked meanwhile.
        """
        decision_id = f"dec_{uuid.uuid4().hex}"
        pdp = self.pdp
        request, problem = recordable_request(request, pdp.bundle.registry)
        rejection = self.revocations.denial(request) or hidden or problem
        if rejection is not None:
            decision = _denial(pdp, decision_id, rejection)
        else:
            decision = pdp.decide(request, decision_id=decision_id)
        if self._shadow is not None and problem is None:
            shadow = self._shadow.decide(request, decision_id=f"{decision_id}_shadow")
            await asyncio.to_thread(
                self.log.append, request, shadow, final_outcome=_final(shadow.outcome, None)
            )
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
        if approval is not None and (revoked := self.revocations.denial(request)) is not None:
            decision = _denial(pdp, decision_id, revoked)
        final = _final(decision.outcome, approval)
        # The append fsyncs, so it runs off the event loop; the record is still durable
        # before this returns.
        record = await asyncio.to_thread(
            self.log.append, request, decision, final_outcome=final, approval=approval
        )
        return Enforcement(decision, final, approval, record)


def _denial(pdp: PolicyDecisionPoint, decision_id: str, rejection: tuple[str, str]) -> Decision:
    code, reason = rejection
    return Decision(
        decision_id=decision_id,
        outcome="deny",
        reason_code=code,
        reasons=(reason,),
        policy_ids=(),
        bundle_version=pdp.bundle.version,
        bundle_digest=pdp.bundle.digest,
    )


def _final(outcome: Outcome, approval: ApprovalOutcome | None) -> Literal["allow", "deny"]:
    if outcome == "allow":
        return "allow"
    if outcome == "escalate" and approval is not None and approval.approved:
        return "allow"
    return "deny"
