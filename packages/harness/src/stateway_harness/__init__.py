"""A governed agent loop: provider protocol, progressive skills and guard hooks."""

from .agent import Agent, AgentConfig, CompositeToolSource, RunResult, Session, ToolCallRecord
from .guard import Guard, GuardVerdict, PolicyGuard, ToolCallContext, ToolResult, VisibilityCheck
from .messages import (
    AssistantMessage,
    ChatRequest,
    Message,
    ModelEvent,
    ResponseEnd,
    SystemMessage,
    TextDelta,
    ToolCall,
    ToolDefinition,
    ToolMessage,
    Usage,
    UserMessage,
)
from .openai_compatible import OpenAICompatibleConfig, OpenAICompatibleProvider
from .prompting import render, system_prompt
from .providers import (
    ModelProvider,
    ProviderError,
    RecordedProvider,
    RecordedResponse,
    Recording,
    RecordingMismatch,
    complete,
)
from .sessions import SessionOpening, open_session
from .tools import SKILL_TOOL_NAME, GatewayToolSource, SkillToolSource, ToolSource

__all__ = [
    "SKILL_TOOL_NAME",
    "Agent",
    "AgentConfig",
    "AssistantMessage",
    "ChatRequest",
    "CompositeToolSource",
    "GatewayToolSource",
    "Guard",
    "GuardVerdict",
    "Message",
    "ModelEvent",
    "ModelProvider",
    "OpenAICompatibleConfig",
    "OpenAICompatibleProvider",
    "PolicyGuard",
    "ProviderError",
    "RecordedProvider",
    "RecordedResponse",
    "Recording",
    "RecordingMismatch",
    "ResponseEnd",
    "RunResult",
    "Session",
    "SessionOpening",
    "SkillToolSource",
    "SystemMessage",
    "TextDelta",
    "ToolCall",
    "ToolCallContext",
    "ToolCallRecord",
    "ToolDefinition",
    "ToolMessage",
    "ToolResult",
    "ToolSource",
    "Usage",
    "UserMessage",
    "VisibilityCheck",
    "complete",
    "open_session",
    "render",
    "system_prompt",
]
