"""The policy decision point: deterministic, fail-closed, explainable."""

import posixpath
import re
import uuid
from collections.abc import Iterable, Mapping
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .cedar import CedarEngine, EngineRequest, PolicyBundle, PolicyEngine
from .registry import SKILL_TOOL

__all__ = [
    "Decision",
    "DecisionRequest",
    "Outcome",
    "PolicyDecisionPoint",
    "undeclared_inputs_reason",
]

type Outcome = Literal["allow", "deny", "escalate"]
type InputValue = Annotated[str, Field(max_length=4096)] | int


class DecisionRequest(BaseModel):
    """What the PEP asks. ``inputs`` holds only the tool's declared policy inputs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    agent_id: str
    tool: str
    intent: str
    inputs: dict[str, InputValue] = Field(default_factory=dict)
    on_behalf_of: str | None = Field(default=None, min_length=1, max_length=256)
    """The verified user the agent acts for. Set only from verified identity."""
    tenant_id: str = "default"
    run_id: str = "unknown"
    call_id: str = "unknown"


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    decision_id: str
    outcome: Outcome
    reason_code: str
    reasons: tuple[str, ...]
    policy_ids: tuple[str, ...]
    bundle_version: str
    bundle_digest: str
    mode: Literal["enforce", "shadow"] = "enforce"

    def explain(self) -> str:
        detail = "; ".join(self.reasons)
        ids = f" [policies: {', '.join(self.policy_ids)}]" if self.policy_ids else ""
        return f"{self.outcome} ({self.reason_code}): {detail}{ids}"


class PolicyDecisionPoint:
    def __init__(
        self,
        bundle: PolicyBundle,
        *,
        engine: PolicyEngine | None = None,
        mode: Literal["enforce", "shadow"] = "enforce",
    ) -> None:
        self.bundle = bundle
        self._engine = engine if engine is not None else CedarEngine()
        self._mode: Literal["enforce", "shadow"] = mode

    def _decision(
        self,
        outcome: Outcome,
        code: str,
        reasons: tuple[str, ...],
        policy_ids: tuple[str, ...] = (),
        *,
        decision_id: str | None = None,
    ) -> Decision:
        return Decision(
            decision_id=decision_id or f"dec_{uuid.uuid4().hex}",
            outcome=outcome,
            reason_code=code,
            reasons=reasons,
            policy_ids=policy_ids,
            bundle_version=self.bundle.version,
            bundle_digest=self.bundle.digest,
            mode=self._mode,
        )

    def decide(self, request: DecisionRequest, *, decision_id: str | None = None) -> Decision:
        """Return allow, deny or escalate. Any error is a deny (fail-closed)."""
        try:
            return self._decide(request, decision_id)
        except Exception as error:
            return self._decision(
                "deny",
                "pdp_error",
                (f"Policy evaluation failed ({type(error).__name__})",),
                decision_id=decision_id,
            )

    def _decide(self, request: DecisionRequest, decision_id: str | None) -> Decision:
        registry = self.bundle.registry

        def deny(code: str, reason: str) -> Decision:
            return self._decision("deny", code, (reason,), decision_id=decision_id)

        agent = registry.agent(request.agent_id)
        if agent is None:
            return deny("unregistered_agent", f"Agent {request.agent_id!r} is not registered")
        intent = next((i for i in agent.intents if i.name == request.intent), None)
        if intent is None:
            return deny(
                "intent_not_permitted",
                f"Intent {request.intent!r} is not permitted for agent {agent.agent_id!r}",
            )
        spec = registry.tool(request.tool)
        if spec is None:
            return deny("unknown_tool", f"Tool {request.tool!r} has no policy declaration")
        problem = _input_problem(spec.inputs, request.inputs)
        if problem is not None:
            return deny("invalid_policy_input", problem)
        context: dict[str, object] = {
            "intent": request.intent,
            "risk_tier": agent.risk_tier,
            "input": dict(request.inputs),
            "input_folded": {
                name: value.casefold()
                for name, value in request.inputs.items()
                if isinstance(value, str)
            },
        }
        if request.on_behalf_of is not None:
            context["on_behalf_of"] = request.on_behalf_of
        engine_request = EngineRequest(agent.agent_id, request.tool, context)
        main = self._engine.evaluate(self.bundle.policies, engine_request)
        if main.errors:
            return self._decision(
                "deny", "pdp_error", main.errors, main.policy_ids, decision_id=decision_id
            )
        if not main.allowed:
            if main.policy_ids:
                return self._decision(
                    "deny",
                    "forbidden",
                    (f"A forbid policy matched {request.tool!r}",),
                    main.policy_ids,
                    decision_id=decision_id,
                )
            if request.tool == SKILL_TOOL:
                return deny(
                    "skill_not_assigned",
                    f"Skill {request.inputs.get('skill')!r} is not assigned to agent "
                    f"{agent.agent_id!r}",
                )
            in_intent = request.tool in intent.actions
            code = "default_deny" if in_intent else "out_of_intent"
            reason = (
                f"No policy permits {request.tool!r} for intent {intent.name!r}"
                if in_intent
                else f"{request.tool!r} is outside intent {intent.name!r}, which allows "
                f"{', '.join(intent.actions)}"
            )
            return self._decision("deny", code, (reason,), decision_id=decision_id)
        if self.bundle.approval_policies.strip():
            approval = self._engine.evaluate(self.bundle.approval_policies, engine_request)
            if approval.allowed:
                return self._decision(
                    "escalate",
                    "approval_required",
                    (f"{request.tool!r} requires human approval in intent {intent.name!r}",),
                    main.policy_ids + approval.policy_ids,
                    decision_id=decision_id,
                )
        return self._decision(
            "allow",
            "permitted",
            (f"{request.tool!r} is permitted for intent {intent.name!r}",),
            main.policy_ids,
            decision_id=decision_id,
        )


def _input_problem(declared: Mapping[str, str], supplied: Mapping[str, str | int]) -> str | None:
    if extra := set(supplied) - set(declared):
        return undeclared_inputs_reason(extra)
    for name, kind in declared.items():
        if name not in supplied:
            return f"Missing policy input {name!r}"
        value = supplied[name]
        if kind == "long" and (isinstance(value, bool) or not isinstance(value, int)):
            return f"Policy input {name!r} must be an integer"
        if kind in ("string", "path") and not isinstance(value, str):
            return f"Policy input {name!r} must be a string"
        if kind == "path" and isinstance(value, str) and not _canonical_path(value):
            return f"Policy input {name!r} must be a normalized relative path"
    return None


def _canonical_path(value: str) -> bool:
    """Relative, normalized, no parent segments, no separators other than ``/``. The tool
    receives exactly this value, so policy and tool agree on what it names."""
    return (
        bool(value)
        and "\0" not in value
        and "\\" not in value
        and not value.startswith("/")
        and posixpath.normpath(value) == value
        and value != "."
        and ".." not in value.split("/")
    )


_INPUT_NAME = re.compile(r"^[a-z][a-z0-9_]*(?:[-.][a-z0-9_]+)*$")


def undeclared_inputs_reason(names: Iterable[str]) -> str:
    """Name undeclared inputs only when they look like input names, so the reason never
    echoes caller-controlled text."""
    names = sorted(set(names))
    shown = [name for name in names if len(name) <= 64 and _INPUT_NAME.fullmatch(name)][:10]
    hidden = len(names) - len(shown)
    detail = ", ".join(shown)
    if hidden:
        detail = f"{detail} and {hidden} more" if detail else f"{hidden} unnamed"
    return f"Undeclared policy inputs: {detail}"
