"""The ``stateway.decision.v1`` audit log: append-only, hash-chained, durable before effect."""

import hashlib
import json
import os
import threading
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from .approvals import ApprovalOutcome
from .pdp import Decision, DecisionRequest

__all__ = [
    "ANCHOR_SCHEMA",
    "DECISION_SCHEMA",
    "GENESIS_HASH",
    "DecisionAnchor",
    "DecisionLog",
    "DecisionLogError",
    "DecisionRecord",
    "read_decisions",
    "verify_decision_lines",
    "verify_decision_log",
]

DECISION_SCHEMA: Final = "stateway.decision.v1"
ANCHOR_SCHEMA: Final = "stateway.decision.anchor.v1"
GENESIS_HASH = "sha256:" + "0" * 64


class DecisionLogError(Exception):
    """The log could not be written durably, or it failed verification."""


class DecisionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    schema_: Literal["stateway.decision.v1"] = Field(default=DECISION_SCHEMA, alias="schema")
    sequence: int = Field(ge=0)
    ts: datetime
    request: DecisionRequest
    decision: Decision
    final_outcome: Literal["allow", "deny"]
    approval: ApprovalOutcome | None = None
    prev_hash: str
    hash: str


class DecisionAnchor(BaseModel):
    """First line of a compacted log: where the kept records continue the chain."""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    schema_: Literal["stateway.decision.anchor.v1"] = Field(default=ANCHOR_SCHEMA, alias="schema")
    sequence: int = Field(ge=0)
    prev_hash: str
    compacted_at: datetime


def _parse(line: str) -> DecisionRecord | DecisionAnchor:
    raw = json.loads(line)
    if isinstance(raw, dict) and raw.get("schema") == ANCHOR_SCHEMA:
        return DecisionAnchor.model_validate(raw)
    return DecisionRecord.model_validate(raw)


def _digest(record: dict[str, object]) -> str:
    body = {key: value for key, value in record.items() if key != "hash"}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


