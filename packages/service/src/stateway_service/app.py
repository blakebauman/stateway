"""The central service: an MCP gateway proxy and a decision API behind verified identity.

Routes:
- ``GET /health``: liveness. Unauthenticated.
- ``GET /ready``: readiness (policy loaded, audit log writable, upstreams connected).
  Unauthenticated; reports check names only.
- ``POST /v1/decisions``: decide and record for enforcement points that run their own tools.
- ``/mcp``: stateless MCP over Streamable HTTP. Each agent sees only its visible tools, and
  every call is decided and recorded before it is forwarded.
- ``POST /v1/runs``, ``GET /v1/runs/{run_id}``, ``GET /v1/runs/{run_id}/events`` and
  ``POST /v1/runs/{run_id}/cancel``: hosted runs for verified callers (ADR-0009). They answer
  404 unless hosted runs are configured.

The agent is always the verified caller. With ``[auth] intent_claim``, the session intent
comes from the verified token, and a request naming another intent is denied as
``intent_mismatch``. Otherwise it comes from the ``stateway-intent`` header (or the
``intent`` field of ``/v1/decisions``), which the calling harness sets from its bound
session. Either way it is checked against the agent's declared intents.
"""

import asyncio
import json
import logging
import os
import re
import signal
import tempfile
import uuid
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import Any

from mcp import types
from mcp.server.lowlevel.server import Server
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from stateway_evals import AblationReport, EvalCase
from stateway_gateway import Gateway, McpClientConnection, ToolCatalog
from stateway_harness import RunResult, Session, Usage
from stateway_policy import (
    ApprovalConflict,
    ApprovalQueue,
    DecisionLog,
    DecisionLogError,
    DecisionRequest,
    DenyAllApprover,
    Enforcer,
    IntentBands,
    IntentRule,
    PolicyDecisionPoint,
    Revocations,
    RuleDecider,
    SegmentShipper,
    recent_decisions,
    select_intent,
)
from stateway_runtime import RunLimitExceeded, RunNotFound
from stateway_skills import EvalEvidence, SkillBundle, evidence_shortfalls
from stateway_telemetry import (
    IntentSelected,
    TraceRecorder,
    encode,
    recent_events,
    summarize_runs,
)

from .authoring import Authoring, AuthoringError
from .calls import CallContext, ToolCalls
from .evaluation import Evaluations, SkillMeasure
from .identity import IdentityMap, IdentityVerifier
from .release import BuildError
from .runs import CallerGrant, HostedRuns, RunRequest, build_agent, sse, status_body
from .workbench import WORKBENCH_PATH, Workbench

__all__ = [
    "DECISION_META",
    "DecisionApiRequest",
    "PolicyState",
    "ServiceDependencies",
    "build_app",
]

_log = logging.getLogger(__name__)
_PUBLIC = frozenset({"/health", "/ready"})
_AGENT_KEY = "stateway_agent"
_APPROVER_KEY = "stateway_approver"
_APPROVER_SUBJECT_KEY = "stateway_approver_subject"
_USER_KEY = "stateway_on_behalf_of"
_RELAY_HEADER = "stateway-on-behalf-of"
_RELAYED_USER = re.compile(r"[\x21-\x7e]{1,256}")
"""A stated user: printable ASCII without spaces, like an email address or a subject."""
_INTENT_KEY = "stateway_intent"
_CALLER_KEY = "stateway_caller"
_APPROVER_PATHS = ("/v1/approvals",)
_RUN_PATH = "/v1/runs"
_AUDIT_PATH = "/v1/audit"
_DEV_PATH = "/v1/dev"
_AUTHOR_KEY = "stateway_author"
_LOOPBACK = frozenset({"127.0.0.1", "::1"})
_VIEWER_KEY = "stateway_viewer"
_MAX_DECISIONS = 200
_MAX_RUNS = 200
_REPLAY_RECORDS = 5000
_EVAL_RUN_SECONDS = 300
"""Longest one eval run may take before its case fails."""
"""How many of the newest local decision records a replay under ``stateway dev`` re-decides."""
_TRACE_WINDOW_BYTES = 4 * 1024 * 1024
"""How much of the end of the trace log the audit routes read for one request."""
DECISION_META = "stateway_decision"
"""The ``_meta`` key under which ``/mcp`` results carry the decision that governed the call."""


class DecisionApiRequest(BaseModel):
    """Body of ``POST /v1/decisions``. There is no agent field: the agent is the caller."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tool: str = Field(min_length=1, max_length=128)
    intent: str | None = Field(default=None, min_length=1, max_length=128)
    """Required unless the caller's token binds the intent; then it may only repeat it."""
    inputs: dict[str, str | int] = Field(default_factory=dict)
    run_id: str = Field(default="unknown", max_length=128)
    call_id: str = Field(default="unknown", max_length=128)


@dataclass(frozen=True, slots=True)
class PolicyState:
    """What a reload replaces: the decision point, the tool catalog, the revocations and the
    served skill bundle, and, when set, the allowlists, agent identities and approvers."""

    pdp: PolicyDecisionPoint
    catalog: ToolCatalog
    revocations: Revocations
    skills: SkillBundle | None = None
    allowlists: Mapping[str, frozenset[str]] | None = None
    identities: IdentityMap | None = None
    approvers: Mapping[str, str] | None = None
    callers: Mapping[str, CallerGrant] | None = None
    intent_rules: Mapping[str, Sequence[IntentRule]] | None = None
    viewers: frozenset[str] | None = None


@dataclass(slots=True)
class _Principals:
    """Who may call: agent identities, approvers, run callers and viewers. The middleware
    reads it per request, so a reload that swaps it applies to the next request."""

    identities: IdentityMap
    approvers: Mapping[str, str]
    callers: Mapping[str, CallerGrant]
    viewers: frozenset[str]


@dataclass(frozen=True, slots=True)
class _RunCaller:
    subject: str
    user: str
    """The verified user the run acts for: the caller itself, or the user its token names."""
    grant: CallerGrant

    @property
    def owner(self) -> str:
        # One service caller acts for many users; each sees only the runs started for them.
        return f"{self.subject}\x00{self.user}"


