"""Central mode: run the agent loop against a stateway service.

The service is the policy enforcement point. It decides every tool call, records the decision,
asks for approval when needed and forwards allowed calls to the upstream MCP server. The
harness therefore doesn't decide again: ``CentralService.guard`` passes calls through, and
``CentralService.tools`` reports the service's decision with each result, so traces and the
run result show what the service decided.

The caller's identity comes from its token, and the service takes any delegated user from it
too, so ``Session.on_behalf_of`` isn't sent. Only tools the service offers can be called.
Skills come from the service too: it offers ``load_skill`` for the agent's assigned skills.
"""

from collections.abc import Mapping
from contextlib import AsyncExitStack
from types import TracebackType
from typing import Self

import httpx2
from mcp import types
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import JsonValue

from .agent import Session
from .guard import GuardVerdict, ToolCallContext, ToolResult
from .messages import ToolDefinition
from .tools import PolicyInputType

__all__ = ["DECISION_META", "CentralService"]

DECISION_META = "stateway_decision"
"""The ``_meta`` key under which the service returns the decision that governed a call."""


class CentralService:
    """An MCP session with a stateway service, scoped to one agent run.

    The token authenticates the agent: a static token, or a JWT that may carry a delegated user
    and the session intent. The session's intent and run ID go to the service as headers, and
    the turn is updated before each call. The read timeout must outlast the service's approval
    timeout, because a call that needs approval waits for it.
    """

    def __init__(
        self,
        url: str,
        *,
        token: str,
        session: Session,
        timeout_seconds: float = 330,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = url.rstrip("/") + "/mcp"
        self._headers = {
            "authorization": f"Bearer {token}",
            "stateway-intent": session.intent,
            "stateway-run-id": session.run_id,
        }
        self._timeout = timeout_seconds
        self._transport = transport
        self._stack = AsyncExitStack()
        self._http: httpx2.AsyncClient | None = None
        self._session: ClientSession | None = None
        self._tools: dict[str, types.Tool] = {}

    async def __aenter__(self) -> Self:
        try:
            self._http = await self._stack.enter_async_context(
                httpx2.AsyncClient(
                    headers=self._headers,
                    timeout=httpx2.Timeout(self._timeout, connect=10),
                    transport=self._transport,
                )
            )
            streams = await self._stack.enter_async_context(
                streamable_http_client(self._url, http_client=self._http)
            )
            read, write = streams[0], streams[1]
            self._session = await self._stack.enter_async_context(ClientSession(read, write))
            await self._session.initialize()
            listed = await self._session.list_tools()
            self._tools = {tool.name: tool for tool in listed.tools}
        except BaseException:
            await self._stack.aclose()
            raise
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self._stack.aclose()

    @property
    def tools(self) -> _CentralTools:
        return _CentralTools(self)

    @property
    def guard(self) -> _CentralGuard:
        return _CentralGuard(self)

    def offers(self, tool: str) -> bool:
        return tool in self._tools

    def set_turn(self, turn: int) -> None:
        if self._http is not None:
            self._http.headers["stateway-turn"] = str(turn)

    async def call(self, tool: str, arguments: Mapping[str, JsonValue]) -> ToolResult:
        if self._session is None:
            raise RuntimeError("CentralService is not open; use it as an async context manager")
        try:
            result = await self._session.call_tool(tool, dict(arguments))
        except Exception as error:
            # The service may or may not have recorded a decision; the call is treated as
            # denied either way.
            message = f"the central service failed ({type(error).__name__})"
            return ToolResult(
                content=f"Denied: {message}",
                is_error=True,
                verdict=_unrecorded("service_unavailable", message),
            )
        text = "\n".join(c.text for c in result.content if isinstance(c, types.TextContent))
        return ToolResult(content=text, is_error=result.is_error, verdict=_verdict(result))


class _CentralTools:
    def __init__(self, service: CentralService) -> None:
        self._service = service

    def definitions(self, agent_id: str) -> list[ToolDefinition]:
        return [
            ToolDefinition(
                name=tool.name,
                description=tool.description or "",
                parameters=dict(tool.input_schema),
            )
            for tool in self._service._tools.values()
        ]

    def policy_inputs(self, tool: str) -> Mapping[str, PolicyInputType]:
        # The service extracts the declared policy inputs from the arguments itself.
        return {}

    def denial(self, agent_id: str, tool: str) -> tuple[str, str] | None:
        if self._service.offers(tool):
            return None
        return "unknown_tool", f"The central service offers no tool {tool!r}"

    async def call(
        self, agent_id: str, tool: str, arguments: Mapping[str, JsonValue]
    ) -> ToolResult:
        return await self._service.call(tool, arguments)


class _CentralGuard:
    """Hands each call to the service, which decides and records it. A tool the service
    doesn't offer is refused here, so nothing reaches a local tool source unchecked."""

    def __init__(self, service: CentralService) -> None:
        self._service = service

    async def before_tool_call(self, context: ToolCallContext) -> GuardVerdict:
        name = context.call.name
        if not self._service.offers(name):
            return _unrecorded("unknown_tool", f"the central service offers no tool {name!r}")
        self._service.set_turn(context.turn)
        return GuardVerdict(
            allowed=True,
            decision_id="pending",
            outcome="allow",
            reason_code="decided_by_service",
            message="Decided by the central service",
        )

    async def after_tool_call(
        self, context: ToolCallContext, verdict: GuardVerdict, result: ToolResult
    ) -> ToolResult:
        return result


def _verdict(result: types.CallToolResult) -> GuardVerdict:
    """The service's decision from ``_meta``. A result without one is treated as a denial."""
    decision = (result.meta or {}).get(DECISION_META)
    if not isinstance(decision, dict):
        return _unrecorded("no_decision", "the central service returned no decision")
    outcome = decision.get("outcome")
    policy_ids = decision.get("policy_ids")
    return GuardVerdict(
        allowed=decision.get("final_outcome") == "allow",
        decision_id=str(decision.get("decision_id", "unknown")),
        outcome=outcome if outcome in ("allow", "deny", "escalate") else "deny",
        reason_code=str(decision.get("reason_code", "unknown")),
        message=str(decision.get("message", "")),
        policy_ids=tuple(str(p) for p in policy_ids) if isinstance(policy_ids, list) else (),
    )


def _unrecorded(code: str, reason: str) -> GuardVerdict:
    return GuardVerdict(
        allowed=False,
        decision_id="unrecorded",
        outcome="deny",
        reason_code=code,
        message=f"Denied: {reason}",
    )
