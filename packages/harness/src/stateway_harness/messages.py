"""Provider-neutral conversation and request types."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

__all__ = [
    "AssistantMessage",
    "ChatRequest",
    "Message",
    "ModelEvent",
    "ResponseEnd",
    "SystemMessage",
    "TextDelta",
    "ToolCall",
    "ToolDefinition",
    "ToolMessage",
    "Usage",
    "UserMessage",
]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ToolCall(_Model):
    id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)
    arguments: dict[str, JsonValue] = Field(default_factory=dict)


class SystemMessage(_Model):
    role: Literal["system"] = "system"
    content: str


class UserMessage(_Model):
    role: Literal["user"] = "user"
    content: str


class AssistantMessage(_Model):
    role: Literal["assistant"] = "assistant"
    content: str = ""
    tool_calls: tuple[ToolCall, ...] = ()


class ToolMessage(_Model):
    role: Literal["tool"] = "tool"
    tool_call_id: str
    content: str
    is_error: bool = False


type Message = Annotated[
    SystemMessage | UserMessage | AssistantMessage | ToolMessage, Field(discriminator="role")
]


def _object_schema() -> dict[str, JsonValue]:
    return {"type": "object"}


class ToolDefinition(_Model):
    name: str
    description: str = ""
    parameters: dict[str, JsonValue] = Field(default_factory=_object_schema)


class Usage(_Model):
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
        )


class ChatRequest(_Model):
    model: str
    messages: tuple[Message, ...]
    tools: tuple[ToolDefinition, ...] = ()


class TextDelta(_Model):
    type: Literal["text_delta"] = "text_delta"
    text: str


class ResponseEnd(_Model):
    type: Literal["response_end"] = "response_end"
    message: AssistantMessage
    usage: Usage = Usage()
    finish_reason: str = "stop"


type ModelEvent = Annotated[TextDelta | ResponseEnd, Field(discriminator="type")]
