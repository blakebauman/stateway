"""Compile a registry snapshot into Cedar policies and evaluate them in-process."""

import functools
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Annotated, Protocol

import cedarpy
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .registry import (
    SKILL_TOOL,
    AgentRecord,
    AllowedPrefixes,
    Constraint,
    Delegation,
    DeniedPatterns,
    MaxValue,
    MinValue,
    PolicyRegistryError,
    RegistrySnapshot,
    ToolPolicySpec,
)

__all__ = [
    "CedarEngine",
    "EngineRequest",
    "EngineResult",
    "PolicyBundle",
    "PolicyEngine",
    "bundle_digest",
    "cedar_string",
    "compile_bundle",
]

type PolicyInputValue = str | int


def cedar_string(value: str, *, pattern: bool = False) -> str:
    """Quote a value as a Cedar string literal; in ``like`` patterns, ``*`` stays a wildcard
    only when ``pattern`` is set. Otherwise literal stars are escaped."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    escaped = escaped.replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")
    escaped = escaped.replace("\0", "\\0")
    if not pattern:
        escaped = escaped.replace("*", "\\*")
    return f'"{escaped}"'


def bundle_digest(policies: str, approval_policies: str, registry: RegistrySnapshot) -> str:
    """The content digest of a bundle: its policy texts and the registry they came from."""
    source = json.dumps(
        {
            "policies": policies,
            "approvals": approval_policies,
            "registry": registry.model_dump(mode="json"),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return "sha256:" + hashlib.sha256(source.encode()).hexdigest()


class PolicyBundle(BaseModel):
    """A compiled, validated, content-addressed policy bundle."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_: Annotated[str, Field(alias="schema")] = "stateway.policy.bundle.v1"
    version: str
    digest: str
    policies: str
    approval_policies: str
    cedar_schema: dict[str, object]
    registry: RegistrySnapshot

    @model_validator(mode="after")
    def _digest_matches_content(self) -> PolicyBundle:
        """A bundle whose content does not hash to its digest cannot be constructed, so a
        pinned digest always describes the policies that will be evaluated."""
        if self.digest != bundle_digest(self.policies, self.approval_policies, self.registry):
            raise ValueError("Policy bundle content does not match its digest")
        return self


@dataclass(frozen=True, slots=True)
class EngineRequest:
    agent_id: str
    action: str
    context: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class EngineResult:
    allowed: bool
    policy_ids: tuple[str, ...]
    errors: tuple[str, ...]


class PolicyEngine(Protocol):
    def evaluate(self, policies: str, request: EngineRequest) -> EngineResult: ...


@functools.lru_cache(maxsize=16)
def _parsed(policies: str) -> cedarpy.PolicySet:
    """Parse a policy text once. Parsing dominates evaluation and grows with the bundle, so
    a running service parses each bundle's two policy sets once, not on every decision. The
    parsed set is immutable, so caching it can't change a decision."""
    return cedarpy.PolicySet.from_str(policies)


class CedarEngine:
    """Cedar evaluation through the cedarpy binding. Deterministic and in-process."""

    def evaluate(self, policies: str, request: EngineRequest) -> EngineResult:
        result = cedarpy.is_authorized(
            {
                "principal": {"type": "Agent", "id": request.agent_id},
                "action": {"type": "Action", "id": request.action},
                "resource": {"type": "Tool", "id": request.action},
                "context": dict(request.context),
            },
            _parsed(policies),
            [],
        )
        ids = result.diagnostics.id_annotations_by_reason
        reasons = tuple(sorted(ids.get(reason, reason) for reason in result.diagnostics.reasons))
        return EngineResult(
            allowed=result.allowed,
            policy_ids=reasons,
            errors=tuple(str(error) for error in result.diagnostics.errors),
        )