@dataclass(frozen=True, slots=True)
class ServiceDependencies:
    enforcer: Enforcer
    catalog: ToolCatalog
    allowlists: Mapping[str, frozenset[str]]
    upstreams: Mapping[str, str | MCPServer]
    verifier: IdentityVerifier
    identities: IdentityMap
    telemetry: TraceRecorder
    decision_log_dir: str
    allowed_hosts: tuple[str, ...] = ("127.0.0.1:*", "localhost:*")
    allowed_origins: tuple[str, ...] = ()
    approvals: ApprovalQueue | None = None
    approvers: Mapping[str, str] | None = None
    """Verified subjects allowed to decide escalations, mapped to approver names."""
    tenant_id: str = "default"
    """The one tenant this deployment serves. Requests cannot choose another."""
    shippers: tuple[SegmentShipper, ...] = ()
    ship_interval_seconds: float = 30
    retain_local_records: int | None = None
    """Compact the local log down to this many shipped records. Needs shippers."""
    max_request_bytes: int = 64 * 1024
    """Largest request body accepted on any route, including ``/mcp``."""
    discovery_interval_seconds: float | None = 300
    """Re-check upstream tools against the approved catalog this often. None disables."""
    skills: SkillBundle | None = None
    """A verified skill bundle. Agents with assigned skills then see ``load_skill``."""
    require_bound_intent: bool = False
    """Reject agent tokens that don't carry the session intent (``auth.intent_claim``)."""
    reload: Callable[[], PolicyState] | None = None
    """Called on ``SIGHUP`` to load a new policy state. None disables reloading."""
    max_calls_per_agent: int | None = None
    """Tool calls and decisions one agent may have in flight. More are denied and recorded
    as ``too_many_calls``, so one agent can't take every connection. None disables."""
    tool_timeout_seconds: float | None = None
    """Longest an upstream tool call may run before it becomes an error result."""
    approval_retention: timedelta | None = None
    """Delete decided approval rows older than this, hourly. None keeps them."""
    runs: HostedRuns | None = None
    """Hosted runs. None leaves the run routes answering 404."""
    callers: Mapping[str, CallerGrant] | None = None
    """Verified subjects allowed to start hosted runs, and the agents each may run."""
    intent_rules: Mapping[str, Sequence[IntentRule]] | None = None
    """Per agent, the rules that choose a hosted run's intent when the caller names none."""
    intent_bands: IntentBands | None = None
    """Confidence needed to bind or refuse an intent. None uses the defaults."""
    workbench: Workbench | None = None
    """The workbench's static files. None leaves ``/workbench`` answering 404."""
    viewers: frozenset[str] = frozenset()
    """Verified subjects allowed to read the audit routes: decisions and what is loaded."""
    trace_log: Path | None = None
    """The JSONL trace file, for the audit routes that summarize runs. None answers 404."""
    authoring: Authoring | None = None
    """Set only by ``stateway dev``: routes that edit the app's files and rebuild it."""


