"""Replay recorded decision requests against a candidate policy bundle."""

from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict

from .decision_log import DecisionRecord
from .pdp import Outcome, PolicyDecisionPoint

__all__ = ["ReplayChange", "ReplayReport", "replay"]


class ReplayChange(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    decision_id: str
    tool: str
    intent: str
    recorded: Outcome
    candidate: Outcome
    candidate_reason_code: str
    candidate_policy_ids: tuple[str, ...]


class ReplayReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    candidate_digest: str
    total: int
    unchanged: int
    changes: tuple[ReplayChange, ...]

    @property
    def newly_denied(self) -> int:
        return sum(change.candidate == "deny" for change in self.changes)

    @property
    def newly_allowed(self) -> int:
        return sum(change.candidate == "allow" for change in self.changes)


def replay(records: Iterable[DecisionRecord], candidate: PolicyDecisionPoint) -> ReplayReport:
    """Re-decide every enforced request. Only declared policy inputs are needed, and they
    are exactly what the log records."""
    total = 0
    changes: list[ReplayChange] = []
    for record in records:
        if record.decision.mode != "enforce":
            continue
        total += 1
        result = candidate.decide(record.request)
        if result.outcome != record.decision.outcome:
            changes.append(
                ReplayChange(
                    decision_id=record.decision.decision_id,
                    tool=record.request.tool,
                    intent=record.request.intent,
                    recorded=record.decision.outcome,
                    candidate=result.outcome,
                    candidate_reason_code=result.reason_code,
                    candidate_policy_ids=result.policy_ids,
                )
            )
    return ReplayReport(
        candidate_digest=candidate.bundle.digest,
        total=total,
        unchanged=total - len(changes),
        changes=tuple(changes),
    )
