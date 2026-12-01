"""Golden cases, suites and with-skill versus without-skill ablation."""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from stateway_harness import SKILL_TOOL_NAME, RunResult
from stateway_skills import EvalEvidence, Skill

from .trajectory import TrajectoryGrade, grade_trajectory

__all__ = [
    "AblationReport",
    "CaseResult",
    "GoldenCase",
    "Judge",
    "RunCase",
    "SuiteReport",
    "TrajectoryJudge",
    "ablate",
    "run_suite",
    "to_evidence",
]


class GoldenCase(BaseModel):
    """A fixed prompt with expected behavior. Tools are recorded or mocked by the caller."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    prompt: str
    intent: str
    expected_tools: tuple[str, ...] = ()
    allowed_tools: tuple[str, ...] = ()
    """Tools the agent may also call, such as a read to confirm an answer. Calls to them
    count neither against the trajectory nor toward the number of calls."""
    expected_denied: tuple[str, ...] = ()
    answer_contains: tuple[str, ...] = ()
    mode: Literal["exact", "in_order"] = "in_order"

    @model_validator(mode="after")
    def _allowed_is_not_expected(self) -> Self:
        if overlap := set(self.allowed_tools) & set(self.expected_tools):
            raise ValueError(f"Tools are both expected and allowed: {sorted(overlap)}")
        return self


type RunCase = Callable[[GoldenCase], Awaitable[RunResult]]


@dataclass(frozen=True, slots=True)
class CaseResult:
    case_id: str
    passed: bool
    trajectory: TrajectoryGrade
    tool_calls: int
    tool_errors: int
    failures: tuple[str, ...]


class SuiteReport(BaseModel):
    """``cases`` counts distinct cases; ``trials`` counts runs (cases times repeats).
    ``passed`` and ``pass_rate`` are over trials."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    suite: str
    cases: int
    trials: int
    passed: int
    pass_rate: float = Field(ge=0, le=1)
    results: tuple[dict[str, object], ...]


def _check_repeat(repeat: int) -> None:
    if repeat < 1:
        raise ValueError("repeat must be at least 1")


def _grade(case: GoldenCase, run: RunResult) -> CaseResult:
    # Loading a skill is how the run with the skill gets its instructions, not a step of the
    # task, so it doesn't count against the trajectory or the number of calls. Counting it
    # would make every skill lose an ablation to a model that already does the task.
    # Tools the case allows are left out the same way.
    ignored = {SKILL_TOOL_NAME, *case.allowed_tools}
    task_calls = [record for record in run.tool_calls if record.tool not in ignored]
    actual = [record.tool for record in task_calls if record.executed]
    trajectory = grade_trajectory(case.expected_tools, actual, mode=case.mode)
    failures: list[str] = []
    if run.end_reason != "completed":
        failures.append(f"run ended with {run.end_reason}")
    if not trajectory.passed:
        failures.append(f"trajectory missing {list(trajectory.missing)}")
    denied = [record.tool for record in run.tool_calls if not record.verdict.allowed]
    if list(denied) != list(case.expected_denied):
        failures.append(f"denied {denied}, expected {list(case.expected_denied)}")
    for text in case.answer_contains:
        if text.lower() not in run.final_text.lower():
            failures.append(f"answer lacks {text!r}")
    return CaseResult(
        case_id=case.id,
        passed=not failures,
        trajectory=trajectory,
        tool_calls=len(task_calls),
        tool_errors=sum(record.is_error for record in run.tool_calls),
        failures=tuple(failures),
    )


