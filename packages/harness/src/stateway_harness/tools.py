"""Tool sources the agent can call. Every call still passes the guard first."""

import logging
from collections.abc import Mapping
from typing import Literal, Protocol

from pydantic import JsonValue, TypeAdapter
from stateway_gateway import Gateway, GatewayDenied
from stateway_skills import SkillBundle, SkillError

from .guard import ToolResult
from .messages import ToolDefinition

__all__ = ["SKILL_TOOL_NAME", "GatewayToolSource", "SkillToolSource", "ToolSource"]

SKILL_TOOL_NAME = "load_skill"

type PolicyInputType = Literal["string", "path", "long"]

_log = logging.getLogger(__name__)

_JSON_OBJECT: TypeAdapter[dict[str, JsonValue]] = TypeAdapter(dict[str, JsonValue])


class ToolSource(Protocol):
    def definitions(self, agent_id: str) -> list[ToolDefinition]: ...

    def policy_inputs(self, tool: str) -> Mapping[str, PolicyInputType]: ...

    def denial(self, agent_id: str, tool: str) -> tuple[str, str] | None: ...

    async def call(
        self, agent_id: str, tool: str, arguments: Mapping[str, JsonValue]
    ) -> ToolResult: ...


class GatewayToolSource:
    """MCP tools through the gateway: the agent sees only its visible tools."""

    def __init__(self, gateway: Gateway) -> None:
        self._gateway = gateway

    def definitions(self, agent_id: str) -> list[ToolDefinition]:
        return [
            ToolDefinition(
                name=entry.name,
                description=entry.descriptor.description,
                parameters=_JSON_OBJECT.validate_python(entry.descriptor.input_schema),
            )
            for entry in self._gateway.visible_tools(agent_id)
        ]

    def policy_inputs(self, tool: str) -> Mapping[str, PolicyInputType]:
        entry = self._gateway.catalog.get(tool)
        return entry.policy_inputs if entry is not None else {}

    def denial(self, agent_id: str, tool: str) -> tuple[str, str] | None:
        return self._gateway.denial(agent_id, tool)

    async def call(
        self, agent_id: str, tool: str, arguments: Mapping[str, JsonValue]
    ) -> ToolResult:
        try:
            outcome = await self._gateway.call(agent_id, tool, arguments)
        except GatewayDenied as denied:
            return ToolResult(content=f"Denied by gateway ({denied.code}): {denied}", is_error=True)
        return ToolResult(content=outcome.text, is_error=outcome.is_error)


class SkillToolSource:
    """The built-in ``load_skill`` tool: progressive disclosure of skill bodies."""

    def __init__(self, bundle: SkillBundle) -> None:
        self.bundle = bundle

    def definitions(self, agent_id: str) -> list[ToolDefinition]:
        return [
            ToolDefinition(
                name=SKILL_TOOL_NAME,
                description="Load the full instructions for one of the listed skills.",
                parameters={
                    "type": "object",
                    "properties": {"skill": {"type": "string"}},
                    "required": ["skill"],
                    "additionalProperties": False,
                },
            )
        ]

    def policy_inputs(self, tool: str) -> Mapping[str, PolicyInputType]:
        return {"skill": "string"} if tool == SKILL_TOOL_NAME else {}

    def denial(self, agent_id: str, tool: str) -> tuple[str, str] | None:
        return None if tool == SKILL_TOOL_NAME else ("unknown_tool", f"Unknown tool {tool!r}")

    async def call(
        self, agent_id: str, tool: str, arguments: Mapping[str, JsonValue]
    ) -> ToolResult:
        name = arguments.get("skill")
        if not isinstance(name, str):
            return ToolResult(content="load_skill needs a skill name", is_error=True)
        try:
            return ToolResult(content=self.bundle.body(name))
        except SkillError as error:
            return ToolResult(content=f"Skill unavailable: {error}", is_error=True)
        except OSError as error:
            # The error names a file on this host; the operator needs it, the model does not.
            _log.warning("A skill body could not be read: %s", error)
            return ToolResult(content="Skill unavailable: it could not be read", is_error=True)
