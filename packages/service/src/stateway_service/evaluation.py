"""Run an app's eval cases under ``stateway dev``, one job at a time, held in memory."""

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from pydantic import JsonValue
from stateway_evals import EvalCase, run_suite
from stateway_harness import RunResult

__all__ = ["EvalJob", "Evaluations"]

type RunEvalCase = Callable[[EvalCase], Awaitable[RunResult]]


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

    def body(self) -> dict[str, JsonValue]:
        return {
            "state": self.state,
            "total": self.total,
            "done": self.done,
            "repeat": self.repeat,
            "started_at": self.started_at.isoformat(),
            "results": list(self.results),
            "error": self.error,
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
    ) -> EvalJob:
        """Run each agent's cases, one case at a time, so a result is reported as soon as its
        case ends. ``finished`` is called once the job ends, however it ends. Raises
        :class:`RuntimeError` while a job is running."""
        if self.running:
            raise RuntimeError("An eval job is already running")
        total = sum(len(agent_cases) for agent_cases in cases.values()) * repeat
        job = EvalJob(total=total, repeat=repeat, started_at=datetime.now(UTC))
        self.job = job

        async def counted(case: EvalCase) -> RunResult:
            result = await run(case)
            job.done += 1
            return result

        async def work() -> None:
            try:
                for agent, agent_cases in cases.items():
                    for case in agent_cases:
                        report = await run_suite(agent, [case], counted, repeat=repeat)  # type: ignore[arg-type]
                        (graded,) = report.model_dump(mode="json")["results"]
                        job.results.append({"agent": agent, **graded})
                job.state = "completed"
            except asyncio.CancelledError:
                job.state = "cancelled"
                raise
            except Exception as error:
                job.state = "failed"
                # The type only: a model or tool error may quote content.
                job.error = type(error).__name__
            finally:
                finished()

        self._task = asyncio.create_task(work())
        return job

    async def cancel(self) -> None:
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
