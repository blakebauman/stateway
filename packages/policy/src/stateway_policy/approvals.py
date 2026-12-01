"""Approval broker protocol for escalated decisions. Timeouts and failures deny."""

import asyncio
from datetime import UTC, datetime
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, JsonValue

__all__ = [
    "ApprovalOutcome",
    "ApprovalRequest",
    "Approver",
    "DenyAllApprover",
    "StaticApprover",
    "request_approval",
]


class ApprovalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    decision_id: str
    agent_id: str
    tool: str
    intent: str
    reasons: tuple[str, ...]
    inputs: dict[str, str | int] = Field(default_factory=dict)
    on_behalf_of: str | None = None
    arguments: dict[str, JsonValue] | None = None
    """The full call arguments, so an approver sees what will run. Kept in the approval
    store only, never in decision records or traces."""


class ApprovalOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    approved: bool
    approver: str
    reason: str
    decided_at: datetime


class Approver(Protocol):
    async def request(self, request: ApprovalRequest) -> ApprovalOutcome: ...


class DenyAllApprover:
    """The default: no approval channel is configured, so every escalation is denied."""

    async def request(self, request: ApprovalRequest) -> ApprovalOutcome:
        return ApprovalOutcome(
            approved=False,
            approver="system",
            reason="No approver is configured",
            decided_at=datetime.now(UTC),
        )


class StaticApprover:
    """Approve or deny everything. Intended for tests and offline examples."""

    def __init__(self, *, approve: bool, approver: str = "static") -> None:
        self._approve = approve
        self._approver = approver
        self.requests: list[ApprovalRequest] = []

    async def request(self, request: ApprovalRequest) -> ApprovalOutcome:
        self.requests.append(request)
        return ApprovalOutcome(
            approved=self._approve,
            approver=self._approver,
            reason="Static approval policy",
            decided_at=datetime.now(UTC),
        )


async def request_approval(
    approver: Approver, request: ApprovalRequest, *, timeout_seconds: float
) -> ApprovalOutcome:
    """Ask the approver; a timeout or an approver error is a denial."""
    try:
        async with asyncio.timeout(timeout_seconds):
            return await approver.request(request)
    except TimeoutError:
        reason = "Approval timed out"
    except Exception as error:
        reason = f"Approver failed ({type(error).__name__})"
    return ApprovalOutcome(
        approved=False, approver="system", reason=reason, decided_at=datetime.now(UTC)
    )