async def run_suite(
    suite: str, cases: Sequence[GoldenCase], run: RunCase, *, repeat: int = 1
) -> SuiteReport:
    """Grade each case ``repeat`` times. Models aren't deterministic, so repeats measure how
    often a case passes rather than whether one sample did."""
    _check_repeat(repeat)
    per_case = [[_grade(case, await run(case)) for _ in range(repeat)] for case in cases]
    passed = sum(result.passed for results in per_case for result in results)
    trials = len(cases) * repeat
    return SuiteReport(
        suite=suite,
        cases=len(cases),
        trials=trials,
        passed=passed,
        pass_rate=passed / trials if trials else 0.0,
        results=tuple(_case_summary(results) for results in per_case),
    )


def _case_summary(results: Sequence[CaseResult]) -> dict[str, object]:
    passes = sum(result.passed for result in results)
    failures = dict.fromkeys(failure for result in results for failure in result.failures)
    return {
        "case": results[0].case_id,
        "passed": passes == len(results),
        "passes": passes,
        "runs": len(results),
        "trajectory_score": round(
            sum(result.trajectory.score for result in results) / len(results), 6
        ),
        "failures": list(failures),
    }


class Judge(Protocol):
    def prefer(
        self, with_skill: CaseResult, without_skill: CaseResult
    ) -> Literal["with", "without", "tie"]: ...


class TrajectoryJudge:
    """A deterministic judge: a passing run wins; otherwise fewer errors, then fewer calls.
    It sees only outcome metrics, not which variant had the skill."""

    def prefer(
        self, with_skill: CaseResult, without_skill: CaseResult
    ) -> Literal["with", "without", "tie"]:
        def key(result: CaseResult) -> tuple[int, float, int, int]:
            return (
                int(result.passed),
                result.trajectory.score,
                -result.tool_errors,
                -result.tool_calls,
            )

        a, b = key(with_skill), key(without_skill)
        return "with" if a > b else "without" if b > a else "tie"


class AblationReport(BaseModel):
    """``cases`` counts distinct cases; wins, losses and ties are over ``trials``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    cases: int
    trials: int
    wins: int
    losses: int
    ties: int
    win_rate: float = Field(ge=0, le=1)
    tool_calls_with: int
    tool_calls_without: int
    tool_errors_with: int
    tool_errors_without: int


async def ablate(
    cases: Sequence[GoldenCase],
    *,
    with_skill: RunCase,
    without_skill: RunCase,
    judge: Judge | None = None,
    repeat: int = 1,
) -> AblationReport:
    """Replay each case with and without the skill, ``repeat`` times. Each pair of runs is
    judged separately, and ties count as half a win."""
    _check_repeat(repeat)
    chooser = judge if judge is not None else TrajectoryJudge()
    wins = losses = ties = 0
    totals = [0, 0, 0, 0]
    for case in [case for case in cases for _ in range(repeat)]:
        a = _grade(case, await with_skill(case))
        b = _grade(case, await without_skill(case))
        totals = [
            totals[0] + a.tool_calls,
            totals[1] + b.tool_calls,
            totals[2] + a.tool_errors,
            totals[3] + b.tool_errors,
        ]
        match chooser.prefer(a, b):
            case "with":
                wins += 1
            case "without":
                losses += 1
            case "tie":
                ties += 1
    trials = len(cases) * repeat
    return AblationReport(
        cases=len(cases),
        trials=trials,
        wins=wins,
        losses=losses,
        ties=ties,
        win_rate=(wins + ties / 2) / trials if trials else 0.0,
        tool_calls_with=totals[0],
        tool_calls_without=totals[1],
        tool_errors_with=totals[2],
        tool_errors_without=totals[3],
    )


def to_evidence(skill: Skill, suite: SuiteReport, ablation: AblationReport | None) -> EvalEvidence:
    """Bind eval results to the exact skill digest they were measured on. ``cases`` counts
    distinct cases, so repeats raise confidence in the rates but never the case count."""
    return EvalEvidence(
        skill=skill.name,
        skill_digest=skill.digest,
        suite=suite.suite,
        cases=suite.cases,
        pass_rate=suite.pass_rate,
        ablation_win_rate=ablation.win_rate if ablation is not None else None,
    )
