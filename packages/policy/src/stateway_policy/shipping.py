"""Ship decision-log segments to object storage (ADR-0004, ADR-0007).

The local log stays the durable, fsynced record that gates every action. Shipping runs
afterwards and fails open: an unavailable store delays segments but never blocks a
decision. Each segment is an exact byte copy of a run of complete local records, named by
its sequence range, so the hash chain verifies across segments.

Segments are write-once. The shipper never overwrites an object: a re-upload after a crash
finds the identical object already there and moves on, and an existing object with different
bytes stops shipping with an error instead of being replaced.
"""

import asyncio
import json
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from .decision_log import (
    ANCHOR_SCHEMA,
    DecisionLogError,
    acknowledged_lines,
    verify_decision_lines,
)

__all__ = [
    "FileObjectStore",
    "ObjectStore",
    "SegmentShipper",
    "ShipperStatus",
    "cross_verify",
    "verify_segments",
]

_KEY_PART = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_SEGMENT = re.compile(r"^(\d{12})-(\d{12})\.jsonl$")


class ObjectStore(Protocol):
    async def put_new(self, key: str, data: bytes) -> bool:
        """Create ``key`` only if it doesn't exist. Return False, changing nothing, if it
        does. Implementations must make the check and the write one atomic step."""
        ...

    async def get(self, key: str) -> bytes | None: ...

    async def list_keys(self, prefix: str) -> list[str]: ...


