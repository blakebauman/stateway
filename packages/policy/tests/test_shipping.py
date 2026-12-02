"""Shipping decision-log segments and verifying them in object storage."""

import asyncio
import json
import threading
from pathlib import Path

import pytest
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


def append(log: DecisionLog, count: int) -> None:
    request = DecisionRequest(
        agent_id="docs", tool="read_doc", intent="answer", inputs={"path": "a"}
    )
    for _ in range(count):
        log.append(request, PDP.decide(request), final_outcome="allow")


@pytest.mark.asyncio
async def test_segments_ship_incrementally_and_verify(tmp_path: Path) -> None:
    log = DecisionLog(tmp_path / "local" / "decisions.jsonl")
    store = FileObjectStore(tmp_path / "bucket")
    shipper = SegmentShipper(log.path, store, name="primary", log_id="node-1", max_records=3)
    append(log, 5)
    assert await shipper.flush() == 5
    assert await shipper.flush() == 0
    append(log, 2)
    assert await shipper.flush() == 2
    keys = await store.list_keys("decisions/node-1")
    assert [key.rsplit("/", 1)[-1] for key in keys] == [
        "000000000000-000000000002.jsonl",
        "000000000003-000000000004.jsonl",
        "000000000005-000000000006.jsonl",
    ]
    assert shipper.status.shipped_sequence == 6
    assert await verify_segments(store, log_id="node-1") == 7
    restarted = SegmentShipper(log.path, store, name="primary", log_id="node-1")
    assert restarted.status.shipped_sequence == 6 and await restarted.flush() == 0


@pytest.mark.asyncio
async def test_crash_before_checkpoint_leaves_verifiable_overlap(tmp_path: Path) -> None:
    log = DecisionLog(tmp_path / "decisions.jsonl")
    store = FileObjectStore(tmp_path / "bucket")
    append(log, 2)
    await SegmentShipper(log.path, store, name="primary").flush()
    log.path.with_name("decisions.jsonl.ship-primary.json").unlink()  # checkpoint lost
    append(log, 2)
    await SegmentShipper(log.path, store, name="primary").flush()
    assert len(await store.list_keys("decisions/default")) == 2  # 0-1 and 0-3
    assert await verify_segments(store) == 4


@pytest.mark.asyncio
async def test_tampered_segment_is_detected(tmp_path: Path) -> None:
    log = DecisionLog(tmp_path / "decisions.jsonl")
    store = FileObjectStore(tmp_path / "bucket")
    append(log, 4)
    await SegmentShipper(log.path, store, name="primary", max_records=2).flush()
    _, second = await store.list_keys("decisions/default")
    original = await store.get(second)
    assert original is not None
    # Someone with write access to the bucket replaces the object outside the shipper.
    (tmp_path / "bucket" / second).write_bytes(original.replace(b'"read_doc"', b'"write_doc"', 1))
    with pytest.raises(DecisionLogError, match="modified"):
        await verify_segments(store)


@pytest.mark.asyncio
async def test_missing_segment_is_detected(tmp_path: Path) -> None:
    log = DecisionLog(tmp_path / "decisions.jsonl")
    store = FileObjectStore(tmp_path / "bucket")
    append(log, 6)
    await SegmentShipper(log.path, store, name="primary", max_records=2).flush()
    _, middle, _ = await store.list_keys("decisions/default")
    (tmp_path / "bucket" / middle).unlink()
    with pytest.raises(DecisionLogError, match="missing records 2-3"):
        await verify_segments(store)


@pytest.mark.asyncio
async def test_replica_keeps_its_own_checkpoint(tmp_path: Path) -> None:
    log = DecisionLog(tmp_path / "decisions.jsonl")
    primary = SegmentShipper(log.path, FileObjectStore(tmp_path / "a"), name="primary")
    replica = SegmentShipper(log.path, FileObjectStore(tmp_path / "b"), name="replica")
    append(log, 3)
    assert await primary.flush() == 3
    append(log, 1)
    assert await replica.flush() == 4 and await primary.flush() == 1
    assert await verify_segments(FileObjectStore(tmp_path / "b")) == 4


def test_keys_and_names_are_validated(tmp_path: Path) -> None:
    store = FileObjectStore(tmp_path / "bucket")
    with pytest.raises(ValueError):
        asyncio.run(store.put_new("decisions/../../outside", b"x"))
    with pytest.raises(ValueError):
        SegmentShipper(tmp_path / "d.jsonl", store, name="bad/name")


@pytest.mark.asyncio
async def test_corrupt_checkpoint_falls_back_to_a_safe_rescan(tmp_path: Path) -> None:
    log = DecisionLog(tmp_path / "decisions.jsonl")
    store = FileObjectStore(tmp_path / "bucket")
    append(log, 3)
    await SegmentShipper(log.path, store, name="primary").flush()
    log.path.with_name("decisions.jsonl.ship-primary.json").write_text("")
    append(log, 2)
    await SegmentShipper(log.path, store, name="primary").flush()
    assert await verify_segments(store) == 5


