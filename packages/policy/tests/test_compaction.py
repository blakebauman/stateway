"""Compacting shipped records out of the local decision log."""

import asyncio
import json
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from stateway_policy import (
    AgentRecord,
    DecisionLog,
    DecisionLogError,
    DecisionRequest,
    FileObjectStore,
    Intent,
    PolicyDecisionPoint,
    RegistrySnapshot,
    SegmentShipper,
    ToolPolicySpec,
    compile_bundle,
    cross_verify,
    read_decisions,
    recent_decisions,
    verify_decision_log,
    verify_segments,
)

PDP = PolicyDecisionPoint(
    compile_bundle(
        RegistrySnapshot(
            version="1",
            tools=(ToolPolicySpec(name="read_doc", inputs={"path": "string"}),),
            agents=(
                AgentRecord(
                    agent_id="docs",
                    version="1",
                    owner="o",
                    persona="p",
                    risk_tier="low",
                    model="m",
                    intents=(Intent(name="answer", description="d", actions=("read_doc",)),),
                ),
            ),
        )
    )
)
REQUEST = DecisionRequest(agent_id="docs", tool="read_doc", intent="answer", inputs={"path": "a"})


def append(log: DecisionLog, count: int) -> None:
    for _ in range(count):
        log.append(REQUEST, PDP.decide(REQUEST), final_outcome="allow")


def test_compaction_keeps_the_chain_verifiable_and_resumable(tmp_path: Path) -> None:
    log = DecisionLog(tmp_path / "decisions.jsonl")
    append(log, 5)
    assert log.compact(2) == 3
    first = json.loads(log.path.read_text().splitlines()[0])
    assert first["schema"] == "stateway.decision.anchor.v1" and first["sequence"] == 3
    assert verify_decision_log(log.path) == 2
    assert [r.sequence for r in read_decisions(log.path)] == [3, 4]
    log.close()
    reopened = DecisionLog(log.path)
    append(reopened, 1)
    assert [r.sequence for r in read_decisions(log.path)] == [3, 4, 5]
    assert verify_decision_log(log.path) == 3
    assert reopened.compact(5) == 3 and verify_decision_log(log.path) == 0
    reopened.close()
    again = DecisionLog(log.path)
    append(again, 1)
    assert [r.sequence for r in read_decisions(log.path)] == [6]
    assert verify_decision_log(log.path) == 1


def test_compaction_refuses_unwritten_records_and_misplaced_anchors(tmp_path: Path) -> None:
    log = DecisionLog(tmp_path / "decisions.jsonl")
    append(log, 2)
    with pytest.raises(DecisionLogError, match="not been written"):
        log.compact(5)
    assert log.compact(0) == 1
    lines = log.path.read_text().splitlines()
    log.path.write_text("\n".join([*lines, lines[0]]) + "\n")
    with pytest.raises(DecisionLogError, match="first line"):
        verify_decision_log(log.path)


@pytest.mark.asyncio
async def test_shipper_resumes_after_the_file_is_rewritten(tmp_path: Path) -> None:
    log = DecisionLog(tmp_path / "decisions.jsonl")
    store = FileObjectStore(tmp_path / "bucket")
    shipper = SegmentShipper(log.path, store, name="primary")
    append(log, 5)
    assert await shipper.flush() == 5
    log.compact(4)
    append(log, 3)
    assert await shipper.flush() == 3
    assert await verify_segments(store) == 8


@settings(max_examples=25, deadline=None)
@given(
    steps=st.lists(
        st.tuples(st.sampled_from(["append", "ship", "compact"]), st.integers(1, 4)),
        max_size=25,
    )
)
def test_any_interleaving_preserves_the_full_chain(
    tmp_path_factory: pytest.TempPathFactory, steps: list[tuple[str, int]]
) -> None:
    root = tmp_path_factory.mktemp("log")
    log = DecisionLog(root / "decisions.jsonl")
    store = FileObjectStore(root / "bucket")
    shipper = SegmentShipper(log.path, store, name="primary", max_records=3)
    total = 0
    for action, amount in steps:
        if action == "append":
            append(log, amount)
            total += amount
        elif action == "ship":
            asyncio.run(shipper.flush())
        elif shipper.status.shipped_sequence - amount >= 0:
            log.compact(shipper.status.shipped_sequence - amount)
    asyncio.run(shipper.flush())
    assert asyncio.run(verify_segments(store)) == total
    if total:
        verify_decision_log(log.path)


