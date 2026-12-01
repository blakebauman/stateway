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
    "DECISION_SCHEMA",
    "GENESIS_HASH",
    "DecisionLog",
    "DecisionLogError",
    "DecisionRecord",
    "read_decisions",
    "verify_decision_lines",
    "verify_decision_log",
]

DECISION_SCHEMA: Final = "stateway.decision.v1"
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
        path.parent.mkdir(parents=True, exist_ok=True)
        self._sequence, self._last_hash = self._tail()

    def _tail(self) -> tuple[int, str]:
        if not self.path.exists():
            return 0, GENESIS_HASH
        records = list(read_decisions(self.path))
        if not records:
            return 0, GENESIS_HASH
        return records[-1].sequence + 1, records[-1].hash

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
            line = record.model_dump_json(by_alias=True) + "\n"
            try:
                descriptor = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                try:
                    os.write(descriptor, line.encode())
                    os.fsync(descriptor)
                finally:
                    os.close(descriptor)
            except OSError as error:
                raise DecisionLogError(f"Decision log write failed: {error.strerror}") from None
            self._sequence += 1
            self._last_hash = record.hash
            return record


def read_decisions(path: Path) -> Iterator[DecisionRecord]:
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            yield DecisionRecord.model_validate_json(line)


def verify_decision_lines(lines: Iterable[str]) -> int:
    """Check sequence numbers and the hash chain over records in order. Return the count."""
    expected_prev = GENESIS_HASH
    count = 0
    for number, line in enumerate(lines):
        try:
            raw = json.loads(line)
            record = DecisionRecord.model_validate(raw)
        except ValueError:
            raise DecisionLogError(f"Record {number} is not a valid decision record") from None
        if record.sequence != number:
            raise DecisionLogError(f"Record {number} has sequence {record.sequence}")
        if record.prev_hash != expected_prev:
            raise DecisionLogError(f"Record {number} does not chain to its predecessor")
        if _digest(raw) != record.hash:
            raise DecisionLogError(f"Record {number} was modified")
        expected_prev = record.hash
        count += 1
    return count


def verify_decision_log(path: Path) -> int:
    """Check sequence numbers and the hash chain of a local log. Return the record count."""
    with path.open(encoding="utf-8") as stream:
        return verify_decision_lines(stream)
