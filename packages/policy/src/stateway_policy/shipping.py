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
import logging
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
    _write_all,
    acknowledged_lines,
    fsync_directory,
    verify_decision_lines,
)

__all__ = [
    "FileObjectStore",
    "ObjectStore",
    "SegmentShipper",
    "ShipperStatus",
    "cross_verify",
    "last_local_sequence",
    "verify_segments",
]

_log = logging.getLogger(__name__)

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
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            _write_all(descriptor, data)
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        try:
            # A hard link publishes the complete file atomically and fails if the name exists.
            # The data is fsynced first, so a published name never holds a partial segment.
            os.link(temporary, path)
        except FileExistsError:
            return False
        finally:
            temporary.unlink(missing_ok=True)
        fsync_directory(path.parent)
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
    """Where a destination's next record starts. ``offset`` is a hint that is valid only for
    the file identified by ``file_id``: compaction replaces the log file, which changes it."""

    offset: int
    next_sequence: int
    file_id: str | None = None

    @classmethod
    def read(cls, path: Path, log_path: Path) -> _Checkpoint:
        """A missing or unreadable checkpoint restarts from the oldest local record.
        Re-shipping is safe: overlapping segments must be byte-identical."""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            file_id = data.get("file_id")
            return cls(
                int(data["offset"]),
                int(data["next_sequence"]),
                file_id if isinstance(file_id, str) else None,
            )
        except FileNotFoundError, ValueError, KeyError, TypeError, AttributeError:
            return cls(0, _first_local_sequence(log_path))

    def write(self, path: Path) -> None:
        temporary = path.with_name(path.name + ".partial")
        payload = json.dumps(
            {"offset": self.offset, "next_sequence": self.next_sequence, "file_id": self.file_id}
        )
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            _write_all(descriptor, payload.encode())
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        os.replace(temporary, path)


def _file_id(descriptor: int) -> str:
    status = os.fstat(descriptor)
    return f"{status.st_dev}:{status.st_ino}"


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


def last_local_sequence(log_path: Path) -> int:
    """The sequence of the last complete record in a local log, or -1 when it has none.
    Reads backwards from the end, so it is cheap on a large log."""
    if not log_path.exists():
        return -1
    with log_path.open("rb") as stream:
        end = stream.seek(0, os.SEEK_END)
        position, tail = end, b""
        while position > 0:
            step = min(64 * 1024, position)
            position -= step
            stream.seek(position)
            tail = stream.read(step) + tail
            lines = tail[: tail.rfind(b"\n") + 1].splitlines()
            if len(lines) >= 2 or (lines and position == 0):
                break
    for line in reversed(tail[: tail.rfind(b"\n") + 1].splitlines()):
        try:
            raw = json.loads(line)
        except ValueError:
            return -1
        if isinstance(raw, dict) and raw.get("schema") == ANCHOR_SCHEMA:
            return int(raw.get("sequence", 0)) - 1
        if isinstance(raw, dict) and isinstance(raw.get("sequence"), int):
            return int(raw["sequence"])
        return -1
    return -1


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

    def _read_batch(self, checkpoint: _Checkpoint) -> tuple[bytes, int, _Checkpoint]:
        """Return the next complete records, their count, and the checkpoint after them.

        The stored offset is used only while the log is the same file it was taken from.
        After compaction replaces the file, the log is scanned from the start, one window
        at a time, past the records already shipped. A scan that finds nothing new still
        returns a checkpoint for the new file, so the next attempt doesn't scan again.
        """
        if not self._log.exists():
            return b"", 0, checkpoint
        with self._log.open("rb") as stream:
            file_id = _file_id(stream.fileno())
            if checkpoint.file_id == file_id:
                stream.seek(checkpoint.offset)
                data = stream.read(self._max_bytes)
                try:
                    batch, count, end = self._select(
                        data, checkpoint.offset, checkpoint.next_sequence, hint=True
                    )
                except ValueError, KeyError:
                    batch, count, end = b"", 0, -1
                if end >= 0:
                    return batch, count, _Checkpoint(end, checkpoint.next_sequence, file_id)
            position = 0
            while True:
                stream.seek(position)
                data = stream.read(self._max_bytes)
                batch, count, end = self._select(
                    data, position, checkpoint.next_sequence, hint=False
                )
                if count or end == position:
                    return batch, count, _Checkpoint(end, checkpoint.next_sequence, file_id)
                position = end

    def _select(
        self, data: bytes, offset: int, next_sequence: int, *, hint: bool
    ) -> tuple[bytes, int, int]:
        """Choose records from ``data``, which starts at ``offset``. Return them, their count
        and the offset after them (or after the records skipped, when none were chosen).
        With ``hint``, an end of -1 means the offset doesn't point at the next record."""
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
                if hint:
                    return b"", 0, -1  # a hint must point exactly at the next record
                if not chosen:
                    end = position
                continue
            if raw["sequence"] != next_sequence + len(chosen):
                if hint and not chosen:
                    return b"", 0, -1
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
        data, count, after = await asyncio.to_thread(self._read_batch, checkpoint)
        if count == 0:
            if after != checkpoint:
                await asyncio.to_thread(after.write, self._checkpoint)
            return 0
        first = checkpoint.next_sequence
        last = first + count - 1
        key = f"{self._prefix}/{first:012d}-{last:012d}.jsonl"
        if not await self._store.put_new(key, data) and await self._store.get(key) != data:
            raise DecisionLogError(
                f"Segment {key} already exists with different content; it was not overwritten"
            )
        await asyncio.to_thread(
            _Checkpoint(after.offset, last + 1, after.file_id).write, self._checkpoint
        )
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
        """Flush, then check that everything written before the flush was shipped. A flush
        that ships nothing while the log is ahead is a stall, and is reported as an error."""
        try:
            target = await asyncio.to_thread(last_local_sequence, self._log)
            await self.flush()
            if self.status.shipped_sequence < target:
                raise DecisionLogError(
                    f"Shipping stalled at record {self.status.shipped_sequence}; "
                    f"the local log is at {target}"
                )
            self.status.last_success = datetime.now(UTC)
            self.status.last_error = None
        except Exception as error:
            self.status.failures += 1
            self.status.last_error = type(error).__name__
            if isinstance(error, DecisionLogError):
                _log.warning(
                    "Decision log shipping to %s failed: %s", self.status.destination, error
                )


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