def _constraint_condition(constraint: Constraint) -> str:
    field = f"context.input.{constraint.input}"
    match constraint:
        case AllowedPrefixes():
            allowed = " || ".join(
                f'{field} like {cedar_string(prefix)[:-1]}*"' for prefix in constraint.prefixes
            )
            return f"!({allowed})"
        case DeniedPatterns():
            if constraint.case_insensitive:
                folded = f"context.input_folded.{constraint.input}"
                return " || ".join(
                    f"{folded} like {cedar_string(pattern.casefold(), pattern=True)}"
                    for pattern in constraint.patterns
                )
            return " || ".join(
                f"{field} like {cedar_string(pattern, pattern=True)}"
                for pattern in constraint.patterns
            )
        case MaxValue():
            return f"{field} > {constraint.maximum}"
        case MinValue():
            return f"{field} < {constraint.minimum}"


def _delegation_forbid(
    delegation: Delegation, *, policy_id: str, principal: str, intent: str | None
) -> str:
    """Forbid every action unless a verified user is present and matches a pattern."""
    scope = f"principal == Agent::{cedar_string(principal)}" if principal else "principal"
    intent_clause = f"context.intent == {cedar_string(intent)} && " if intent else ""
    users = " || ".join(
        f"context.on_behalf_of like {cedar_string(pattern, pattern=True)}"
        for pattern in delegation.users
    )
    return (
        f'@id("{policy_id}")\n'
        f"forbid({scope}, action, resource)\n"
        f"when {{ {intent_clause}!(context has on_behalf_of && ({users})) }};"
    )


def _input_type(constraint: Constraint) -> str:
    return "long" if isinstance(constraint, (MaxValue, MinValue)) else "string"


def _compatible(declared: str | None, needed: str) -> bool:
    """Path inputs are strings to Cedar, so string constraints apply to them."""
    return declared == needed or (needed == "string" and declared == "path")


def _forbids(
    constraint: Constraint,
    *,
    policy_id: str,
    tools: Mapping[str, ToolPolicySpec],
    actions: tuple[str, ...],
    principal: str,
    intent: str | None,
) -> list[str]:
    applicable = [
        name
        for name in actions
        if _compatible(tools[name].inputs.get(constraint.input), _input_type(constraint))
    ]
    if not applicable:
        raise PolicyRegistryError(
            f"Constraint {policy_id} applies to no action that declares "
            f"{_input_type(constraint)} input {constraint.input!r}"
        )
    scope = f"principal == Agent::{cedar_string(principal)}" if principal else "principal"
    intent_clause = f"context.intent == {cedar_string(intent)} && " if intent else ""
    condition = _constraint_condition(constraint)
    return [
        f'@id("{policy_id}/{action}")\n'
        f"forbid({scope}, action == Action::{cedar_string(action)}, resource)\n"
        f"when {{ {intent_clause}({condition}) }};"
        for action in applicable
    ]


def _cedar_schema(tools: Mapping[str, ToolPolicySpec]) -> dict[str, object]:
    actions: dict[str, object] = {}
    for tool in tools.values():
        actions[tool.name] = {
            "appliesTo": {
                "principalTypes": ["Agent"],
                "resourceTypes": ["Tool"],
                "context": {
                    "type": "Record",
                    "attributes": {
                        "intent": {"type": "String"},
                        "risk_tier": {"type": "String"},
                        "on_behalf_of": {"type": "String", "required": False},
                        "input": {
                            "type": "Record",
                            "attributes": {
                                name: {"type": "Long" if kind == "long" else "String"}
                                for name, kind in tool.inputs.items()
                            },
                        },
                        "input_folded": {
                            "type": "Record",
                            "attributes": {
                                name: {"type": "String"}
                                for name, kind in tool.inputs.items()
                                if kind != "long"
                            },
                        },
                    },
                },
            }
        }
    return {"": {"entityTypes": {"Agent": {}, "Tool": {}}, "actions": actions}}


