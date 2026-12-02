"""The ``stateway.trace.v1`` event format.

Events carry identifiers, versions, counts and durations only. No field accepts prompt
text, model output, tool arguments or tool results, so content cannot reach a trace by
accident: the models forbid unknown fields.
"""

import hashlib
import re
from datetime import UTC, datetime
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

__all__ = [
    "TRACE_SCHEMA",
    "IntentSelected",
    "ModelCallTraced",
    "RunEnded",
    "RunStarted",
    "SkillLoaded",
    "ToolCallTraced",
    "TraceEvent",
    "safe_identifier",
    "trace_event_adapter",
]

TRACE_SCHEMA: Final = "stateway.trace.v1"

type Identifier = Annotated[str, Field(min_length=1, max_length=128)]


# The same alphabet as decision records: no ``@ / + =``, so an email address or base64
# content can't pass as an identifier.
_SAFE_IDENTIFIER = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def safe_identifier(value: str) -> str:
    """Keep identifier-like values; replace anything else with a short digest, so text a
    model or caller controls cannot be carried into traces."""
    if _SAFE_IDENTIFIER.fullmatch(value):
        return value
    return "sha256:" + hashlib.sha256(value.encode()).hexdigest()[:32]


def _now() -> datetime:
    return datetime.now(UTC)


class _Event(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_: Literal["stateway.trace.v1"] = Field(default=TRACE_SCHEMA, alias="schema")
    ts: datetime = Field(default_factory=_now)
    run_id: Identifier
    tenant_id: Identifier = "default"


class RunStarted(_Event):
    type: Literal["run_started"] = "run_started"
    agent_id: Identifier
    agent_version: Identifier
    model: Identifier
    intent: Identifier
    policy_bundle_digest: Identifier
    skill_bundle_digest: Identifier | None = None
    skill_bundle_key_id: Identifier | None = None


class IntentSelected(_Event):
    """How the session intent was chosen. The request text itself is never recorded."""

    type: Literal["intent_selected"] = "intent_selected"
    agent_id: Identifier
    outcome: Literal["bind", "escalate", "refuse"]
    intent: Identifier | None = None
    probability: float = Field(ge=0, le=1)
    decider_version: Identifier


class ModelCallTraced(_Event):
    type: Literal["model_call"] = "model_call"
    turn: int = Field(ge=1)
    model: Identifier
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    duration_ms: int = Field(ge=0)
    finish_reason: Identifier


class SkillLoaded(_Event):
    type: Literal["skill_loaded"] = "skill_loaded"
    turn: int = Field(ge=1)
    skill: Identifier
    skill_version: Identifier
    skill_digest: Identifier


class ToolCallTraced(_Event):
    type: Literal["tool_call"] = "tool_call"
    turn: int = Field(ge=1)
    call_id: Identifier
    tool: Identifier
    decision_id: Identifier
    outcome: Literal["allow", "deny", "escalate"]
    reason_code: Identifier
    policy_ids: tuple[Annotated[str, Field(max_length=256)], ...] = ()
    executed: bool
    is_error: bool
    duration_ms: int = Field(ge=0)
    skill: Identifier | None = None
    skill_version: Identifier | None = None


class RunEnded(_Event):
    type: Literal["run_ended"] = "run_ended"
    reason: Literal["completed", "max_turns", "error"]
    turns: int = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)


type TraceEvent = Annotated[
    IntentSelected | RunStarted | ModelCallTraced | SkillLoaded | ToolCallTraced | RunEnded,
    Field(discriminator="type"),
]

trace_event_adapter: TypeAdapter[TraceEvent] = TypeAdapter(TraceEvent)
