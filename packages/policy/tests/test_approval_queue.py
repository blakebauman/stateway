"""The durable approval queue and its approver."""

import asyncio
import os
import stat
from datetime import timedelta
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


@pytest.mark.asyncio
async def test_queue_is_private_shows_arguments_caps_agents_and_owns_its_deadline(
    tmp_path: Path,
) -> None:
    """Regressions for review findings on approvals."""
    queue = ApprovalQueue(tmp_path / "approvals.db")
    assert stat.S_IMODE(os.stat(tmp_path / "approvals.db").st_mode) == 0o600
    request = ask("d10").model_copy(update={"arguments": {"path": "docs/a.md", "content": "x"}})
    waiting = asyncio.create_task(
        QueueApprover(queue, poll_seconds=0.01, timeout_seconds=5).request(request)
    )
    await wait_for_pending(queue)
    (pending,) = await queue.pending()
    assert pending.request.arguments == {"path": "docs/a.md", "content": "x"}
    capped = await QueueApprover(queue, max_pending_per_agent=1).request(ask("d11"))
    assert not capped.approved and "Too many" in capped.reason
    await queue.resolve("d10", approved=True, approver="lead", reason="ok")
    assert (await waiting).approved
    expired = await QueueApprover(queue, poll_seconds=0.01, timeout_seconds=0.05).request(
        ask("d12")
    )
    assert not expired.approved and expired.reason == "Approval timed out"


@pytest.mark.asyncio
async def test_arguments_are_removed_once_decided_and_old_rows_are_purged(
    tmp_path: Path,
) -> None:
    """The queue holds call arguments only while a person may still need them."""
    queue = ApprovalQueue(tmp_path / "approvals.db")
    with_body = {"arguments": {"path": "docs/a.md", "content": "secret body"}}
    for decision_id in ("d20", "d21", "d22"):
        assert await queue.submit(ask(decision_id).model_copy(update=with_body))
    await queue.resolve("d20", approved=True, approver="lead", reason="ok")
    await queue.expire("d21", reason="Approval timed out")
    assert (await queue.request("d20")).arguments is None
    assert (await queue.request("d21")).arguments is None
    assert (await queue.request("d22")).arguments == with_body["arguments"]
    await ApprovalQueue(tmp_path / "approvals.db").expire_pending()
    assert (await queue.request("d22")).arguments is None
    assert await queue.purge(older_than=timedelta(days=1)) == 0
    for name in ("approvals.db", "approvals.db-wal"):
        path = tmp_path / name
        assert not path.exists() or b"secret body" not in path.read_bytes()
    assert await queue.purge(older_than=timedelta(0)) == 3
    with pytest.raises(ApprovalConflict):
        await queue.request("d20")


@pytest.mark.asyncio
async def test_the_pending_cap_holds_under_concurrent_escalations(tmp_path: Path) -> None:
    queue = ApprovalQueue(tmp_path / "approvals.db")
    accepted = await asyncio.gather(
        *(queue.submit(ask(f"d3{i}"), max_pending=3) for i in range(10))
    )
    assert sum(accepted) == 3
    assert await queue.pending_count("docs") == 3