def _agent_policies(
    agent: AgentRecord, tools: Mapping[str, ToolPolicySpec]
) -> tuple[list[str], list[str]]:
    main: list[str] = []
    approvals: list[str] = []
    principal = f"Agent::{cedar_string(agent.agent_id)}"
    base = f"agent:{agent.agent_id}"
    for intent in agent.intents:
        intent_id = f"{base}/intent:{intent.name}"
        for action in intent.actions:
            rule = (
                f"(principal == {principal}, action == Action::{cedar_string(action)}, resource)\n"
                f"when {{ context.intent == {cedar_string(intent.name)} }};"
            )
            main.append(f'@id("{intent_id}/allow:{action}")\npermit{rule}')
            if action in intent.approval_required:
                approvals.append(f'@id("{intent_id}/approve:{action}")\npermit{rule}')
        if intent.delegation is not None:
            main.append(
                _delegation_forbid(
                    intent.delegation,
                    policy_id=f"{intent_id}/delegation",
                    principal=agent.agent_id,
                    intent=intent.name,
                )
            )
        for constraint in intent.constraints:
            main += _forbids(
                constraint,
                policy_id=f"{intent_id}/constraint:{constraint.name}",
                tools=tools,
                actions=intent.actions,
                principal=agent.agent_id,
                intent=intent.name,
            )
    if agent.delegation is not None:
        main.append(
            _delegation_forbid(
                agent.delegation,
                policy_id=f"{base}/delegation",
                principal=agent.agent_id,
                intent=None,
            )
        )
    every_action = tuple(dict.fromkeys(a for intent in agent.intents for a in intent.actions))
    for constraint in agent.constraints:
        main += _forbids(
            constraint,
            policy_id=f"{base}/constraint:{constraint.name}",
            tools=tools,
            actions=every_action,
            principal=agent.agent_id,
            intent=None,
        )
    if agent.skills:
        names = ", ".join(cedar_string(skill) for skill in agent.skills)
        main.append(
            f'@id("{base}/skills")\n'
            f"permit(principal == {principal}, action == Action::{cedar_string(SKILL_TOOL)}, "
            f"resource)\nwhen {{ [{names}].contains(context.input.skill) }};"
        )
    return main, approvals


def compile_bundle(snapshot: RegistrySnapshot) -> PolicyBundle:
    """Compile and validate. Any error rejects the whole bundle."""
    tools = {tool.name: tool for tool in snapshot.tools}
    tools[SKILL_TOOL] = ToolPolicySpec(name=SKILL_TOOL, inputs={"skill": "string"})
    main: list[str] = []
    approvals: list[str] = []
    for agent in snapshot.agents:
        agent_main, agent_approvals = _agent_policies(agent, tools)
        main += agent_main
        approvals += agent_approvals
    every_tool = tuple(name for name in tools if name != SKILL_TOOL)
    for constraint in snapshot.org.constraints:
        main += _forbids(
            constraint,
            policy_id=f"org/constraint:{constraint.name}",
            tools=tools,
            actions=every_tool,
            principal="",
            intent=None,
        )
    if snapshot.org.delegation is not None:
        main.append(
            _delegation_forbid(
                snapshot.org.delegation, policy_id="org/delegation", principal="", intent=None
            )
        )
    for agent_id in snapshot.org.revoked_agents:
        main.append(
            f'@id("org/revoked-agent:{agent_id}")\n'
            f"forbid(principal == Agent::{cedar_string(agent_id)}, action, resource);"
        )
    for tool in snapshot.org.revoked_tools:
        main.append(
            f'@id("org/revoked-tool:{tool}")\n'
            f"forbid(principal, action == Action::{cedar_string(tool)}, resource);"
        )
    policies = "\n\n".join(main) + "\n"
    approval_policies = "\n\n".join(approvals) + "\n"
    schema = _cedar_schema(tools)
    for label, text in (("policies", policies), ("approval policies", approval_policies)):
        if not text.strip():
            continue
        result = cedarpy.validate_policies(text, json.dumps(schema))
        if not result.validation_passed:
            errors = "; ".join(str(error) for error in result.errors)
            raise PolicyRegistryError(f"Compiled {label} failed validation: {errors}")
    return PolicyBundle(
        version=snapshot.version,
        digest=bundle_digest(policies, approval_policies, snapshot),
        policies=policies,
        approval_policies=approval_policies,
        cedar_schema=schema,
        registry=snapshot,
    )
