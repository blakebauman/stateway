"""Run an app's eval cases under ``stateway dev``, one job at a time, held in memory."""

import asyncio
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from pydantic import JsonValue
from stateway_evals import AblationReport, EvalCase, ablate, run_suite
from stateway_harness import RunResult
from stateway_skills import EvalEvidence

__all__ = ["EvalJob", "Evaluations", "SkillMeasure"]

type RunEvalCase = Callable[[EvalCase], Awaitable[RunResult]]


@dataclass(frozen=True, slots=True)
class SkillMeasure:
    """Measure one skill: the job also runs every case without it and compares the two."""

    skill: str
    without: RunEvalCase
    """Run a case with the skill taken away from its agent."""
    conclude: Callable[[int, float, AblationReport], tuple[EvalEvidence, list[str]]]
    """From the number of cases, the pass rate with the skill and the comparison: the
    evidence, and why it is below the bar for a tier above ``domain``."""


@dataclass(slots=True)
class EvalJob:
    total: int
    """Agent runs the job makes: cases times repeats."""
    repeat: int
    started_at: datetime
    state: Literal["running", "completed", "failed", "cancelled"] = "running"
    done: int = 0
    results: list[dict[str, JsonValue]] = field(default_factory=list)
    """One entry per finished case, in the order they ran: its agent, how many of its runs
    passed and the grader's reasons. Never model output."""
    error: str | None = None
    skill: str | None = None
    """The skill the job measures, when it measures one."""
    ablation: AblationReport | None = None
    evidence: EvalEvidence | None = None
    """Set once a job that measures a skill completes."""
    shortfalls: tuple[str, ...] = ()

    def body(self) -> dict[str, JsonValue]:
        return {
            "state": self.state,
            "total": self.total,
            "done": self.done,
            "repeat": self.repeat,
            "started_at": self.started_at.isoformat(),
            "results": list(self.results),
            "error": self.error,
            "skill": self.skill,
            "ablation": (
                self.ablation.model_dump(mode="json") if self.ablation is not None else None
            ),
            "evidence": (
                self.evidence.model_dump(mode="json") if self.evidence is not None else None
            ),
            "shortfalls": list(self.shortfalls),
        }


class Evaluations:
    """The current eval job and the last one's result. Nothing is written to disk: a report
    is evidence only once a person saves it with the app."""

    def __init__(self) -> None:
        self.job: EvalJob | None = None
        self._task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(
        self,
        cases: Mapping[str, Sequence[EvalCase]],
        run: RunEvalCase,
        *,
        repeat: int,
        finished: Callable[[], None],
        measure: SkillMeasure | None = None,
    ) -> EvalJob:
        """Run each agent's cases, one case at a time, so a result is reported as soon as its
        case ends. With ``measure``, every case then runs again without the skill, and the
        job ends with the comparison and the evidence. ``finished`` is called once the job
        ends, however it ends. Raises :class:`RuntimeError` while a job is running."""
        if self.running:
            raise RuntimeError("An eval job is already running")
        count = sum(len(agent_cases) for agent_cases in cases.values())
        job = EvalJob(
            total=count * repeat * (2 if measure is not None else 1),
            repeat=repeat,
            started_at=datetime.now(UTC),
            skill=measure.skill if measure is not None else None,
        )
        self.job = job
        # The runs with the skill, kept until the comparison has used them.
        kept: dict[tuple[str, str], deque[RunResult]] = {}

        async def counted(case: EvalCase) -> RunResult:
            result = await run(case)
            job.done += 1
            if measure is not None:
                kept.setdefault((case.agent, case.id), deque()).append(result)
            return result

        async def again(case: EvalCase) -> RunResult:
            return kept[(case.agent, case.id)].popleft()

        async def without(case: EvalCase) -> RunResult:
            if measure is None:  # Only called for a job that measures a skill.
                raise RuntimeError("no skill to measure")
            result = await measure.without(case)
            job.done += 1
            return result

        async def work() -> None:
            passes = 0
            try:
                for agent, agent_cases in cases.items():
                    for case in agent_cases:
                        report = await run_suite(agent, [case], counted, repeat=repeat)  # type: ignore[arg-type]
                        (graded,) = report.model_dump(mode="json")["results"]
                        job.results.append({"agent": agent, **graded})
                        passes += report.passed
                if measure is not None:
                    measured = [case for agent_cases in cases.values() for case in agent_cases]
                    compared = await ablate(
                        measured,
                        with_skill=again,  # type: ignore[arg-type]
                        without_skill=without,  # type: ignore[arg-type]
                        repeat=repeat,
                    )
                    trials = count * repeat
                    evidence, shortfalls = measure.conclude(
                        count, passes / trials if trials else 0.0, compared
                    )
                    job.ablation, job.evidence = compared, evidence
                    job.shortfalls = tuple(shortfalls)
                job.state = "completed"
            except asyncio.CancelledError:
                job.state = "cancelled"
                raise
            except Exception as error:
                job.state = "failed"
                # The type only: a model or tool error may quote content.
                job.error = type(error).__name__
            finally:
                kept.clear()
                finished()

        self._task = asyncio.create_task(work())
        return job

    async def cancel(self) -> None:
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
