"""Run lifecycle for hosted runs: start, observe, cancel, and forget (ADR-0009).

A run and its events live in memory only. They are dropped a short while after the run ends,
and a process restart ends every run in flight.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from stateway_harness import (
    Agent,
    AgentEvent,
    AssistantMessage,
    Session,
    UserMessage,
)
from stateway_harness import TextEmitted as _Text
from stateway_harness import ToolCallProposed as _Proposed

from .events import (
    DecisionSummary,
    EndReason,
    RunEnded,
    RunEvent,
    RunStarted,
    TextEmitted,
    ToolCallFinished,
    ToolCallProposed,
)

__all__ = ["RunLimitExceeded", "RunLimits", "RunManager", "RunNotFound", "RunStatus"]

_log = logging.getLogger(__name__)


class RunLimits(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    max_runs: int = Field(default=20, ge=1, le=10_000)
    """Runs in flight across all owners."""
    max_runs_per_owner: int = Field(default=5, ge=1, le=10_000)
    run_timeout_seconds: float = Field(default=600, gt=0)
    """Longest a run may take, approvals included."""
    event_retention_seconds: float = Field(default=300, ge=0)
    """How long a finished run's events stay readable."""
    max_buffered_chars: int = Field(default=4_000_000, ge=1024)
    """Content one run may hold in its event buffer. A run that passes it ends in error."""


class RunLimitExceeded(Exception):
    """Starting this run would pass a limit. ``code`` says which."""

    def __init__(self, code: Literal["too_many_runs", "too_many_runs_for_owner"]) -> None:
        super().__init__(code)
        self.code = code


class RunNotFound(Exception):
    """No such run, or it belongs to someone else. The two are not told apart."""


class _BufferFull(Exception):
    pass


@dataclass(frozen=True, slots=True)
class RunStatus:
    run_id: str
    agent_id: str
    intent: str
    state: Literal["running"] | EndReason
    events: int
    """How many events exist so far; also the sequence of the newest one."""


@dataclass(slots=True)
class _Run:
    run_id: str
    owner: str
    agent_id: str
    intent: str
    tool_content: bool
    events: list[RunEvent] = field(default_factory=list)
    buffered: int = 0
    state: Literal["running"] | EndReason = "running"
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None
    cancel_requested: bool = False

    def append(self, event: RunEvent) -> None:
        self.events.append(event)
        # Wake every reader, then give later readers a fresh event to wait on.
        changed, self.changed = self.changed, asyncio.Event()
        changed.set()

    @property
    def next_sequence(self) -> int:
        return len(self.events) + 1