@pytest.mark.asyncio
async def test_cancelled_run_never_overlaps_a_flush(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: cancelling ``run`` left its upload thread running, and the shutdown
    ``flush`` raced it on the same segment and checkpoint files."""
    log = DecisionLog(tmp_path / "decisions.jsonl")
    append(log, 4)
    shipper = SegmentShipper(log.path, FileObjectStore(tmp_path / "store"), name="primary")
    started, release = threading.Event(), threading.Event()
    original = FileObjectStore._put_new

    def slow_put(self: FileObjectStore, key: str, data: bytes) -> bool:
        started.set()
        release.wait(timeout=5)
        return original(self, key, data)

    monkeypatch.setattr(FileObjectStore, "_put_new", slow_put)
    running = asyncio.create_task(shipper.run(interval_seconds=60))
    await asyncio.to_thread(started.wait, 5)
    running.cancel()
    await asyncio.gather(running, return_exceptions=True)
    flushing = asyncio.create_task(shipper.flush())
    await asyncio.sleep(0.05)
    release.set()
    await flushing
    assert shipper.status.shipped_sequence == 3
    assert await verify_segments(FileObjectStore(tmp_path / "store")) == 4


@pytest.mark.asyncio
async def test_segments_are_write_once(tmp_path: Path) -> None:
    """Regression for SR-7: the shipper overwrote existing segment objects."""
    log = DecisionLog(tmp_path / "decisions.jsonl")
    store = FileObjectStore(tmp_path / "bucket")
    append(log, 2)
    key = "decisions/default/000000000000-000000000001.jsonl"
    assert await store.put_new("decisions/default/probe.jsonl", b"a") is True
    assert await store.put_new("decisions/default/probe.jsonl", b"b") is False
    assert await store.get("decisions/default/probe.jsonl") == b"a"
    (tmp_path / "bucket" / "decisions/default/probe.jsonl").unlink()

    # Someone writes a different segment under the name the shipper is about to use.
    forged = b'{"forged": true}\n'
    await store.put_new(key, forged)
    shipper = SegmentShipper(log.path, store, name="primary")
    with pytest.raises(DecisionLogError, match="not overwritten"):
        await shipper.flush()
    assert await store.get(key) == forged
    assert shipper.status.shipped_sequence == -1

    # An identical object, as after a crash between upload and checkpoint, is accepted.
    (tmp_path / "bucket" / key).unlink()
    await SegmentShipper(log.path, store, name="first").flush()
    again = SegmentShipper(log.path, store, name="second")
    assert await again.flush() == 2 and again.status.shipped_sequence == 1
    assert await verify_segments(store) == 2


@pytest.mark.asyncio
async def test_shipping_continues_after_compaction_keeps_more_than_one_read(
    tmp_path: Path,
) -> None:
    """The retained head of a compacted log can be larger than one read window; the shipper
    must scan past it instead of stalling (it once reported success while shipping nothing)."""
    log = DecisionLog(tmp_path / "decisions.jsonl")
    store = FileObjectStore(tmp_path / "bucket")
    shipper = SegmentShipper(log.path, store, name="primary", max_bytes=4096)
    append(log, 60)
    assert await shipper.flush() == 60
    log.compact(shipper.status.shipped_sequence - 40)  # keeps 40 shipped records
    assert log.path.stat().st_size > 4096
    append(log, 5)
    await shipper._attempt()
    assert shipper.status.last_error is None
    assert shipper.status.shipped_sequence == 64
    assert await verify_segments(store) == 65


@pytest.mark.asyncio
async def test_a_lagging_replica_never_stalls_the_primary_after_compaction(
    tmp_path: Path,
) -> None:
    log = DecisionLog(tmp_path / "decisions.jsonl")
    primary = SegmentShipper(log.path, FileObjectStore(tmp_path / "p"), name="primary")
    replica = SegmentShipper(
        log.path, FileObjectStore(tmp_path / "r"), name="replica", max_bytes=2048
    )
    primary._max_bytes = 2048
    append(log, 5)
    await replica.flush()
    append(log, 40)
    await primary.flush()
    log.compact(min(primary.status.shipped_sequence, replica.status.shipped_sequence))
    append(log, 3)
    assert await primary.flush() == 3
    assert await replica.flush() == 43
    assert primary.status.shipped_sequence == replica.status.shipped_sequence == 47


@pytest.mark.asyncio
async def test_after_compaction_an_idle_shipper_rebases_its_checkpoint(tmp_path: Path) -> None:
    log = DecisionLog(tmp_path / "decisions.jsonl")
    shipper = SegmentShipper(log.path, FileObjectStore(tmp_path / "bucket"), name="primary")
    append(log, 10)
    await shipper.flush()
    log.compact(4)
    assert await shipper.flush() == 0
    checkpoint = json.loads(log.path.with_name("decisions.jsonl.ship-primary.json").read_text())
    assert checkpoint["offset"] == log.path.stat().st_size
    assert checkpoint["file_id"] == f"{log.path.stat().st_dev}:{log.path.stat().st_ino}"
    append(log, 1)
    assert await shipper.flush() == 1


@pytest.mark.asyncio
async def test_a_shipper_that_falls_behind_reports_a_stall(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log = DecisionLog(tmp_path / "decisions.jsonl")
    shipper = SegmentShipper(log.path, FileObjectStore(tmp_path / "bucket"), name="primary")
    append(log, 3)

    async def ships_nothing() -> int:
        return 0

    monkeypatch.setattr(shipper, "ship_once", ships_nothing)
    await shipper._attempt()
    assert shipper.status.last_error == "DecisionLogError"
    assert shipper.status.failures == 1