class FileObjectStore:
    """Objects as files under a root directory: local disk or a mounted volume."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, key: str) -> Path:
        parts = key.split("/")
        if not all(_KEY_PART.fullmatch(part) and part not in {".", ".."} for part in parts):
            raise ValueError(f"Invalid object key {key!r}")
        return self.root.joinpath(*parts)

    def _put_new(self, key: str, data: bytes) -> bool:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".partial")
        temporary.write_bytes(data)
        try:
            # A hard link publishes the complete file atomically and fails if the name exists.
            os.link(temporary, path)
        except FileExistsError:
            return False
        finally:
            temporary.unlink(missing_ok=True)
        return True

    async def put_new(self, key: str, data: bytes) -> bool:
        return await asyncio.to_thread(self._put_new, key, data)

    async def get(self, key: str) -> bytes | None:
        path = self._path(key)
        return await asyncio.to_thread(path.read_bytes) if path.is_file() else None

    async def list_keys(self, prefix: str) -> list[str]:
        base = self._path(prefix.rstrip("/"))

        def scan() -> list[str]:
            if not base.is_dir():
                return []
            return sorted(
                path.relative_to(self.root).as_posix()
                for path in base.rglob("*")
                if path.is_file() and not path.name.endswith(".partial")
            )

        return await asyncio.to_thread(scan)


@dataclass(slots=True)
class ShipperStatus:
    destination: str
    shipped_sequence: int = -1
    segments: int = 0
    last_success: datetime | None = None
    last_error: str | None = None
    failures: int = field(default=0)


@dataclass(frozen=True, slots=True)
class _Checkpoint:
    offset: int
    next_sequence: int

    @classmethod
    def read(cls, path: Path, log_path: Path) -> _Checkpoint:
        """A missing or unreadable checkpoint restarts from the oldest local record.
        Re-shipping is safe: overlapping segments must be byte-identical."""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return cls(int(data["offset"]), int(data["next_sequence"]))
        except FileNotFoundError, ValueError, KeyError, TypeError:
            return cls(0, _first_local_sequence(log_path))

    def write(self, path: Path) -> None:
        temporary = path.with_name(path.name + ".partial")
        payload = json.dumps({"offset": self.offset, "next_sequence": self.next_sequence})
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(descriptor, payload.encode())
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        os.replace(temporary, path)


def _first_local_sequence(log_path: Path) -> int:
    if not log_path.exists():
        return 0
    with log_path.open("rb") as stream:
        first = stream.readline()
    try:
        raw = json.loads(first)
    except ValueError:
        return 0
    return int(raw.get("sequence", 0)) if isinstance(raw, dict) else 0


class SegmentShipper:
    """Copy new complete records from a local decision log into segment objects.

    ``name`` identifies the destination; each destination keeps its own checkpoint next to
    the log, so a replica that falls behind never holds back the primary.
    """

    def __init__(
        self,
        log_path: Path,
        store: ObjectStore,
        *,
        name: str,
        prefix: str = "decisions",
        log_id: str = "default",
        max_records: int = 1000,
        max_bytes: int = 8 << 20,
    ) -> None:
        for part in (name, log_id, *prefix.split("/")):
            if not _KEY_PART.fullmatch(part):
                raise ValueError(f"Invalid shipper name, prefix or log ID part {part!r}")
        self._log = log_path
        self._store = store
        self._checkpoint = log_path.with_name(f"{log_path.name}.ship-{name}.json")
        self._prefix = f"{prefix}/{log_id}"
        self._max_records = max_records
        self._max_bytes = max_bytes
        self.status = ShipperStatus(destination=name)
        self._shipping = asyncio.Lock()
        checkpoint = _Checkpoint.read(self._checkpoint, self._log)
        self.status.shipped_sequence = checkpoint.next_sequence - 1

    def _read_batch(self, checkpoint: _Checkpoint) -> tuple[bytes, int, int]:
        """Return the next complete records, their count, and the byte offset after them.

        The stored offset is a hint. Compaction rewrites the file, so when the record at the
        offset is not the expected sequence, the file is scanned from the start instead.
        """
        if not self._log.exists():
            return b"", 0, checkpoint.offset
        with self._log.open("rb") as stream:
            for offset in (checkpoint.offset, 0):
                stream.seek(offset)
                data = stream.read(self._max_bytes)
                try:
                    batch, count, end = self._select(data, offset, checkpoint.next_sequence)
                except ValueError, KeyError:
                    if offset == 0:
                        raise
                    continue  # the hint points into a rewritten file; rescan from the start
                if count or offset == 0:
                    return batch, count, end
        return b"", 0, checkpoint.offset

    def _select(self, data: bytes, offset: int, next_sequence: int) -> tuple[bytes, int, int]:
        chosen: list[bytes] = []
        position = offset
        end = offset
        lines = data.split(b"\n")[:-1]
        if not lines and len(data) == self._max_bytes:
            raise DecisionLogError("A decision record exceeds the segment size limit")
        for line in lines:
            position += len(line) + 1
            raw = json.loads(line)
            if not isinstance(raw, dict) or not isinstance(raw.get("sequence", 0), int):
                raise ValueError("Not a decision log line")
            if raw.get("schema") == ANCHOR_SCHEMA or raw["sequence"] < next_sequence:
                if not chosen:
                    end = position
                continue
            if raw["sequence"] != next_sequence + len(chosen):
                if not chosen and offset != 0:
                    return b"", 0, offset  # stale offset: rescan from the start
                raise DecisionLogError("Local decision log sequence does not match the checkpoint")
            chosen.append(line + b"\n")
            end = position
            if len(chosen) == self._max_records:
                break
        return b"".join(chosen), len(chosen), end

    async def ship_once(self) -> int:
        """Ship at most one segment. Return the number of records shipped.

        One shipment runs at a time: uploads and checkpoint writes for the same destination
        share file names, so two in flight would collide.
        """
        async with self._shipping:
            return await self._ship_once()

    async def _ship_once(self) -> int:
        checkpoint = await asyncio.to_thread(_Checkpoint.read, self._checkpoint, self._log)
        data, count, end = await asyncio.to_thread(self._read_batch, checkpoint)
        if count == 0:
            return 0
        first = checkpoint.next_sequence
        last = first + count - 1
        key = f"{self._prefix}/{first:012d}-{last:012d}.jsonl"
        if not await self._store.put_new(key, data) and await self._store.get(key) != data:
            raise DecisionLogError(
                f"Segment {key} already exists with different content; it was not overwritten"
            )
        await asyncio.to_thread(_Checkpoint(end, last + 1).write, self._checkpoint)
        self.status.shipped_sequence = last
        self.status.segments += 1
        return count

    async def flush(self) -> int:
        """Ship until the local log has nothing new. Return the records shipped."""
        total = 0
        while shipped := await self.ship_once():
            total += shipped
        return total

    async def run(self, *, interval_seconds: float) -> None:
        """Ship forever. Errors are recorded in ``status`` and retried; they never raise.

        Cancelling ``run`` stops the loop but lets an attempt already in progress finish:
        its upload runs in a thread that cancellation cannot stop, so a later
        :meth:`flush` waits for it instead of racing it.
        """
        while True:
            await asyncio.shield(asyncio.ensure_future(self._attempt()))
            await asyncio.sleep(interval_seconds)

    async def _attempt(self) -> None:
        try:
            await self.flush()
            self.status.last_success = datetime.now(UTC)
            self.status.last_error = None
        except Exception as error:
            self.status.failures += 1
            self.status.last_error = type(error).__name__


async def _segment_lines(store: ObjectStore, prefix: str, log_id: str) -> list[str]:
    keys = await store.list_keys(f"{prefix}/{log_id}")
    ranges: list[tuple[int, int, str]] = []
    for key in keys:
        match = _SEGMENT.fullmatch(key.rsplit("/", 1)[-1])
        if match is None:
            raise DecisionLogError(f"Unexpected object {key}")
        ranges.append((int(match[1]), int(match[2]), key))
    ranges.sort(key=lambda item: (item[0], -item[1]))
    lines: list[str] = []
    for first, last, key in ranges:
        if last < first:
            raise DecisionLogError(f"Segment {key} has an empty range")
        if first > len(lines):
            raise DecisionLogError(f"Segments are missing records {len(lines)}-{first - 1}")
        data = await store.get(key)
        if data is None:
            raise DecisionLogError(f"Segment {key} disappeared")
        segment_lines: Sequence[str] = data.decode("utf-8").splitlines()
        if len(segment_lines) != last - first + 1:
            raise DecisionLogError(f"Segment {key} does not match its name")
        overlap = lines[first : last + 1]
        if list(segment_lines[: len(overlap)]) != overlap:
            raise DecisionLogError(f"Segment {key} disagrees with an overlapping segment")
        lines.extend(segment_lines[len(overlap) :])
    return lines


async def cross_verify(
    log_path: Path, store: ObjectStore, *, prefix: str = "decisions", log_id: str = "default"
) -> int:
    """Check a local log against its shipped copy. Return the total records in the chain.

    The local chain alone cannot detect a rewrite by someone with write access to the file.
    The shipped segments start at sequence 0 and are verified independently, so: a local
    compaction anchor must point at the hash of the shipped record before it; records
    present in both must be identical; and the local log must not end before the shipped
    copy does.
    """
    shipped = await _segment_lines(store, prefix, log_id)
    verify_decision_lines(shipped)
    local = await asyncio.to_thread(acknowledged_lines, log_path)
    verify_decision_lines(local)
    start = 0
    if local:
        head = json.loads(local[0])
        if head.get("schema") == ANCHOR_SCHEMA:
            start = int(head["sequence"])
            local = local[1:]
            if start > len(shipped):
                raise DecisionLogError("Local log was compacted past records never shipped")
            expected = json.loads(shipped[start - 1])["hash"] if start else None
            if start and head["prev_hash"] != expected:
                raise DecisionLogError("Local anchor does not match the shipped chain")
    if start + len(local) < len(shipped):
        raise DecisionLogError("Local log ends before the shipped copy: records were removed")
    for offset, line in enumerate(local):
        index = start + offset
        if index < len(shipped) and shipped[index] != line:
            raise DecisionLogError(f"Local record {index} differs from the shipped copy")
    return start + len(local)


async def verify_segments(
    store: ObjectStore, *, prefix: str = "decisions", log_id: str = "default"
) -> int:
    """Download every segment for a log in order and verify the whole chain."""
    lines = await _segment_lines(store, prefix, log_id)
    return verify_decision_lines(lines)