class RunManager:
    """Runs agents as background tasks and buffers their events for the owner to read.

    The owner is the verified subject that started the run. Only that subject can read,
    cancel or see the run.
    """

    def __init__(self, limits: RunLimits | None = None) -> None:
        self._limits = limits or RunLimits()
        self._runs: dict[str, _Run] = {}
        self._expiries: dict[str, asyncio.TimerHandle] = {}

    def start(
        self,
        agent: Agent,
        prompt: str,
        session: Session,
        *,
        agent_id: str,
        owner: str,
        history: Sequence[UserMessage | AssistantMessage] = (),
        tool_content: bool = False,
    ) -> RunStatus:
        """Start a run and return at once. Must be called from a running event loop."""
        if session.run_id in self._runs:
            raise ValueError("A run with this ID already exists")
        running = [run for run in self._runs.values() if run.state == "running"]
        if len(running) >= self._limits.max_runs:
            raise RunLimitExceeded("too_many_runs")
        if sum(run.owner == owner for run in running) >= self._limits.max_runs_per_owner:
            raise RunLimitExceeded("too_many_runs_for_owner")
        run = _Run(
            run_id=session.run_id,
            owner=owner,
            agent_id=agent_id,
            intent=session.intent,
            tool_content=tool_content,
        )
        self._runs[run.run_id] = run
        run.append(
            RunStarted(
                run_id=run.run_id,
                sequence=run.next_sequence,
                agent_id=run.agent_id,
                intent=run.intent,
            )
        )
        run.task = asyncio.create_task(self._drive(run, agent, prompt, session, tuple(history)))
        # A task cancelled before its first step never reaches its own cleanup.
        run.task.add_done_callback(lambda _: self._finish(run, "cancelled"))
        return _status(run)

    def status(self, run_id: str, owner: str) -> RunStatus:
        return _status(self._owned(run_id, owner))

    def cancel(self, run_id: str, owner: str) -> RunStatus:
        """Ask a run to stop. A run that already ended is left as it is."""
        run = self._owned(run_id, owner)
        if run.state == "running" and run.task is not None:
            run.cancel_requested = True
            run.task.cancel()
        return _status(run)

    async def events(self, run_id: str, owner: str, *, after: int = 0) -> AsyncIterator[RunEvent]:
        """Yield the run's events with a sequence above ``after``, waiting for new ones until
        the run ends."""
        run = self._owned(run_id, owner)
        index = max(0, after)
        while True:
            while index < len(run.events):
                yield run.events[index]
                index += 1
            if run.state != "running":
                return
            await run.changed.wait()

    async def aclose(self) -> None:
        """Cancel every run in flight and forget all of them."""
        tasks = [run.task for run in self._runs.values() if run.task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for handle in self._expiries.values():
            handle.cancel()
        self._expiries.clear()
        self._runs.clear()

    def _owned(self, run_id: str, owner: str) -> _Run:
        run = self._runs.get(run_id)
        if run is None or run.owner != owner:
            raise RunNotFound(run_id)
        return run

    async def _drive(
        self,
        run: _Run,
        agent: Agent,
        prompt: str,
        session: Session,
        history: tuple[UserMessage | AssistantMessage, ...],
    ) -> None:
        reason: EndReason = "error"
        error: str | None = None
        turns = input_tokens = output_tokens = 0
        try:
            async with asyncio.timeout(self._limits.run_timeout_seconds):
                result = await agent.run(
                    prompt,
                    session,
                    history=history,
                    observer=lambda event: self._observe(run, event),
                )
            reason, error, turns = result.end_reason, result.error, result.turns
            input_tokens, output_tokens = result.usage.input_tokens, result.usage.output_tokens
        except TimeoutError:
            reason, error = "timeout", "run_timeout"
        except asyncio.CancelledError:
            reason = "cancelled"
            raise
        except _BufferFull:
            error = "event_buffer_full"
        except Exception as failure:
            # The message could hold content; the operator gets the type only.
            _log.error("Run %s failed (%s)", run.run_id, type(failure).__name__)
            error = "internal_error"
        finally:
            self._finish(
                run,
                reason,
                error=error,
                turns=turns,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
            )

    def _finish(
        self,
        run: _Run,
        reason: EndReason,
        *,
        error: str | None = None,
        turns: int = 0,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> None:
        if run.state != "running":
            return
        run.state = reason
        run.append(
            RunEnded(
                run_id=run.run_id,
                sequence=run.next_sequence,
                end_reason=reason,
                turns=turns,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                error=error,
            )
        )
        if run.run_id in self._runs:
            self._expiries[run.run_id] = asyncio.get_running_loop().call_later(
                self._limits.event_retention_seconds, self._forget, run.run_id
            )

    def _observe(self, run: _Run, event: AgentEvent) -> None:
        sequence = run.next_sequence
        translated: RunEvent
        size = 0
        if isinstance(event, _Text):
            size = len(event.text)
            translated = TextEmitted(
                run_id=run.run_id, sequence=sequence, turn=event.turn, text=event.text
            )
        elif isinstance(event, _Proposed):
            arguments = dict(event.call.arguments) if run.tool_content else None
            size = len(json.dumps(arguments)) if arguments is not None else 0
            translated = ToolCallProposed(
                run_id=run.run_id,
                sequence=sequence,
                turn=event.turn,
                call_id=event.call.id,
                tool=event.call.name,
                arguments=arguments,
            )
        else:
            record = event.record
            content = event.content if run.tool_content else None
            size = len(content) if content is not None else 0
            translated = ToolCallFinished(
                run_id=run.run_id,
                sequence=sequence,
                turn=record.turn,
                call_id=record.call_id,
                tool=record.tool,
                decision=DecisionSummary(
                    decision_id=record.verdict.decision_id,
                    outcome=record.verdict.outcome,
                    reason_code=record.verdict.reason_code,
                    policy_ids=record.verdict.policy_ids,
                    message=record.verdict.message,
                ),
                executed=record.executed,
                is_error=record.is_error,
                result=content,
            )
        run.buffered += size
        if run.buffered > self._limits.max_buffered_chars:
            raise _BufferFull
        run.append(translated)

    def _forget(self, run_id: str) -> None:
        self._runs.pop(run_id, None)
        self._expiries.pop(run_id, None)


def _status(run: _Run) -> RunStatus:
    return RunStatus(
        run_id=run.run_id,
        agent_id=run.agent_id,
        intent=run.intent,
        state=run.state,
        events=len(run.events),
    )
