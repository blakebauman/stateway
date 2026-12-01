"""Compacting shipped records out of the local decision log."""

import asyncio
import json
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
    read_decisions,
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
    reopened = DecisionLog(log.path)
    append(reopened, 1)
    assert [r.sequence for r in read_decisions(log.path)] == [3, 4, 5]
    assert verify_decision_log(log.path) == 3
    assert reopened.compact(5) == 3 and verify_decision_log(log.path) == 0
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
