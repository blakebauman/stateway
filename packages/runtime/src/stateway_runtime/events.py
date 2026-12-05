"""The ``stateway.run.v1`` event format: what a hosted run reports to the caller that started it.

Unlike trace events, these carry content: model text, and tool arguments and results when the
caller is allowed to see them. They are a wire format only. Nothing here may be written to
disk, logged, or copied into a trace or a decision record.
"""

from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter

__all__ = [
    "RUN_SCHEMA",
    "DecisionSummary",
    "EndReason",
    "RunEnded",
    "RunEvent",
    "RunStarted",
    "TextEmitted",
    "ToolCallFinished",
    "ToolCallProposed",
    "run_event_adapter",
]

RUN_SCHEMA: Final = "stateway.run.v1"

type EndReason = Literal["completed", "max_turns", "error", "cancelled", "timeout"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


class _Event(_Model):
    schema_: Literal["stateway.run.v1"] = Field(default=RUN_SCHEMA, alias="schema")
    run_id: str = Field(min_length=1, max_length=128)
    sequence: int = Field(ge=1)
    """Counts from 1 within a run. A reader resumes by naming the last one it saw."""


class RunStarted(_Event):
    type: Literal["run_started"] = "run_started"
    agent_id: str
    intent: str


class TextEmitted(_Event):
    type: Literal["text"] = "text"
    turn: int = Field(ge=1)
    text: str


class ToolCallProposed(_Event):
    """The model asked for a tool call; the decision is still to come. A call that needs an
    approval stays in this state until someone decides it."""

    type: Literal["tool_call_proposed"] = "tool_call_proposed"
    turn: int = Field(ge=1)
    call_id: str
    tool: str
    arguments: dict[str, JsonValue] | None = None
    """Present only for callers allowed to see tool content."""


class DecisionSummary(_Model):
    decision_id: str
    outcome: Literal["allow", "deny", "escalate"]
    """What policy decided. An ``escalate`` that was approved has ``executed`` true."""
    reason_code: str
    policy_ids: tuple[str, ...] = ()
    message: str


class ToolCallFinished(_Event):
    type: Literal["tool_call"] = "tool_call"
    turn: int = Field(ge=1)
    call_id: str
    tool: str
    decision: DecisionSummary
    executed: bool
    is_error: bool
    result: str | None = None
    """What the model received. Present only for callers allowed to see tool content."""


class RunEnded(_Event):
    type: Literal["run_ended"] = "run_ended"
    end_reason: EndReason
    turns: int = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    error: str | None = None
    """A short code or provider message. Never content."""


type RunEvent = Annotated[
    RunStarted | TextEmitted | ToolCallProposed | ToolCallFinished | RunEnded,
    Field(discriminator="type"),
]

run_event_adapter: TypeAdapter[RunEvent] = TypeAdapter(RunEvent)