class DecisionLog:
    """Append decisions to a JSONL file and fsync each one before returning.

    The PEP calls :meth:`append` before an action runs. If the append fails, the action
    must not run: audit is a control, so this log fails closed.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._poisoned = False
        path.parent.mkdir(parents=True, exist_ok=True)
        self._sequence, self._last_hash = self._tail()

    def _write_durably(self, data: bytes) -> None:
        """Append and fsync all of ``data``, or leave the file exactly as it was.

        If the append cannot be undone, the log refuses further writes: a later record
        must never chain onto a partial or unacknowledged one.
        """
        try:
            descriptor = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        except OSError as error:
            raise DecisionLogError(f"Decision log write failed: {error.strerror}") from None
        try:
            start = os.fstat(descriptor).st_size
            try:
                view = memoryview(data)
                while view:
                    written = os.write(descriptor, view)
                    if written <= 0:
                        raise OSError(0, "short write")
                    view = view[written:]
                os.fsync(descriptor)
            except OSError as error:
                try:
                    os.ftruncate(descriptor, start)
                    os.fsync(descriptor)
                except OSError:
                    self._poisoned = True
                raise DecisionLogError(f"Decision log write failed: {error.strerror}") from None
        finally:
            os.close(descriptor)

    def _trim_unacknowledged_tail(self) -> None:
        """Drop bytes after the last newline. A record is acknowledged only after its full
        line, newline included, was fsynced, so a partial line never authorized an action."""
        with self.path.open("rb+") as stream:
            data = stream.read()
            end = data.rfind(b"\n") + 1
            if end != len(data):
                stream.truncate(end)
                stream.flush()
                os.fsync(stream.fileno())

    def _tail(self) -> tuple[int, str]:
        if not self.path.exists():
            return 0, GENESIS_HASH
        self._trim_unacknowledged_tail()
        sequence, last_hash = 0, GENESIS_HASH
        with self.path.open(encoding="utf-8") as stream:
            for line in stream:
                entry = _parse(line)
                if isinstance(entry, DecisionAnchor):
                    sequence, last_hash = entry.sequence, entry.prev_hash
                else:
                    sequence, last_hash = entry.sequence + 1, entry.hash
        return sequence, last_hash

    def compact(self, through_sequence: int) -> int:
        """Remove records up to and including ``through_sequence``. Return how many.

        The rewritten file starts with an anchor that carries the chain forward, and it
        replaces the old file atomically, so a crash leaves either the old log or the new
        one. Only compact records that every shipping destination has already shipped.
        """
        with self._lock:
            if not self.path.exists():
                return 0
            lines = self.path.read_text(encoding="utf-8").splitlines(keepends=True)
            entries = [_parse(line) for line in lines]
            records = [e for e in entries if isinstance(e, DecisionRecord)]
            removed = [r for r in records if r.sequence <= through_sequence]
            if not removed:
                return 0
            if through_sequence >= self._sequence:
                raise DecisionLogError("Cannot compact records that have not been written")
            anchor = DecisionAnchor(
                sequence=removed[-1].sequence + 1,
                prev_hash=removed[-1].hash,
                compacted_at=datetime.now(UTC),
            )
            kept = [
                line
                for line, entry in zip(lines, entries, strict=True)
                if isinstance(entry, DecisionRecord) and entry.sequence > through_sequence
            ]
            temporary = self.path.with_name(self.path.name + ".compacting")
            try:
                descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                try:
                    os.write(descriptor, (anchor.model_dump_json(by_alias=True) + "\n").encode())
                    os.write(descriptor, "".join(kept).encode())
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
                os.replace(temporary, self.path)
                directory = os.open(self.path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            except OSError as error:
                temporary.unlink(missing_ok=True)
                raise DecisionLogError(
                    f"Decision log compaction failed: {error.strerror}"
                ) from None
            return len(removed)

    def append(
        self,
        request: DecisionRequest,
        decision: Decision,
        *,
        final_outcome: Literal["allow", "deny"],
        approval: ApprovalOutcome | None = None,
    ) -> DecisionRecord:
        with self._lock:
            draft = DecisionRecord(
                sequence=self._sequence,
                ts=datetime.now(UTC),
                request=request,
                decision=decision,
                final_outcome=final_outcome,
                approval=approval,
                prev_hash=self._last_hash,
                hash="",
            )
            body = draft.model_dump(mode="json", by_alias=True)
            record = draft.model_copy(update={"hash": _digest(body)})
            if self._poisoned:
                raise DecisionLogError("Decision log is unusable after a failed write; restart")
            self._write_durably((record.model_dump_json(by_alias=True) + "\n").encode())
            self._sequence += 1
            self._last_hash = record.hash
            return record


def read_decisions(path: Path) -> Iterator[DecisionRecord]:
    """Yield decision records, skipping a compaction anchor."""
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            entry = _parse(line)
            if isinstance(entry, DecisionRecord):
                yield entry


def verify_decision_lines(lines: Iterable[str]) -> int:
    """Check sequence numbers and the hash chain over records in order. Return the count of
    records. A compaction anchor on the first line sets where the chain starts."""
    expected_prev = GENESIS_HASH
    expected_sequence = 0
    count = 0
    for number, line in enumerate(lines):
        try:
            raw = json.loads(line)
            entry = _parse(line)
        except ValueError:
            raise DecisionLogError(f"Record {number} is not a valid decision record") from None
        if isinstance(entry, DecisionAnchor):
            if number != 0:
                raise DecisionLogError("A compaction anchor may only be the first line")
            expected_prev, expected_sequence = entry.prev_hash, entry.sequence
            continue
        record = entry
        if record.sequence != expected_sequence:
            raise DecisionLogError(
                f"Record {number} has sequence {record.sequence}, expected {expected_sequence}"
            )
        if record.prev_hash != expected_prev:
            raise DecisionLogError(f"Record {number} does not chain to its predecessor")
        if _digest(raw) != record.hash:
            raise DecisionLogError(f"Record {number} was modified")
        expected_prev = record.hash
        expected_sequence += 1
        count += 1
    return count


def verify_decision_log(path: Path) -> int:
    """Check sequence numbers and the hash chain of a local log. Return the record count."""
    with path.open(encoding="utf-8") as stream:
        return verify_decision_lines(stream)
