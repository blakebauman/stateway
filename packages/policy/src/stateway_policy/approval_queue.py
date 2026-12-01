"""A durable approval queue: escalations wait for a human decision recorded in SQLite.

Each escalation becomes a pending row before the agent waits. A person resolves it once,
through the service API or :meth:`ApprovalQueue.resolve`. If the wait times out or is
cancelled, the row becomes ``expired`` and the call is denied. Rows left pending by a
stopped process are expired at startup, because the agent call that was waiting on them no
longer exists.
"""

import asyncio
import json
import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic
from typing import Literal

from pydantic import BaseModel, ConfigDict

from .approvals import ApprovalOutcome, ApprovalRequest

__all__ = ["ApprovalConflict", "ApprovalQueue", "PendingApproval", "QueueApprover"]

type Status = Literal["pending", "approved", "denied", "expired"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS approvals (
    decision_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    request TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'denied', 'expired')),
    approver TEXT,
    reason TEXT,
    decided_at TEXT
)
"""


class ApprovalConflict(Exception):
    """The approval is unknown or no longer pending."""


class PendingApproval(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    created_at: datetime
    request: ApprovalRequest


class ApprovalQueue:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        # The queue holds full call arguments for approvers, so only the owner may read it.
        os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
        with closing(self._connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=5, isolation_level="IMMEDIATE")

    def _submit(self, request: ApprovalRequest) -> None:
        with closing(self._connect()) as db, db:
            db.execute(
                "INSERT INTO approvals (decision_id, created_at, request, status) "
                "VALUES (?, ?, ?, 'pending')",
                (
                    request.decision_id,
                    datetime.now(UTC).isoformat(),
                    request.model_dump_json(),
                ),
            )

    def _resolve(self, decision_id: str, status: Status, approver: str, reason: str) -> None:
        with closing(self._connect()) as db, db:
            changed = db.execute(
                "UPDATE approvals SET status = ?, approver = ?, reason = ?, decided_at = ? "
                "WHERE decision_id = ? AND status = 'pending'",
                (status, approver, reason, datetime.now(UTC).isoformat(), decision_id),
            ).rowcount
        if changed != 1:
            raise ApprovalConflict(f"Approval {decision_id} is unknown or already resolved")

    def _status(self, decision_id: str) -> tuple[Status, str | None, str | None, str | None]:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT status, approver, reason, decided_at FROM approvals WHERE decision_id = ?",
                (decision_id,),
            ).fetchone()
        if row is None:
            raise ApprovalConflict(f"Approval {decision_id} is unknown")
        return row[0], row[1], row[2], row[3]

    def _pending_count(self, agent_id: str) -> int:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT COUNT(*) FROM approvals WHERE status = 'pending' "
                "AND json_extract(request, '$.agent_id') = ?",
                (agent_id,),
            ).fetchone()
        return int(row[0])

    def _pending(self) -> list[PendingApproval]:
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT created_at, request FROM approvals WHERE status = 'pending' "
                "ORDER BY created_at"
            ).fetchall()
        return [
            PendingApproval(
                created_at=datetime.fromisoformat(created),
                request=ApprovalRequest.model_validate(json.loads(request)),
            )
            for created, request in rows
        ]

    def _expire_pending(self) -> int:
        with closing(self._connect()) as db, db:
            return db.execute(
                "UPDATE approvals SET status = 'expired', approver = 'system', "
                "reason = 'Expired at startup', decided_at = ? WHERE status = 'pending'",
                (datetime.now(UTC).isoformat(),),
            ).rowcount

    async def submit(self, request: ApprovalRequest) -> None:
        await asyncio.to_thread(self._submit, request)

    async def resolve(
        self, decision_id: str, *, approved: bool, approver: str, reason: str
    ) -> None:
        """Record a human decision. Raises :class:`ApprovalConflict` unless still pending."""
        status: Status = "approved" if approved else "denied"
        await asyncio.to_thread(self._resolve, decision_id, status, approver, reason)

    async def expire(self, decision_id: str, *, reason: str) -> None:
        """Expire one pending approval, for example when its wait timed out."""
        await asyncio.to_thread(self._resolve, decision_id, "expired", "system", reason)

    async def pending_count(self, agent_id: str) -> int:
        return await asyncio.to_thread(self._pending_count, agent_id)

    async def pending(self) -> list[PendingApproval]:
        return await asyncio.to_thread(self._pending)

    async def expire_pending(self) -> int:
        """Expire every pending row. Call once at startup."""
        return await asyncio.to_thread(self._expire_pending)

    async def outcome(self, decision_id: str) -> ApprovalOutcome | None:
        status, approver, reason, decided_at = await asyncio.to_thread(self._status, decision_id)
        if status == "pending" or decided_at is None:
            return None
        return ApprovalOutcome(
            approved=status == "approved",
            approver=approver or "system",
            reason=reason or status,
            decided_at=datetime.fromisoformat(decided_at),
        )


class QueueApprover:
    """An :class:`~stateway_policy.Approver` that waits for a human decision in the queue.

    With ``timeout_seconds``, the approver enforces its own deadline: it expires the row
    and, if a person approved at that same moment, returns the approval instead, so the
    stored decision and the outcome always agree. Set the enforcer's timeout longer than
    this one. On cancellation the row is expired so a late approval cannot apply.
    ``max_pending_per_agent`` denies new escalations from an agent with too many waiting.
    """

    def __init__(
        self,
        queue: ApprovalQueue,
        *,
        poll_seconds: float = 0.25,
        timeout_seconds: float | None = None,
        max_pending_per_agent: int = 20,
    ) -> None:
        self._queue = queue
        self._poll = poll_seconds
        self._timeout = timeout_seconds
        self._max_pending = max_pending_per_agent

    async def request(self, request: ApprovalRequest) -> ApprovalOutcome:
        if await self._queue.pending_count(request.agent_id) >= self._max_pending:
            return ApprovalOutcome(
                approved=False,
                approver="system",
                reason="Too many approvals are already pending for this agent",
                decided_at=datetime.now(UTC),
            )
        await self._queue.submit(request)
        deadline = None if self._timeout is None else monotonic() + self._timeout
        try:
            while True:
                outcome = await self._queue.outcome(request.decision_id)
                if outcome is not None:
                    return outcome
                if deadline is not None and monotonic() >= deadline:
                    try:
                        await self._queue.expire(request.decision_id, reason="Approval timed out")
                    except ApprovalConflict:
                        pass  # decided at the deadline: the stored decision wins
                    settled = await self._queue.outcome(request.decision_id)
                    if settled is not None:
                        return settled
                await asyncio.sleep(self._poll)
        except BaseException:
            try:
                await asyncio.shield(
                    self._queue.expire(request.decision_id, reason="Expired before a decision")
                )
            except ApprovalConflict:
                pass
            raise
