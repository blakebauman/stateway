"""Policy administration: agents, intents, constraints and declared tool inputs.

Names that become Cedar identifiers are restricted to a safe alphabet, so compiled policy
text never needs identifier escaping. Values compared at runtime (paths, amounts) are
escaped when they are compiled.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = [
    "SKILL_TOOL",
    "AgentRecord",
    "AllowedPrefixes",
    "Constraint",
    "Delegation",
    "DeniedPatterns",
    "Intent",
    "MaxValue",
    "MinValue",
    "OrgPolicy",
    "PolicyInputType",
    "PolicyRegistryError",
    "RegistrySnapshot",
    "ToolPolicySpec",
]

type Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*(?:[-.][a-z0-9_]+)*$", max_length=64)]
type PolicyInputType = Literal["string", "path", "long"]
type RiskTier = Literal["low", "medium", "high"]

SKILL_TOOL = "load_skill"
"""Reserved action name for progressive skill loading; compiled from each agent's skills."""


class PolicyRegistryError(ValueError):
    """A registry change would produce an invalid or ambiguous policy."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AllowedPrefixes(_Model):
    """Deny unless the string input starts with one of the prefixes."""

    kind: Literal["allowed_prefixes"] = "allowed_prefixes"
    name: Name
    input: Name
    prefixes: tuple[Annotated[str, Field(min_length=1, max_length=1024)], ...] = Field(min_length=1)


class DeniedPatterns(_Model):
    """Deny when the string input matches a pattern, where ``*`` matches any characters.
    With ``case_insensitive``, the input and patterns are compared case-folded."""

    kind: Literal["denied_patterns"] = "denied_patterns"
    name: Name
    input: Name
    patterns: tuple[Annotated[str, Field(min_length=1, max_length=1024)], ...] = Field(min_length=1)
    case_insensitive: bool = False


class MaxValue(_Model):
    """Deny when the integer input exceeds the maximum."""

    kind: Literal["max_value"] = "max_value"
    name: Name
    input: Name
    maximum: int


class MinValue(_Model):
    """Deny when the integer input is below the minimum."""

    kind: Literal["min_value"] = "min_value"
    name: Name
    input: Name
    minimum: int


type Constraint = Annotated[
    AllowedPrefixes | DeniedPatterns | MaxValue | MinValue, Field(discriminator="kind")
]


class Delegation(_Model):
    """Require a verified user the agent acts on behalf of, optionally matching patterns
    where ``*`` matches any characters (for example ``*@example.com``)."""

    users: tuple[Annotated[str, Field(min_length=1, max_length=256)], ...] = ("*",)


class ToolPolicySpec(_Model):
    """A tool's declared policy inputs: the only argument fields policy can see or record."""

    name: Name
    inputs: dict[Name, PolicyInputType] = Field(default_factory=dict)


class Intent(_Model):
    name: Name
    description: str = Field(min_length=1, max_length=500)
    actions: tuple[Name, ...] = Field(min_length=1)
    approval_required: tuple[Name, ...] = ()
    constraints: tuple[Constraint, ...] = ()
    delegation: Delegation | None = None

    @model_validator(mode="after")
    def _approvals_are_actions(self) -> Intent:
        if extra := set(self.approval_required) - set(self.actions):
            raise ValueError(f"approval_required names actions outside the intent: {sorted(extra)}")
        return self


class AgentRecord(_Model):
    agent_id: Name
    version: Annotated[str, Field(pattern=r"^[0-9A-Za-z.+-]{1,32}$")]
    owner: Annotated[str, Field(min_length=1, max_length=128)]
    persona: Annotated[str, Field(min_length=1, max_length=500)]
    risk_tier: RiskTier
    model: Annotated[str, Field(min_length=1, max_length=128)]
    intents: tuple[Intent, ...] = Field(min_length=1)
    skills: tuple[Name, ...] = ()
    constraints: tuple[Constraint, ...] = ()
    delegation: Delegation | None = None

    @model_validator(mode="after")
    def _unique_intents(self) -> AgentRecord:
        names = [intent.name for intent in self.intents]
        if len(names) != len(set(names)):
            raise ValueError("Intent names must be unique within an agent")
        return self


class OrgPolicy(_Model):
    """Organization-wide constraints. They apply to every agent and cannot be removed."""

    constraints: tuple[Constraint, ...] = ()
    delegation: Delegation | None = None
    revoked_agents: tuple[Name, ...] = ()
    revoked_tools: tuple[Name, ...] = ()


class RegistrySnapshot(_Model):
    """Everything the compiler needs, validated as one unit."""

    version: Annotated[str, Field(pattern=r"^[0-9A-Za-z.+-]{1,64}$")]
    org: OrgPolicy = OrgPolicy()
    tools: tuple[ToolPolicySpec, ...] = ()
    agents: tuple[AgentRecord, ...] = ()

    @model_validator(mode="after")
    def _references_resolve(self) -> RegistrySnapshot:
        tools = {tool.name: tool for tool in self.tools}
        if len(tools) != len(self.tools):
            raise ValueError("Tool names must be unique")
        if SKILL_TOOL in tools:
            raise ValueError(f"{SKILL_TOOL} is reserved for skill loading")
        agents = [agent.agent_id for agent in self.agents]
        if len(agents) != len(set(agents)):
            raise ValueError("Agent IDs must be unique")
        for agent in self.agents:
            for intent in agent.intents:
                for action in intent.actions:
                    if action not in tools:
                        raise ValueError(
                            f"Agent {agent.agent_id} intent {intent.name} "
                            f"names unknown tool {action}"
                        )
        return self

    def tool(self, name: str) -> ToolPolicySpec | None:
        if name == SKILL_TOOL:
            return ToolPolicySpec(name=SKILL_TOOL, inputs={"skill": "string"})
        return next((tool for tool in self.tools if tool.name == name), None)

    def agent(self, agent_id: str) -> AgentRecord | None:
        return next((agent for agent in self.agents if agent.agent_id == agent_id), None)
