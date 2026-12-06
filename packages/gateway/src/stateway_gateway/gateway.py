"""Per-agent tool visibility and governed calls to MCP servers."""

import asyncio
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import TracebackType
from typing import Literal, Protocol, Self

from mcp import Client
from mcp.server import Server
from mcp.server.mcpserver import MCPServer
from mcp.types import TextContent
from pydantic import JsonValue, ValidationError

from .catalog import CatalogEntry, ToolCatalog, ToolDescriptor

__all__ = [
    "DenialCode",
    "Gateway",
    "GatewayDenied",
    "McpClientConnection",
    "McpConnection",
    "ToolOutcome",
]

type DenialCode = Literal[
    "unknown_tool",
    "tool_disabled",
    "description_unapproved",
    "server_unverified",
    "not_allowlisted",
]

_MAX_TEXT = 64 * 1024

USER_META = "stateway/on-behalf-of"
"""The key in a call's MCP ``_meta`` under which the gateway names the verified user."""
_log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    text: str
    is_error: bool = False
    truncated: bool = False


class GatewayDenied(Exception):
    def __init__(self, code: DenialCode, message: str) -> None:
        super().__init__(message)
        self.code = code


class McpConnection(Protocol):
    async def list_tools(self) -> list[ToolDescriptor]: ...

    async def call_tool(
        self,
        name: str,
        arguments: Mapping[str, JsonValue],
        *,
        meta: Mapping[str, JsonValue] | None = None,
    ) -> ToolOutcome: ...


class McpClientConnection:
    """An MCP client session. ``target`` is a Streamable HTTP URL or an in-process server."""

    def __init__(self, target: str | Server[object] | MCPServer) -> None:
        self._client = Client(target)

    async def __aenter__(self) -> Self:
        await self._client.__aenter__()
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self._client.__aexit__(kind, error, traceback)

    async def list_tools(self) -> list[ToolDescriptor]:
        """The server's tools. A tool the catalog can't represent, such as one with an
        invalid name, is left out on its own, so it can't stop the others being checked."""
        result = await self._client.list_tools()
        tools: list[ToolDescriptor] = []
        for tool in result.tools:
            try:
                tools.append(
                    ToolDescriptor(
                        name=tool.name,
                        description=tool.description or "",
                        input_schema=dict(tool.input_schema),
                    )
                )
            except ValidationError:
                _log.warning("Ignoring an upstream tool with an invalid descriptor")
        return tools

    async def call_tool(
        self,
        name: str,
        arguments: Mapping[str, JsonValue],
        *,
        meta: Mapping[str, JsonValue] | None = None,
    ) -> ToolOutcome:
        result = await self._client.call_tool(
            name,
            dict(arguments),
            meta=dict(meta) if meta else None,  # type: ignore[arg-type]
        )
        text = "\n".join(item.text for item in result.content if isinstance(item, TextContent))
        return ToolOutcome(text=text, is_error=bool(result.is_error))


class Gateway:
    """Decides what each agent can see and forwards calls only for visible tools.

    Visibility requires all of: the tool is in the catalog, enabled, its current
    description is approved, its server's tools were last checked successfully, and it is
    on the agent's allowlist. Unknown agents see nothing.

    ``call_timeout_seconds`` bounds each upstream call; a call that runs longer becomes an
    error result.
    """

    def __init__(
        self,
        catalog: ToolCatalog,
        *,
        allowlists: Mapping[str, frozenset[str]],
        connections: Mapping[str, McpConnection],
        redact: Callable[[str], str] | None = None,
        call_timeout_seconds: float | None = None,
    ) -> None:
        self.catalog = catalog
        self.allowlists: Mapping[str, frozenset[str]] = dict(allowlists)
        """Replace to change which tools each agent may see; takes effect on the next call."""
        self._connections = dict(connections)
        self._redact = redact
        self._timeout = call_timeout_seconds
        self._unverified: set[str] = set()

    def mark_unverified(self, server: str) -> None:
        """Hide a server's tools: its current tools couldn't be checked against the catalog,
        so an unapproved change can't be ruled out."""
        self._unverified.add(server)

    def mark_verified(self, server: str) -> None:
        self._unverified.discard(server)

    def verified(self, server: str) -> bool:
        return server not in self._unverified

    def attach(self, server: str, connection: McpConnection) -> None:
        """Register an upstream connection opened after the gateway was created."""
        self._connections[server] = connection

    def connected(self, server: str) -> bool:
        return server in self._connections

    def denial(self, agent_id: str, tool: str) -> tuple[DenialCode, str] | None:
        entry = self.catalog.get(tool)
        if entry is None:
            return "unknown_tool", f"Tool {tool!r} is not in the catalog"
        if not entry.enabled:
            return "tool_disabled", f"Tool {tool!r} is disabled"
        if entry.approved_digest != entry.digest:
            return "description_unapproved", f"Tool {tool!r} changed and awaits owner approval"
        if entry.server in self._unverified:
            return "server_unverified", f"Tool {tool!r} is hidden until its server is re-checked"
        if tool not in self.allowlists.get(agent_id, frozenset()):
            return "not_allowlisted", f"Tool {tool!r} is not on agent {agent_id!r}'s allowlist"
        return None

    def visible_tools(self, agent_id: str) -> list[CatalogEntry]:
        return [
            entry for entry in self.catalog.entries() if self.denial(agent_id, entry.name) is None
        ]

    async def call(
        self,
        agent_id: str,
        tool: str,
        arguments: Mapping[str, JsonValue],
        *,
        user: str | None = None,
    ) -> ToolOutcome:
        """Forward a call the agent may make. ``user`` is the verified person the call is
        for; it reaches the server only when the tool's catalog entry says to pass it, and
        then in the call's ``_meta``, which no model writes."""
        if (denied := self.denial(agent_id, tool)) is not None:
            raise GatewayDenied(*denied)
        entry = self.catalog.get(tool)
        if entry is None:
            raise GatewayDenied("unknown_tool", f"Tool {tool!r} is not in the catalog")
        connection = self._connections.get(entry.server)
        if connection is None:
            return ToolOutcome(text=f"Server {entry.server!r} is not connected", is_error=True)
        try:
            async with asyncio.timeout(self._timeout):
                meta = {USER_META: user} if entry.passes_user and user else None
                outcome = await connection.call_tool(tool, arguments, meta=meta)
        except TimeoutError:
            return ToolOutcome(text="Tool call timed out", is_error=True)
        except Exception as error:
            return ToolOutcome(text=f"Tool call failed ({type(error).__name__})", is_error=True)
        text = self._redact(outcome.text) if self._redact is not None else outcome.text
        if len(text) > _MAX_TEXT:
            return ToolOutcome(text=text[:_MAX_TEXT], is_error=outcome.is_error, truncated=True)
        return ToolOutcome(text=text, is_error=outcome.is_error, truncated=outcome.truncated)
