"""Ship decision-log segments to object storage (ADR-0004, ADR-0007).

The local log stays the durable, fsynced record that gates every action. Shipping runs
afterwards and fails open: an unavailable store delays segments but never blocks a
decision. Each segment is an exact byte copy of a run of complete local records, named by
its sequence range, so the hash chain verifies across segments and a re-upload after a
crash rewrites the same object.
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

from .decision_log import DecisionLogError, verify_decision_lines

__all__ = [
    "FileObjectStore",
    "ObjectStore",
    "SegmentShipper",
    "ShipperStatus",
    "verify_segments",
]

_KEY_PART = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_SEGMENT = re.compile(r"^(\d{12})-(\d{12})\.jsonl$")


class ObjectStore(Protocol):
    async def put(self, key: str, data: bytes) -> None: ...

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

    def _put(self, key: str, data: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".partial")
        temporary.write_bytes(data)
        os.replace(temporary, path)

    async def put(self, key: str, data: bytes) -> None:
        await asyncio.to_thread(self._put, key, data)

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
    def read(cls, path: Path) -> _Checkpoint:
        if not path.exists():
            return cls(0, 0)
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(int(data["offset"]), int(data["next_sequence"]))

    def write(self, path: Path) -> None:
        temporary = path.with_name(path.name + ".partial")
        temporary.write_text(
            json.dumps({"offset": self.offset, "next_sequence": self.next_sequence}),
            encoding="utf-8",
        )
        os.replace(temporary, path)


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
        checkpoint = _Checkpoint.read(self._checkpoint)
        self.status.shipped_sequence = checkpoint.next_sequence - 1

    def _read_batch(self, checkpoint: _Checkpoint) -> tuple[bytes, int]:
        """Return complete lines after the checkpoint and how many there are."""
        if not self._log.exists():
            return b"", 0
        with self._log.open("rb") as stream:
            stream.seek(checkpoint.offset)
            data = stream.read(self._max_bytes)
        lines = data.split(b"\n")[:-1][: self._max_records]
        if not lines and len(data) == self._max_bytes:
            raise DecisionLogError("A decision record exceeds the segment size limit")
        return b"".join(line + b"\n" for line in lines), len(lines)

    async def ship_once(self) -> int:
        """Ship at most one segment. Return the number of records shipped."""
        checkpoint = await asyncio.to_thread(_Checkpoint.read, self._checkpoint)
        data, count = await asyncio.to_thread(self._read_batch, checkpoint)
        if count == 0:
            return 0
        first = checkpoint.next_sequence
        last = first + count - 1
        sequences = [json.loads(line)["sequence"] for line in data.splitlines()]
        if sequences != list(range(first, last + 1)):
            raise DecisionLogError("Local decision log sequence does not match the checkpoint")
        await self._store.put(f"{self._prefix}/{first:012d}-{last:012d}.jsonl", data)
        await asyncio.to_thread(
            _Checkpoint(checkpoint.offset + len(data), last + 1).write, self._checkpoint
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
        """Ship forever. Errors are recorded in ``status`` and retried; they never raise."""
        while True:
            try:
                await self.flush()
                self.status.last_success = datetime.now(UTC)
                self.status.last_error = None
            except Exception as error:
                self.status.failures += 1
                self.status.last_error = type(error).__name__
            await asyncio.sleep(interval_seconds)


async def verify_segments(
    store: ObjectStore, *, prefix: str = "decisions", log_id: str = "default"
) -> int:
    """Download every segment for a log in order and verify the whole chain."""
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
        # A crash between upload and checkpoint can leave overlapping segments. Overlaps
        # must be byte-identical; only the new tail extends the chain.
        overlap = lines[first : last + 1]
        if list(segment_lines[: len(overlap)]) != overlap:
            raise DecisionLogError(f"Segment {key} disagrees with an overlapping segment")
        lines.extend(segment_lines[len(overlap) :])
    return verify_decision_lines(lines)