@pytest.mark.asyncio
async def test_cross_verify_catches_forged_anchors_and_truncation(tmp_path: Path) -> None:
    """Regression for the review finding: local-only verification accepts these rewrites."""
    log = DecisionLog(tmp_path / "decisions.jsonl")
    store = FileObjectStore(tmp_path / "bucket")
    append(log, 5)
    await SegmentShipper(log.path, store, name="primary").flush()
    log.compact(1)
    append(log, 1)
    assert await cross_verify(log.path, store) == 6
    original = log.path.read_text()
    lines = original.splitlines()
    anchor = json.loads(lines[0])
    # Dropping already-shipped records is a legitimate compaction and still verifies.
    legit = json.dumps(anchor | {"sequence": 3, "prev_hash": json.loads(lines[1])["hash"]})
    log.path.write_text("\n".join([legit, *lines[2:]]) + "\n")
    assert await cross_verify(log.path, store) == 6
    # Dropping the never-shipped record 5 behind a forged anchor is caught.
    unshipped = json.loads(lines[-1])
    forged = json.dumps(anchor | {"sequence": 6, "prev_hash": unshipped["hash"]})
    log.path.write_text(forged + "\n")
    verify_decision_log(log.path)  # the local chain alone cannot tell
    with pytest.raises(DecisionLogError, match="never shipped"):
        await cross_verify(log.path, store)
    # An anchor whose hash disagrees with the shipped record before it is caught.
    wrong = json.dumps(anchor | {"sequence": 3, "prev_hash": "sha256:" + "1" * 64})
    log.path.write_text("\n".join([wrong, *lines[2:]]) + "\n")
    with pytest.raises(DecisionLogError, match=r"does not chain|anchor does not match"):
        await cross_verify(log.path, store)
    log.path.write_text("\n".join(lines[:2]) + "\n")
    verify_decision_log(log.path)
    with pytest.raises(DecisionLogError, match="ends before the shipped copy"):
        await cross_verify(log.path, store)


def test_appends_proceed_and_survive_while_compaction_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for SR-3: compaction must not hold the append lock while it copies."""
    log = DecisionLog(tmp_path / "decisions.jsonl")
    append(log, 5)
    copy = DecisionLog._write_compacted
    finished: list[bool] = []

    def concurrent_append() -> None:
        append(log, 2)
        finished.append(True)

    def slow_copy(self: DecisionLog, temporary: Path, body: bytes) -> None:
        writer = threading.Thread(target=concurrent_append)
        writer.start()
        writer.join(timeout=5)
        copy(self, temporary, body)

    monkeypatch.setattr(DecisionLog, "_write_compacted", slow_copy)
    assert log.compact(2) == 3
    assert finished == [True], "an append blocked behind compaction"
    assert [r.sequence for r in read_decisions(log.path)] == [3, 4, 5, 6]
    assert verify_decision_log(log.path) == 4
    append(log, 1)
    assert verify_decision_log(log.path) == 5


def test_one_writer_per_log_across_processes(tmp_path: Path) -> None:
    """Regression for SR-4: a second writer would fork the hash chain, so it is refused."""
    path = tmp_path / "decisions.jsonl"
    probe = (
        "import sys; from pathlib import Path; from stateway_policy import DecisionLog\n"
        "try:\n    DecisionLog(Path(sys.argv[1]))\nexcept Exception as e:\n"
        "    print(type(e).__name__)\nelse:\n    print('opened')\n"
    )

    def other_process() -> str:
        result = subprocess.run(  # noqa: S603 - fixed interpreter and script
            [sys.executable, "-c", probe, str(path)],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        return result.stdout.strip()

    with DecisionLog(path) as log:
        append(log, 1)
        with pytest.raises(DecisionLogError, match="already open"):
            DecisionLog(path)
        assert other_process() == "DecisionLogError"
    with pytest.raises(DecisionLogError, match="closed"):
        append(log, 1)
    assert other_process() == "opened"
    reopened = DecisionLog(path)
    append(reopened, 1)
    assert verify_decision_log(path) == 2


def test_recent_decisions_reads_newest_first_and_pages_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "decisions.jsonl"
    assert recent_decisions(path, limit=5) == []
    # A small block, so records span several reads and straddle their edges.
    monkeypatch.setattr("stateway_policy.decision_log._READ_BLOCK", 100)
    log = DecisionLog(path)
    append(log, 7)
    newest = recent_decisions(path, limit=3)
    assert [record.sequence for record in newest] == [6, 5, 4]
    older = recent_decisions(path, limit=10, before=4)
    assert [record.sequence for record in older] == [3, 2, 1, 0]
    assert recent_decisions(path, limit=0) == []

    log.compact(through_sequence=2)
    assert [record.sequence for record in recent_decisions(path, limit=10)] == [6, 5, 4, 3]

    # A line still being written is not a record yet.
    with path.open("ab") as stream:
        stream.write(b'{"schema": "stateway.decision.v1", "sequ')
    assert [record.sequence for record in recent_decisions(path, limit=2)] == [6, 5]
    log.close()
