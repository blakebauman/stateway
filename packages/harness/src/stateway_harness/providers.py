"""The model provider protocol and an offline recorded provider."""

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from .messages import AssistantMessage, ChatRequest, ModelEvent, ResponseEnd, TextDelta, Usage

__all__ = [
    "ModelProvider",
    "ProviderError",
    "RecordedProvider",
    "RecordedResponse",
    "Recording",
    "RecordingMismatch",
    "complete",
]


class ProviderError(Exception):
    """A model call failed. Messages never contain credentials or response bodies."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class ModelProvider(Protocol):
    """Anything that can stream a chat completion. No vendor SDK is required."""

    def stream(self, request: ChatRequest) -> AsyncIterator[ModelEvent]: ...


async def complete(provider: ModelProvider, request: ChatRequest) -> ResponseEnd:
    """Drain a stream and return its final event."""
    final: ResponseEnd | None = None
    async for event in provider.stream(request):
        if isinstance(event, ResponseEnd):
            final = event
    if final is None:
        raise ProviderError("The model stream ended without a final response")
    return final


class RecordedResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    expect_tools: tuple[str, ...] | None = None
    message: AssistantMessage
    usage: Usage = Usage()
    finish_reason: str = "stop"


class Recording(BaseModel):
    """The ``stateway.recording.v1`` offline model recording."""

    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    schema_: Literal["stateway.recording.v1"] = Field(
        default="stateway.recording.v1", alias="schema"
    )
    model: str
    responses: tuple[RecordedResponse, ...]

    @classmethod
    def load(cls, path: Path) -> Recording:
        return cls.model_validate(json.loads(path.read_text(encoding="utf-8")))


class RecordingMismatch(ProviderError):
    """The live request no longer matches what was recorded."""


class RecordedProvider:
    """Replays recorded responses in order, checking the offered tools when recorded."""

    def __init__(self, recording: Recording) -> None:
        self._recording = recording
        self._next = 0
        self.requests: list[ChatRequest] = []

    @property
    def remaining(self) -> int:
        return len(self._recording.responses) - self._next

    async def stream(self, request: ChatRequest) -> AsyncIterator[ModelEvent]:
        self.requests.append(request)
        if request.model != self._recording.model:
            raise RecordingMismatch(f"Recording is for model {self._recording.model!r}")
        if self._next >= len(self._recording.responses):
            raise RecordingMismatch("The recording has no more responses")
        response = self._recording.responses[self._next]
        self._next += 1
        offered = tuple(sorted(tool.name for tool in request.tools))
        if response.expect_tools is not None and offered != tuple(sorted(response.expect_tools)):
            raise RecordingMismatch(
                f"Response {self._next} expected tools {sorted(response.expect_tools)}, "
                f"got {list(offered)}"
            )
        if response.message.content:
            yield TextDelta(text=response.message.content)
        yield ResponseEnd(
            message=response.message, usage=response.usage, finish_reason=response.finish_reason
        )
