"""The durable approval queue and its approver."""

import asyncio
from pathlib import Path

import pytest
from stateway_policy import (
    ApprovalConflict,
    ApprovalQueue,
    ApprovalRequest,
    QueueApprover,
    request_approval,
)


def ask(decision_id: str) -> ApprovalRequest:
    return ApprovalRequest(
        decision_id=decision_id,
        agent_id="docs",
        tool="write_doc",
        intent="edit",
        reasons=("needs approval",),
        inputs={"path": "docs/a.md"},
    )


async def wait_for_pending(queue: ApprovalQueue, count: int = 1) -> None:
    for _ in range(200):
        if len(await queue.pending()) >= count:
            return
        await asyncio.sleep(0.01)
    raise AssertionError("approval never became pending")


@pytest.mark.asyncio
@pytest.mark.parametrize("approved", [True, False])
async def test_a_person_resolves_a_waiting_request(tmp_path: Path, approved: bool) -> None:
    queue = ApprovalQueue(tmp_path / "approvals.db")
    waiting = asyncio.create_task(
        request_approval(QueueApprover(queue, poll_seconds=0.01), ask("d1"), timeout_seconds=5)
    )
    await wait_for_pending(queue)
    (pending,) = await queue.pending()
    assert pending.request.inputs == {"path": "docs/a.md"}
    await queue.resolve("d1", approved=approved, approver="lead", reason="checked the diff")
    outcome = await waiting
    assert (outcome.approved, outcome.approver, outcome.reason) == (
        approved,
        "lead",
        "checked the diff",
    )
    with pytest.raises(ApprovalConflict):
        await queue.resolve("d1", approved=True, approver="lead", reason="again")
    assert await queue.pending() == []


@pytest.mark.asyncio
async def test_timeout_expires_the_row_so_late_approvals_cannot_apply(tmp_path: Path) -> None:
    queue = ApprovalQueue(tmp_path / "approvals.db")
    outcome = await request_approval(
        QueueApprover(queue, poll_seconds=0.01), ask("d2"), timeout_seconds=0.05
    )
    assert not outcome.approved and outcome.reason == "Approval timed out"
    stored = await queue.outcome("d2")
    assert stored is not None and stored.reason == "Expired before a decision"
    with pytest.raises(ApprovalConflict):
        await queue.resolve("d2", approved=True, approver="lead", reason="too late")


@pytest.mark.asyncio
async def test_rows_pending_from_a_stopped_process_expire_at_startup(tmp_path: Path) -> None:
    first = ApprovalQueue(tmp_path / "approvals.db")
    await first.submit(ask("d3"))
    restarted = ApprovalQueue(tmp_path / "approvals.db")
    assert await restarted.expire_pending() == 1
    assert await restarted.pending() == []
    stored = await restarted.outcome("d3")
    assert stored is not None and not stored.approved and stored.reason == "Expired at startup"
    with pytest.raises(ApprovalConflict):
        await restarted.outcome("unknown")
