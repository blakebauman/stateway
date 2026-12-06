"""Skill tiers and eval-gated promotion."""

from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .skill import Skill, lint_skill

__all__ = [
    "EvalEvidence",
    "PromotionError",
    "PromotionPolicy",
    "PromotionRecord",
    "Tier",
    "evidence_shortfalls",
    "promote",
]

type Tier = Literal["domain", "core", "always_on"]


class PromotionError(ValueError):
    def __init__(self, reasons: list[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = tuple(reasons)


class EvalEvidence(BaseModel):
    """Eval results for one exact skill version. Produced by ``stateway-evals``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    skill: str
    skill_digest: str
    suite: str
    cases: int = Field(ge=0)
    pass_rate: float = Field(ge=0, le=1)
    ablation_win_rate: float | None = Field(default=None, ge=0, le=1)


class PromotionPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    min_approvals: int = Field(default=1, ge=1)
    min_cases: int = Field(default=3, ge=1)
    min_pass_rate: float = Field(default=0.8, ge=0, le=1)
    min_ablation_win_rate: float = Field(default=0.5, ge=0, le=1)


class PromotionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    tier: Tier
    approved_by: tuple[str, ...]
    evidence: EvalEvidence | None
    promoted_at: datetime


def evidence_shortfalls(evidence: EvalEvidence, policy: PromotionPolicy | None = None) -> list[str]:
    """Why ``evidence`` is below the bar for a tier above ``domain``. Empty when it meets it."""
    rules = policy if policy is not None else PromotionPolicy()
    reasons: list[str] = []
    if evidence.cases < rules.min_cases:
        reasons.append(f"eval suite has {evidence.cases} cases; needs {rules.min_cases}")
    if evidence.pass_rate < rules.min_pass_rate:
        reasons.append(f"pass rate {evidence.pass_rate:.2f} is below {rules.min_pass_rate:.2f}")
    if evidence.ablation_win_rate is None:
        reasons.append("ablation results are required")
    elif evidence.ablation_win_rate < rules.min_ablation_win_rate:
        reasons.append(
            f"ablation win rate {evidence.ablation_win_rate:.2f} is below "
            f"{rules.min_ablation_win_rate:.2f}"
        )
    return reasons


def promote(
    skill: Skill,
    tier: Tier,
    *,
    approved_by: tuple[str, ...],
    evidence: EvalEvidence | None = None,
    policy: PromotionPolicy | None = None,
) -> PromotionRecord:
    """Gate a tier assignment. Domain needs reviews; core and always-on also need evals
    for this exact digest, including a with/without ablation."""
    rules = policy if policy is not None else PromotionPolicy()
    reasons: list[str] = []
    if errors := [issue for issue in lint_skill(skill) if issue.severity == "error"]:
        reasons += [f"lint {issue.code}: {issue.message}" for issue in errors]
    if len(set(approved_by)) < rules.min_approvals:
        reasons.append(f"needs {rules.min_approvals} distinct approval(s)")
    if tier != "domain":
        if evidence is None:
            reasons.append(f"tier {tier} requires eval evidence")
        else:
            if evidence.skill != skill.name or evidence.skill_digest != skill.digest:
                reasons.append("eval evidence is for a different skill version")
            reasons += evidence_shortfalls(evidence, rules)
    if reasons:
        raise PromotionError(reasons)
    return PromotionRecord(
        tier=tier, approved_by=approved_by, evidence=evidence, promoted_at=datetime.now(UTC)
    )