class FileBody(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str


class BuildBody(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    update_lock: bool = False
    """Rewrite the tool lock from what the servers offer now, approving those descriptions."""


class EvalBody(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    repeat: int = Field(default=1, ge=1, le=10)
    """Run every case this many times."""
    agent: str | None = Field(default=None, min_length=1, max_length=128)
    """Run only this agent's cases."""
    skill: str | None = Field(default=None, pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=64)
    """Measure this skill: run the cases that name it with the skill and without it."""


class EvidenceBody(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    skill: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=64)


class ApprovalDecisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    approved: bool
    reason: str = Field(min_length=1, max_length=500)


class _Identity:
    """Pure ASGI middleware: verify every non-public HTTP request and attach the principal.

    A verified subject is never both an agent and an approver, or both an agent and a run
    caller (configuration enforces this). Approvers may only use the approval routes, run
    callers only the run routes, viewers only the audit routes, and agents none of them.
    """

    def __init__(
        self,
        app: ASGIApp,
        verifier: IdentityVerifier,
        principals: _Principals,
        tenant_id: str,
        require_bound_intent: bool,
        public_prefix: str | None = None,
        author: str | None = None,
    ) -> None:
        self._app = app
        self._author = author
        self._public_prefix = public_prefix
        self._tenant = tenant_id
        self._require_bound_intent = require_bound_intent
        self._verifier = verifier
        self._principals = principals

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in _PUBLIC:
            await self._app(scope, receive, send)
            return
        prefix = self._public_prefix
        if prefix is not None and scope["method"] in {"GET", "HEAD"}:
            # Static files only: they hold nothing about the deployment.
            if scope["path"] == prefix or scope["path"].startswith(prefix + "/"):
                await self._app(scope, receive, send)
                return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope["headers"]}
        caller = await self._verifier.verify(headers)
        principals = self._principals
        agent = principals.identities.agent_for(caller)
        approver = (
            principals.approvers.get(caller.subject)
            if caller is not None and caller.on_behalf_of is None
            else None
        )
        grant = principals.callers.get(caller.subject) if caller is not None else None
        # A channel states the person each request is for. Only a caller configured to relay
        # may, and never on top of a token that already names a user.
        stated = headers.get(_RELAY_HEADER)
        relays = grant is not None and grant.relays_users
        if caller is not None and (stated is not None or relays):
            if not relays or caller.on_behalf_of is not None:
                await JSONResponse({"error": "relay_not_allowed"}, status_code=403)(
                    scope, receive, send
                )
                return
            if stated is None or not _RELAYED_USER.fullmatch(stated):
                # A channel never acts as itself: every request names its person.
                await JSONResponse({"error": "relayed_user_required"}, status_code=400)(
                    scope, receive, send
                )
                return
            # The stated person, not the channel, is the approver or the run's user.
            approver = principals.approvers.get(stated)
        # Like an approver, a viewer is the person themselves, never a token acting for them.
        viewer = (
            caller is not None
            and caller.on_behalf_of is None
            and caller.subject in principals.viewers
        )
        client = scope.get("client")
        # Authoring edits files on this machine, so it is one local subject over loopback.
        author = (
            self._author is not None
            and caller is not None
            and caller.on_behalf_of is None
            and caller.subject == self._author
            and client is not None
            and client[0] in _LOOPBACK
        )
        if agent is None and approver is None and grant is None and not viewer and not author:
            await JSONResponse({"error": "unauthenticated"}, status_code=401)(scope, receive, send)
            return
        path: str = scope["path"]
        wants_approvals = path.startswith(_APPROVER_PATHS)
        wants_runs = path == _RUN_PATH or path.startswith(_RUN_PATH + "/")
        wants_audit = path == _AUDIT_PATH or path.startswith(_AUDIT_PATH + "/")
        wants_dev = path == _DEV_PATH or path.startswith(_DEV_PATH + "/")
        needed: object = (
            approver
            if wants_approvals
            else grant
            if wants_runs
            else (viewer or None)
            if wants_audit
            else (author or None)
            if wants_dev
            else agent
        )
        if needed is None:
            await JSONResponse({"error": "forbidden"}, status_code=403)(scope, receive, send)
            return
        on_agent_route = not (wants_approvals or wants_runs or wants_audit or wants_dev)
        if on_agent_route and self._require_bound_intent and caller and not caller.intent:
            # An agent token must bind the intent; otherwise it could choose one per call.
            await JSONResponse({"error": "unauthenticated"}, status_code=401)(scope, receive, send)
            return
        claimed = headers.get("stateway-tenant")
        if claimed is not None and claimed != self._tenant:
            await JSONResponse({"error": "wrong_tenant"}, status_code=403)(scope, receive, send)
            return
        state = scope.setdefault("state", {})
        state[_AGENT_KEY] = agent
        state[_APPROVER_KEY] = approver
        person = stated if relays else None
        state[_APPROVER_SUBJECT_KEY] = (
            (person or caller.subject) if approver is not None and caller else None
        )
        state[_USER_KEY] = caller.on_behalf_of if caller is not None else None
        state[_CALLER_KEY] = (
            _RunCaller(caller.subject, person or caller.on_behalf_of or caller.subject, grant)
            if caller is not None and grant is not None
            else None
        )
        state[_INTENT_KEY] = caller.intent if caller is not None else None
        state[_VIEWER_KEY] = viewer
        state[_AUTHOR_KEY] = author
        await self._app(scope, receive, send)


def _agent(request: Any) -> str | None:
    if request is None:
        return None
    state = getattr(request, "state", None)
    agent = getattr(state, _AGENT_KEY, None)
    return agent if isinstance(agent, str) else None


def _intent(request: Any, asked: str | None) -> tuple[str | None, tuple[str, str] | None]:
    """The intent to decide under, and a denial if the request contradicts its token.

    When the caller's token binds an intent, that intent is used and the request may only
    repeat it. Otherwise the request's own intent is used.
    """
    bound = getattr(getattr(request, "state", None), _INTENT_KEY, None)
    if not isinstance(bound, str):
        return asked, None
    if asked is not None and asked != bound:
        return bound, (
            "intent_mismatch",
            "The request names a different intent from the one its token binds",
        )
    return bound, None


def _user(request: Any) -> str | None:
    user = getattr(getattr(request, "state", None), _USER_KEY, None)
    return user if isinstance(user, str) else None


def _header(request: Any, name: str, default: str) -> str:
    headers = getattr(request, "headers", None)
    value = headers.get(name) if headers is not None else None
    return value if isinstance(value, str) and value else default


class _BodyTooLarge(BaseException):
    """Raised from ``receive`` when a body passes the limit. A ``BaseException``, so route
    handlers that catch ``Exception`` (the MCP transport does) cannot turn it into a 500."""


class _BodyLimit:
    """Pure ASGI middleware: reject request bodies over ``max_bytes`` on every route.

    A declared ``Content-Length`` over the limit is refused before anything is read. A body
    without one (chunked) is counted as it arrives and refused once it passes the limit.
    """

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self._app = app
        self._max = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        declared = dict(scope["headers"]).get(b"content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > self._max):
            await _too_large(scope, receive, send)
            return
        received = 0
        started = False

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self._max:
                    raise _BodyTooLarge
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self._app(scope, limited_receive, tracking_send)
        except* _BodyTooLarge:
            if not started:
                await _too_large(scope, receive, send)


async def _too_large(scope: Scope, receive: Receive, send: Send) -> None:
    await JSONResponse({"error": "body_too_large"}, status_code=413)(scope, receive, send)


def _error(text: str) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=True)


def _on_hangup(loop: asyncio.AbstractEventLoop, callback: Callable[[], None]) -> bool:
    try:
        loop.add_signal_handler(signal.SIGHUP, callback)
    except (NotImplementedError, RuntimeError, ValueError) as error:
        _log.warning("SIGHUP reload is unavailable (%s); restart to apply policy", error)
        return False
    return True


def build_app(deps: ServiceDependencies) -> Starlette:
    gateway = Gateway(
        deps.catalog,
        allowlists=deps.allowlists,
        connections={},
        call_timeout_seconds=deps.tool_timeout_seconds,
    )
    principals = _Principals(
        deps.identities, dict(deps.approvers or {}), dict(deps.callers or {}), deps.viewers
    )
    calls = ToolCalls(
        gateway,
        deps.enforcer,
        deps.telemetry,
        tenant_id=deps.tenant_id,
        skills=deps.skills,
        max_calls_per_agent=deps.max_calls_per_agent,
    )
    intent_rules: dict[str, Sequence[IntentRule]] = dict(deps.intent_rules or {})
    connections: dict[str, McpClientConnection] = {}
    reload_lock = asyncio.Lock()
    last_reload: dict[str, bool | None] = {"ok": None}

    async def list_tools(
        ctx: Any, params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        agent = _agent(ctx.request)
        return types.ListToolsResult(tools=calls.tools(agent) if agent is not None else [])

    async def call_tool(ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        agent = _agent(ctx.request)
        if agent is None:
            return _error("Unauthenticated")
        headers = getattr(ctx.request, "headers", None)
        asked = headers.get("stateway-intent") if headers is not None else None
        intent, mismatch = _intent(ctx.request, asked or None)
        try:
            turn = int(_header(ctx.request, "stateway-turn", "1"))
        except ValueError:
            turn = 1
        outcome = await calls.call(
            CallContext(
                agent=agent,
                intent=intent,
                on_behalf_of=_user(ctx.request),
                run_id=_header(ctx.request, "stateway-run-id", "unknown"),
                call_id=str(ctx.request_id or "unknown"),
                turn=turn,
                rejection=mismatch,
            ),
            params.name,
            params.arguments or {},
        )
        result = types.CallToolResult(
            content=[types.TextContent(type="text", text=outcome.text)], is_error=outcome.is_error
        )
        if outcome.decision is not None:
            result.meta = {DECISION_META: dict(outcome.decision)}
        return result

    mcp_server: Server[Any] = Server("stateway", on_list_tools=list_tools, on_call_tool=call_tool)
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=list(deps.allowed_hosts),
        allowed_origins=list(deps.allowed_origins),
    )
    mcp_app = mcp_server.streamable_http_app(
        streamable_http_path="/mcp", stateless_http=True, transport_security=security
    )

    async def health(request: Request) -> Response:
        return JSONResponse({"status": "ok"})

    async def ready(request: Request) -> Response:
        checks = {
            "policy_bundle": bool(deps.enforcer.pdp.bundle.digest),
            "decision_log_writable": os.access(deps.decision_log_dir, os.W_OK)
            and deps.enforcer.log.healthy,
            "upstreams_connected": all(gateway.connected(name) for name in deps.upstreams),
        }
        ok = all(checks.values())
        # Shipping is asynchronous and fail-open (ADR-0007): it is reported, not gated on.
        # The endpoint is unauthenticated, so it reports health booleans only.
        shipping = {
            shipper.status.destination: shipper.status.last_error is None
            for shipper in deps.shippers
        }
        # Reported, not gated on: a failed reload keeps the last good policy in force.
        # Reported, not gated on: a server whose tools couldn't be checked has them hidden,
        # and every other server keeps working.
        discovery = {name: gateway.verified(name) for name in deps.upstreams}
        return JSONResponse(
            {
                "status": "ready" if ok else "not_ready",
                "checks": checks,
                "shipping": shipping,
                "discovery": discovery,
                "policy_reload": last_reload["ok"],
            },
            status_code=200 if ok else 503,
        )

    async def decisions(request: Request) -> Response:
        agent = _agent(request)
        if agent is None:
            return JSONResponse({"error": "unauthenticated"}, status_code=401)
        try:
            body = DecisionApiRequest.model_validate_json(await request.body())
        except ValidationError as error:
            return JSONResponse(
                {"error": "invalid_request", "fields": [list(e["loc"]) for e in error.errors()]},
                status_code=422,
            )
        intent, mismatch = _intent(request, body.intent)
        if intent is None:
            return JSONResponse(
                {"error": "invalid_request", "fields": [["intent"]]}, status_code=422
            )
        decision_request = DecisionRequest(
            agent_id=agent,
            on_behalf_of=_user(request),
            tenant_id=deps.tenant_id,
            intent=intent,
            **body.model_dump(exclude={"intent"}),
        )
        try:
            with calls.slot(agent) as busy:
                enforcement = await deps.enforcer.enforce(decision_request, hidden=busy or mismatch)
        except DecisionLogError:
            return JSONResponse({"error": "audit_unavailable"}, status_code=503)
        return JSONResponse(
            {
                "final_outcome": enforcement.final_outcome,
                "decision": enforcement.decision.model_dump(mode="json"),
                "approval": enforcement.approval.model_dump(mode="json")
                if enforcement.approval
                else None,
                "record": {
                    "sequence": enforcement.record.sequence,
                    "hash": enforcement.record.hash,
                },
            }
        )

    async def list_approvals(request: Request) -> Response:
        if deps.approvals is None:
            return JSONResponse({"error": "approvals_not_configured"}, status_code=404)
        pending = await deps.approvals.pending()
        return JSONResponse(
            {
                "pending": [
                    {
                        "created_at": item.created_at.isoformat(),
                        **item.request.model_dump(mode="json"),
                    }
                    for item in pending
                ]
            }
        )

    async def decide_approval(request: Request) -> Response:
        approver = getattr(request.state, _APPROVER_KEY, None)
        if deps.approvals is None or not isinstance(approver, str):
            return JSONResponse({"error": "approvals_not_configured"}, status_code=404)
        try:
            body = ApprovalDecisionBody.model_validate_json(await request.body())
        except ValidationError as error:
            return JSONResponse(
                {"error": "invalid_request", "fields": [list(e["loc"]) for e in error.errors()]},
                status_code=422,
            )
        decision_id = request.path_params["decision_id"]
        subject = getattr(request.state, _APPROVER_SUBJECT_KEY, None)
        try:
            pending = await deps.approvals.request(decision_id)
        except ApprovalConflict:
            return JSONResponse({"error": "not_pending"}, status_code=409)
        if pending.on_behalf_of is not None and pending.on_behalf_of in (subject, approver):
            # The person the agent acts for can't approve its request: that would remove the
            # second person the approval exists to add.
            return JSONResponse({"error": "self_approval"}, status_code=403)
        try:
            await deps.approvals.resolve(
                decision_id, approved=body.approved, approver=approver, reason=body.reason
            )
        except ApprovalConflict:
            return JSONResponse({"error": "not_pending"}, status_code=409)
        return JSONResponse(
            {"decision_id": decision_id, "status": "approved" if body.approved else "denied"}
        )

    async def audit_decisions(request: Request) -> Response:
        if getattr(request.state, _VIEWER_KEY, False) is not True:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        query = request.query_params
        try:
            limit = int(query.get("limit", "50"))
            before = int(query["before"]) if "before" in query else None
        except ValueError:
            return JSONResponse({"error": "invalid_request"}, status_code=422)
        if not 1 <= limit <= _MAX_DECISIONS or (before is not None and before < 0):
            return JSONResponse({"error": "invalid_request"}, status_code=422)
        try:
            records = await asyncio.to_thread(
                recent_decisions, deps.enforcer.log.path, limit=limit, before=before
            )
        except OSError, ValueError:
            return JSONResponse({"error": "audit_unavailable"}, status_code=503)
        oldest = records[-1].sequence if records else 0
        return JSONResponse(
            {
                "decisions": [record.model_dump(mode="json", by_alias=True) for record in records],
                # Where to continue for older records. None once the local log has no more;
                # shipped records that were compacted away are in the shipping destination.
                "before": oldest if len(records) == limit and oldest > 0 else None,
            }
        )

    async def audit_runs(request: Request) -> Response:
        if getattr(request.state, _VIEWER_KEY, False) is not True:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        if deps.trace_log is None:
            return JSONResponse({"error": "traces_not_configured"}, status_code=404)
        try:
            limit = int(request.query_params.get("limit", "50"))
        except ValueError:
            return JSONResponse({"error": "invalid_request"}, status_code=422)
        if not 1 <= limit <= _MAX_RUNS:
            return JSONResponse({"error": "invalid_request"}, status_code=422)
        try:
            events = await asyncio.to_thread(
                recent_events, deps.trace_log, max_bytes=_TRACE_WINDOW_BYTES
            )
        except OSError:
            return JSONResponse({"error": "traces_unavailable"}, status_code=503)
        runs = summarize_runs(events)[:limit]
        return JSONResponse({"runs": [run.model_dump(mode="json") for run in runs]})

    async def audit_run(request: Request) -> Response:
        if getattr(request.state, _VIEWER_KEY, False) is not True:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        if deps.trace_log is None:
            return JSONResponse({"error": "traces_not_configured"}, status_code=404)
        run_id = request.path_params["run_id"]
        try:
            events = await asyncio.to_thread(
                recent_events, deps.trace_log, max_bytes=_TRACE_WINDOW_BYTES
            )
        except OSError:
            return JSONResponse({"error": "traces_unavailable"}, status_code=503)
        found = [json.loads(encode(event)) for event in events if event.run_id == run_id]
        if not found:
            return JSONResponse({"error": "not_found"}, status_code=404)
        return JSONResponse({"run_id": run_id, "events": found})

    async def audit_release(request: Request) -> Response:
        if getattr(request.state, _VIEWER_KEY, False) is not True:
            return JSONResponse({"error": "forbidden"}, status_code=403)
        bundle = deps.enforcer.pdp.bundle
        revoked = deps.enforcer.revocations
        skills = calls.skills
        return JSONResponse(
            {
                "tenant_id": deps.tenant_id,
                "policy_bundle": {"version": bundle.version, "digest": bundle.digest},
                "skills": {"digest": skills.digest} if skills is not None else None,
                "agents": [
                    {
                        "agent_id": agent.agent_id,
                        "version": agent.version,
                        "owner": agent.owner,
                        "risk_tier": agent.risk_tier,
                        "model": agent.model,
                        "skills": list(agent.skills),
                        "intents": [
                            {
                                "name": intent.name,
                                "description": intent.description,
                                "actions": list(intent.actions),
                            }
                            for intent in agent.intents
                        ],
                        "revoked": agent.agent_id in revoked.agents,
                    }
                    for agent in bundle.registry.agents
                ],
                "tools": [
                    {
                        "name": entry.name,
                        "server": entry.server,
                        "usable": entry.usable,
                        "revoked": entry.name in revoked.tools,
                    }
                    for entry in gateway.catalog.entries()
                ],
                "knowledge": [
                    {
                        "source": entry.knowledge,
                        "tool": entry.name,
                        "server": entry.server,
                        "passes_user": entry.passes_user,
                        "usable": entry.usable and entry.name not in revoked.tools,
                    }
                    for entry in gateway.catalog.entries()
                    if entry.knowledge is not None
                ],
            }
        )

    def _authoring(request: Request) -> Authoring | None:
        allowed = getattr(request.state, _AUTHOR_KEY, False) is True
        return deps.authoring if allowed else None

    def _files(authoring: Authoring) -> list[dict[str, object]]:
        return [
            {"path": file.path, "kind": file.kind, "editable": file.editable}
            for file in authoring.files()
        ]

    async def dev_app(request: Request) -> Response:
        authoring = _authoring(request)
        if authoring is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        files, problems = await asyncio.to_thread(lambda: (_files(authoring), authoring.check()))
        return JSONResponse({"files": files, "problems": problems})

    async def dev_read_file(request: Request) -> Response:
        authoring = _authoring(request)
        if authoring is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        path = request.path_params["path"]
        try:
            text = await asyncio.to_thread(authoring.read, path)
        except AuthoringError, OSError, UnicodeDecodeError:
            return JSONResponse({"error": "not_found"}, status_code=404)
        return JSONResponse({"path": path, "text": text})

    async def dev_write_file(request: Request) -> Response:
        authoring = _authoring(request)
        if authoring is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        try:
            body = FileBody.model_validate_json(await request.body())
        except ValidationError:
            return JSONResponse({"error": "invalid_request"}, status_code=422)
        try:
            await asyncio.to_thread(authoring.write, request.path_params["path"], body.text)
        except AuthoringError as error:
            status = 404 if error.code == "not_found" else 403
            return JSONResponse({"error": error.code}, status_code=status)
        except OSError:
            return JSONResponse({"error": "write_failed"}, status_code=500)
        files, problems = await asyncio.to_thread(lambda: (_files(authoring), authoring.check()))
        return JSONResponse({"files": files, "problems": problems})

    async def dev_replay(request: Request) -> Response:
        authoring = _authoring(request)
        if authoring is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        try:
            report = await asyncio.to_thread(
                authoring.replay, deps.enforcer.log.path, limit=_REPLAY_RECORDS
            )
        except BuildError as error:
            return JSONResponse(
                {"error": "invalid_app", "problems": list(error.problems)}, status_code=422
            )
        except OSError, ValueError:
            return JSONResponse({"error": "audit_unavailable"}, status_code=503)
        return JSONResponse(
            {
                **report.model_dump(mode="json"),
                "newly_denied": report.newly_denied,
                "newly_allowed": report.newly_allowed,
                "running_digest": deps.enforcer.pdp.bundle.digest,
            }
        )

    evaluations = Evaluations()

    def _eval_cases(authoring: Authoring) -> tuple[list[EvalCase], list[str]]:
        """The app's cases, and why the policy in force can't run them. A case is checked
        against the running policy, not the saved files, because that is what runs it."""
        found = authoring.eval_cases()
        cases = list(found.cases) if found is not None else []
        registry = deps.enforcer.pdp.bundle.registry
        problems: list[str] = []
        for case in cases:
            record = registry.agent(case.agent)
            if record is None:
                problems.append(f"case {case.id!r}: agent {case.agent!r} isn't in the build")
            elif case.intent not in {intent.name for intent in record.intents}:
                problems.append(
                    f"case {case.id!r}: intent {case.intent!r} isn't in the build "
                    f"for agent {case.agent!r}"
                )
        return cases, problems

    async def dev_evals(request: Request) -> Response:
        authoring = _authoring(request)
        if authoring is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        try:
            cases, problems = await asyncio.to_thread(_eval_cases, authoring)
        except BuildError as error:
            cases, problems = [], list(error.problems)
        job = evaluations.job
        return JSONResponse(
            {
                "cases": [
                    {
                        "id": case.id,
                        "agent": case.agent,
                        "skill": case.skill,
                        "intent": case.intent,
                        "prompt": case.prompt,
                    }
                    for case in cases
                ],
                "problems": problems,
                "job": job.body() if job is not None else None,
                "file": await asyncio.to_thread(authoring.evals_file),
            }
        )

    async def dev_add_eval_case(request: Request) -> Response:
        authoring = _authoring(request)
        if authoring is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        try:
            case = EvalCase.model_validate_json(await request.body())
        except ValidationError as error:
            # Only where and why: the body holds a prompt.
            problems = [
                f"{'.'.join(str(part) for part in issue['loc']) or 'case'}: {issue['msg']}"
                for issue in error.errors(include_input=False, include_url=False)
            ]
            return JSONResponse({"error": "invalid_request", "problems": problems}, status_code=422)
        try:
            path = await asyncio.to_thread(authoring.add_eval_case, case)
        except AuthoringError as error:
            return JSONResponse({"error": error.code}, status_code=409)
        except BuildError as error:
            return JSONResponse(
                {"error": "invalid_app", "problems": list(error.problems)}, status_code=422
            )
        except OSError:
            return JSONResponse({"error": "write_failed"}, status_code=500)
        problems = await asyncio.to_thread(authoring.check)
        return JSONResponse({"path": path, "problems": problems})

    async def dev_start_evals(request: Request) -> Response:
        authoring = _authoring(request)
        if authoring is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        try:
            body = EvalBody.model_validate_json(await request.body() or b"{}")
        except ValidationError:
            return JSONResponse({"error": "invalid_request"}, status_code=422)
        try:
            cases, problems = await asyncio.to_thread(_eval_cases, authoring)
        except BuildError as error:
            cases, problems = [], list(error.problems)
        if body.agent is not None:
            cases = [case for case in cases if case.agent == body.agent]
        measured = None
        if body.skill is not None:
            cases = [case for case in cases if case.skill == body.skill]
            measured = calls.skills.entry(body.skill) if calls.skills is not None else None
            if measured is None and not problems:
                problems = [f"Skill {body.skill!r} isn't in the build"]
            elif not cases and not problems:
                problems = [f"No case names skill {body.skill!r}"]
        if problems or not cases:
            return JSONResponse(
                {"error": "invalid_app", "problems": problems or ["There are no cases to run"]},
                status_code=422,
            )
        runs = deps.runs
        bundle = deps.enforcer.pdp.bundle
        records = {case.agent: bundle.registry.agent(case.agent) for case in cases}
        if runs is None or any(
            record is None or record.model not in runs.providers for record in records.values()
        ):
            return JSONResponse({"error": "model_not_configured"}, status_code=503)
        if evaluations.running:
            return JSONResponse({"error": "evals_running"}, status_code=409)
        # Eval decisions go to a log of their own, removed with the job, so they never join
        # the audit trail. Each is still durable before its tool runs. Nothing can approve an
        # escalated call, so it is denied; a call the policy allows outright runs for real.
        workdir = tempfile.TemporaryDirectory(prefix="stateway-evals-")
        log = DecisionLog(Path(workdir.name) / "decisions.jsonl")
        eval_calls = ToolCalls(
            gateway,
            Enforcer(deps.enforcer.pdp, log, approver=DenyAllApprover()),
            TraceRecorder(),
            tenant_id=deps.tenant_id,
            skills=calls.skills,
        )
        max_turns = runs.max_turns
        providers = runs.providers

        async def run_case(case: EvalCase, *, without: str | None = None) -> RunResult:
            record = records[case.agent]
            if record is None:  # Checked above; the registry is immutable.
                raise RuntimeError("unregistered agent")
            if without is not None:
                # The agent is never told the skill exists, so it can't ask to load it.
                kept = tuple(name for name in record.skills if name != without)
                record = record.model_copy(update={"skills": kept})
            session = Session(
                intent=case.intent,
                tenant_id=deps.tenant_id,
                on_behalf_of=case.user or authoring.subject,
            )
            agent = build_agent(
                record,
                providers[record.model],
                eval_calls,
                TraceRecorder(),
                session,
                policy_bundle_digest=bundle.digest,
                max_turns=max_turns,
            )
            try:
                async with asyncio.timeout(_EVAL_RUN_SECONDS):
                    return await agent.run(case.prompt, session)
            except TimeoutError:
                # The case fails; the job goes on to the next one.
                return RunResult(
                    run_id=session.run_id,
                    end_reason="error",
                    final_text="",
                    turns=0,
                    usage=Usage(),
                    error="timeout",
                )

        def finished() -> None:
            log.close()
            workdir.cleanup()

        grouped: dict[str, list[EvalCase]] = {}
        for case in cases:
            grouped.setdefault(case.agent, []).append(case)
        measure = None
        if measured is not None:
            skill, digest = measured.name, measured.digest

            def conclude(
                count: int, pass_rate: float, ablation: AblationReport
            ) -> tuple[EvalEvidence, list[str]]:
                # Bound to the digest of the skill that ran: the one in the build in force.
                evidence = EvalEvidence(
                    skill=skill,
                    skill_digest=digest,
                    suite=f"{skill}-cases",
                    cases=count,
                    pass_rate=pass_rate,
                    ablation_win_rate=ablation.win_rate,
                )
                return evidence, evidence_shortfalls(evidence)

            measure = SkillMeasure(skill, partial(run_case, without=skill), conclude)
        job = evaluations.start(
            grouped, run_case, repeat=body.repeat, finished=finished, measure=measure
        )
        return JSONResponse(job.body(), status_code=202)

    async def dev_save_evidence(request: Request) -> Response:
        authoring = _authoring(request)
        if authoring is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        try:
            body = EvidenceBody.model_validate_json(await request.body())
        except ValidationError:
            return JSONResponse({"error": "invalid_request"}, status_code=422)
        job = evaluations.job
        evidence = job.evidence if job is not None and job.state == "completed" else None
        if evidence is None or evidence.skill != body.skill:
            return JSONResponse({"error": "no_evidence"}, status_code=409)
        text = json.dumps(evidence.model_dump(mode="json"), indent=2) + "\n"
        try:
            path, named = await asyncio.to_thread(authoring.save_evidence, body.skill, text)
        except AuthoringError as error:
            return JSONResponse({"error": error.code}, status_code=409)
        except OSError:
            return JSONResponse({"error": "not_editable"}, status_code=409)
        return JSONResponse({"path": path, "in_manifest": named})

    async def dev_cancel_evals(request: Request) -> Response:
        authoring = _authoring(request)
        if authoring is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        await evaluations.cancel()
        job = evaluations.job
        return JSONResponse(job.body() if job is not None else {"error": "not_found"})

    async def dev_tools(request: Request) -> Response:
        authoring = _authoring(request)
        if authoring is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        try:
            report = await authoring.tools()
        except BuildError as error:
            return JSONResponse(
                {"error": "invalid_app", "problems": list(error.problems)}, status_code=422
            )
        return JSONResponse(
            {
                "tools": [
                    {
                        "server": tool.server,
                        "name": tool.descriptor.name,
                        "description": tool.descriptor.description,
                        "input_schema": tool.descriptor.input_schema,
                        "digest": tool.digest,
                        "state": tool.state,
                    }
                    for tool in report.tools
                ],
                "missing": [{"server": server, "name": name} for server, name in report.missing],
                "problems": list(report.problems),
            }
        )

    async def dev_build(request: Request) -> Response:
        authoring = _authoring(request)
        if authoring is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        try:
            body = BuildBody.model_validate_json(await request.body() or b"{}")
        except ValidationError:
            return JSONResponse({"error": "invalid_request"}, status_code=422)
        try:
            rebuilt = await authoring.rebuild(update_lock=body.update_lock)
        except BuildError as error:
            return JSONResponse(
                {"error": "build_failed", "problems": list(error.problems)}, status_code=422
            )
        except (OSError, ValueError) as error:
            return JSONResponse(
                {"error": "build_failed", "problems": [str(error)]}, status_code=422
            )
        await _reload()
        return JSONResponse(
            {
                "release_digest": rebuilt.release_digest,
                "reloaded": last_reload["ok"] is True,
                "restart_for": list(rebuilt.restart_for),
            }
        )

    def _run_caller(request: Request) -> _RunCaller | None:
        caller = getattr(request.state, _CALLER_KEY, None)
        return caller if isinstance(caller, _RunCaller) else None

    async def start_run(request: Request) -> Response:
        runs, caller = deps.runs, _run_caller(request)
        if runs is None or caller is None:
            return JSONResponse({"error": "runs_not_configured"}, status_code=404)
        try:
            body = RunRequest.model_validate_json(await request.body())
        except ValidationError as error:
            return JSONResponse(
                {"error": "invalid_request", "fields": [list(e["loc"]) for e in error.errors()]},
                status_code=422,
            )
        bundle = deps.enforcer.pdp.bundle
        record = bundle.registry.agent(body.agent)
        if record is None or body.agent not in caller.grant.agents:
            # An agent that doesn't exist and one this caller may not run look the same.
            return JSONResponse({"error": "agent_not_permitted"}, status_code=403)
        if body.agent in deps.enforcer.revocations.agents:
            return JSONResponse({"error": "agent_revoked"}, status_code=403)
        run_id = f"run_{uuid.uuid4().hex}"
        intent, mismatch = _intent(request, body.intent)
        if mismatch is not None:
            return JSONResponse({"error": mismatch[0]}, status_code=403)
        if intent is None and (rules := intent_rules.get(record.agent_id)):
            # The caller named no intent: a typed decision chooses one, or declines to
            # (ADR-0006). The request text is used here and recorded nowhere.
            selection = await select_intent(
                record, body.input, RuleDecider(rules), deps.intent_bands or IntentBands()
            )
            deps.telemetry.emit(
                IntentSelected(
                    run_id=run_id,
                    tenant_id=deps.tenant_id,
                    agent_id=record.agent_id,
                    outcome=selection.outcome,
                    intent=selection.intent,
                    probability=round(selection.choice.probability, 6),
                    decider_version=selection.choice.decider_version[:128],
                )
            )
            if selection.outcome == "refuse":
                return JSONResponse({"error": "intent_refused"}, status_code=403)
            if selection.outcome == "escalate":
                # Not confident enough to bind: the caller confirms with the user and
                # starts the run again, naming the intent.
                return JSONResponse(
                    {
                        "error": "intent_unconfirmed",
                        "suggested": selection.intent,
                        "candidates": [
                            {"intent": name, "probability": round(probability, 6)}
                            for name, probability in selection.choice.probabilities
                        ],
                    },
                    status_code=409,
                )
            intent = selection.intent
        if intent is None or intent not in {declared.name for declared in record.intents}:
            return JSONResponse(
                {"error": "invalid_request", "fields": [["intent"]]}, status_code=422
            )
        provider = runs.providers.get(record.model)
        if provider is None:
            return JSONResponse({"error": "model_not_configured"}, status_code=503)
        session = Session(
            intent=intent, run_id=run_id, tenant_id=deps.tenant_id, on_behalf_of=caller.user
        )
        agent = build_agent(
            record,
            provider,
            calls,
            deps.telemetry,
            session,
            policy_bundle_digest=bundle.digest,
            max_turns=runs.max_turns,
        )
        try:
            status = runs.manager.start(
                agent,
                body.input,
                session,
                agent_id=record.agent_id,
                owner=caller.owner,
                history=body.turns(),
                tool_content=caller.grant.tool_content,
            )
        except RunLimitExceeded as limit:
            return JSONResponse({"error": limit.code}, status_code=429)
        return JSONResponse(status_body(status), status_code=202)

    async def run_status(request: Request) -> Response:
        runs, caller = deps.runs, _run_caller(request)
        if runs is None or caller is None:
            return JSONResponse({"error": "runs_not_configured"}, status_code=404)
        try:
            status = runs.manager.status(request.path_params["run_id"], caller.owner)
        except RunNotFound:
            return JSONResponse({"error": "not_found"}, status_code=404)
        return JSONResponse(status_body(status))

    async def cancel_run(request: Request) -> Response:
        runs, caller = deps.runs, _run_caller(request)
        if runs is None or caller is None:
            return JSONResponse({"error": "runs_not_configured"}, status_code=404)
        try:
            status = runs.manager.cancel(request.path_params["run_id"], caller.owner)
        except RunNotFound:
            return JSONResponse({"error": "not_found"}, status_code=404)
        return JSONResponse(status_body(status))

    async def run_events(request: Request) -> Response:
        runs, caller = deps.runs, _run_caller(request)
        if runs is None or caller is None:
            return JSONResponse({"error": "runs_not_configured"}, status_code=404)
        run_id = request.path_params["run_id"]
        last = request.headers.get("last-event-id") or request.query_params.get("after") or "0"
        if not last.isdigit():
            return JSONResponse(
                {"error": "invalid_request", "fields": [["after"]]}, status_code=422
            )
        try:
            runs.manager.status(run_id, caller.owner)
        except RunNotFound:
            return JSONResponse({"error": "not_found"}, status_code=404)
        return StreamingResponse(
            sse(runs.manager, run_id, caller.owner, int(last)),
            media_type="text/event-stream",
            # The stream carries content: nothing between the service and the caller may
            # keep a copy.
            headers={"cache-control": "no-store", "x-accel-buffering": "no"},
        )

    async def _compact_shipped() -> None:
        """Drop local records every destination has shipped, keeping the newest few."""
        if not deps.shippers or deps.retain_local_records is None:
            return
        shipped = min(shipper.status.shipped_sequence for shipper in deps.shippers)
        through = shipped - deps.retain_local_records
        if through >= 0:
            try:
                await asyncio.to_thread(deps.enforcer.log.compact, through)
            except DecisionLogError:
                _log.warning("Decision log compaction failed; will retry")

    async def _discover(catalog: ToolCatalog) -> None:
        """Compare what each upstream offers now with the approved catalog. A changed tool
        is hidden until its owner approves the new digest; a new tool arrives disabled."""
        for name, connection in connections.items():
            try:
                report = catalog.discover(name, await connection.list_tools())
            except Exception as error:
                # Its tools can't be checked against the catalog, so they are hidden until a
                # later check succeeds: a changed tool must never stay usable unnoticed.
                gateway.mark_unverified(name)
                _log.warning(
                    "Tool discovery failed for %s (%s); its tools are hidden",
                    name,
                    type(error).__name__,
                )
                continue
            gateway.mark_verified(name)
            for tool in report.changed:
                _log.warning("Tool %s on %s changed; hidden until re-approved", tool, name)
            for tool in report.added:
                _log.info("Tool %s on %s discovered; disabled until enabled", tool, name)

    async def _discovery_loop(interval_seconds: float) -> None:
        while True:
            await asyncio.sleep(interval_seconds)
            await _discover(gateway.catalog)

    async def _reload() -> None:
        """Load and check the new policy state, then swap it in. Any failure keeps the
        current state. The new catalog is checked against the upstreams before it is used,
        so a tool whose description changed never becomes visible in between."""
        if deps.reload is None:
            return
        async with reload_lock:
            try:
                state = await asyncio.to_thread(deps.reload)
                await _discover(state.catalog)
            except Exception as error:
                last_reload["ok"] = False
                _log.error("Policy reload failed (%s); the current policy stays in force", error)
                return
            gateway.catalog = state.catalog
            if state.allowlists is not None:
                gateway.allowlists = state.allowlists
            if state.identities is not None:
                principals.identities = state.identities
            if state.approvers is not None:
                principals.approvers = dict(state.approvers)
            if state.callers is not None:
                principals.callers = dict(state.callers)
            if state.viewers is not None:
                principals.viewers = state.viewers
            if state.intent_rules is not None:
                intent_rules.clear()
                intent_rules.update(state.intent_rules)
            deps.enforcer.pdp = state.pdp
            deps.enforcer.revocations = state.revocations
            calls.skills = state.skills
            last_reload["ok"] = True
            _log.info(
                "Policy reloaded: bundle %s, %d revoked agents, %d revoked tools, skills %s",
                state.pdp.bundle.digest,
                len(state.revocations.agents),
                len(state.revocations.tools),
                state.skills.digest if state.skills is not None else "none",
            )

    async def _purge_approvals() -> None:
        if deps.approvals is None or deps.approval_retention is None:
            return
        try:
            deleted = await deps.approvals.purge(older_than=deps.approval_retention)
        except Exception as error:
            _log.warning("Approval purge failed (%s); will retry", type(error).__name__)
            return
        if deleted:
            _log.info("Deleted %d decided approvals past retention", deleted)

    async def _approval_retention_loop() -> None:
        while True:
            await asyncio.sleep(3600)
            await _purge_approvals()

    async def _retention_loop() -> None:
        while True:
            await asyncio.sleep(deps.ship_interval_seconds)
            await _compact_shipped()

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        if deps.approvals is not None:
            await deps.approvals.expire_pending()
            await _purge_approvals()
        async with AsyncExitStack() as stack:
            for name, target in deps.upstreams.items():
                connection = await stack.enter_async_context(McpClientConnection(target))
                connections[name] = connection
                gateway.attach(name, connection)
            await _discover(gateway.catalog)
            await stack.enter_async_context(mcp_server.session_manager.run())
            tasks = [
                asyncio.create_task(shipper.run(interval_seconds=deps.ship_interval_seconds))
                for shipper in deps.shippers
            ]
            if deps.shippers and deps.retain_local_records is not None:
                tasks.append(asyncio.create_task(_retention_loop()))
            if deps.approvals is not None and deps.approval_retention is not None:
                tasks.append(asyncio.create_task(_approval_retention_loop()))
            if connections and deps.discovery_interval_seconds is not None:
                tasks.append(asyncio.create_task(_discovery_loop(deps.discovery_interval_seconds)))
            loop = asyncio.get_running_loop()
            hangup = deps.reload is not None and _on_hangup(
                loop, lambda: tasks.append(asyncio.create_task(_reload()))
            )
            try:
                yield
            finally:
                if hangup:
                    loop.remove_signal_handler(signal.SIGHUP)
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await evaluations.cancel()
                if deps.runs is not None:
                    # Runs end before the last flush, so the decisions they made are shipped.
                    await deps.runs.manager.aclose()
                for shipper in deps.shippers:
                    try:
                        await shipper.flush()
                    except Exception as error:
                        shipper.status.last_error = type(error).__name__
                await _compact_shipped()

    async def workbench_files(request: Request) -> Response:
        if deps.workbench is None:
            return JSONResponse({"error": "not_found"}, status_code=404)
        if request.url.path == WORKBENCH_PATH:
            # The page's asset paths are relative to the trailing slash.
            return RedirectResponse(WORKBENCH_PATH + "/", status_code=308)
        return deps.workbench.response(request.path_params.get("path", ""))

    app = Starlette(
        routes=[
            Route("/health", health, methods=["GET"]),
            Route("/ready", ready, methods=["GET"]),
            Route("/v1/decisions", decisions, methods=["POST"]),
            Route("/v1/approvals", list_approvals, methods=["GET"]),
            Route("/v1/approvals/{decision_id}", decide_approval, methods=["POST"]),
            Route("/v1/audit/decisions", audit_decisions, methods=["GET"]),
            Route("/v1/audit/release", audit_release, methods=["GET"]),
            Route("/v1/audit/runs", audit_runs, methods=["GET"]),
            Route("/v1/audit/runs/{run_id}", audit_run, methods=["GET"]),
            Route("/v1/dev/app", dev_app, methods=["GET"]),
            Route("/v1/dev/app/build", dev_build, methods=["POST"]),
            Route("/v1/dev/app/evals", dev_evals, methods=["GET"]),
            Route("/v1/dev/app/evals", dev_start_evals, methods=["POST"]),
            Route("/v1/dev/app/evals/cancel", dev_cancel_evals, methods=["POST"]),
            Route("/v1/dev/app/evals/cases", dev_add_eval_case, methods=["POST"]),
            Route("/v1/dev/app/evals/evidence", dev_save_evidence, methods=["POST"]),
            Route("/v1/dev/app/replay", dev_replay, methods=["POST"]),
            Route("/v1/dev/app/tools", dev_tools, methods=["GET"]),
            Route("/v1/dev/app/files/{path:path}", dev_read_file, methods=["GET"]),
            Route("/v1/dev/app/files/{path:path}", dev_write_file, methods=["PUT"]),
            Route("/v1/runs", start_run, methods=["POST"]),
            Route("/v1/runs/{run_id}", run_status, methods=["GET"]),
            Route("/v1/runs/{run_id}/events", run_events, methods=["GET"]),
            Route("/v1/runs/{run_id}/cancel", cancel_run, methods=["POST"]),
            Route(WORKBENCH_PATH, workbench_files, methods=["GET"]),
            Route(WORKBENCH_PATH + "/{path:path}", workbench_files, methods=["GET"]),
            Mount("/", app=mcp_app),
        ],
        middleware=[
            Middleware(_BodyLimit, max_bytes=deps.max_request_bytes),
            Middleware(
                _Identity,
                verifier=deps.verifier,
                principals=principals,
                tenant_id=deps.tenant_id,
                require_bound_intent=deps.require_bound_intent,
                public_prefix=WORKBENCH_PATH if deps.workbench is not None else None,
                author=deps.authoring.subject if deps.authoring is not None else None,
            ),
        ],
        lifespan=lifespan,
    )
    return app
