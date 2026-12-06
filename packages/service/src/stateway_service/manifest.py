"""The app manifest, the tool lock and the release index (ADR-0010).

- ``stateway.toml`` (``stateway.app.v1``) names an app: its registry, its skills and their
  promotions, the upstream servers its tools come from, and its intent rules. It is reviewed in
  Git and holds no address or secret outside ``[dev]``.
- ``stateway.lock`` (``stateway.lock.v1``) records the approved description digest of every
  enabled tool. Changing it is a reviewed change, and that review is the approval.
- ``release.json`` (``stateway.release.v1``) indexes a built release: each artifact's path and
  digest. The service loads a release by the digest of this file.
"""

import hashlib
import tomllib
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from stateway_policy import IntentRule
from stateway_skills import Tier

__all__ = [
    "LOCK_NAME",
    "MANIFEST_NAME",
    "RELEASE_NAME",
    "AppManifest",
    "Artifact",
    "DevConfig",
    "DevModel",
    "LockedTool",
    "Release",
    "ServerSpec",
    "SkillPromotion",
    "ToolLock",
    "file_digest",
    "load_manifest",
]

MANIFEST_NAME = "stateway.toml"
LOCK_NAME = "stateway.lock"
RELEASE_NAME = "release.json"

type _Name = str


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SkillPromotion(_Model):
    """How one skill enters the bundle. The promotion gate still decides: a tier above
    ``domain`` needs eval evidence for the skill's exact digest."""

    tier: Tier = "domain"
    approved_by: tuple[str, ...] = Field(min_length=1)
    promoted_at: datetime
    """Recorded in the bundle. Fixed here so the same sources build the same release."""
    evidence: Path | None = None
    """An ``EvalEvidence`` JSON file, relative to the manifest."""


class ServerSpec(_Model):
    """An upstream MCP server, by name. Its address belongs to the deployment."""

    owner: str = Field(min_length=1, max_length=128)
    """Who approves this server's tools and their description changes."""
    tools: tuple[str, ...] = Field(min_length=1)
    """The tools to enable from this server. Everything else it offers stays disabled."""
    passes_user: bool = False
    """Tell this server the verified user each call is for, in the call's ``_meta``."""


class KnowledgeSpec(_Model):
    """A knowledge source, by name (ADR-0013)."""

    tool: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    """The enabled tool that searches it. It answers in ``stateway.knowledge.v1``."""


class AgentIntentRules(_Model):
    """Rules for choosing one agent's session intent from a request (ADR-0006)."""

    agent: str
    rules: tuple[IntentRule, ...] = Field(min_length=1)


class DevModel(_Model):
    base_url: str
    api_key_env: str | None = None
    allow_plain_http: bool = False


class DevConfig(_Model):
    """Local addresses for ``stateway dev`` and ``stateway build``. Never used by a deployment."""

    servers: dict[str, str] = Field(default_factory=dict)
    models: dict[str, DevModel] = Field(default_factory=dict)
    port: int = Field(default=8080, ge=1, le=65535)


class AppManifest(_Model):
    format: Literal["stateway.app.v1"]
    name: str = Field(pattern=r"^[a-z][a-z0-9-]{0,63}$")
    version: str = Field(min_length=1, max_length=64)
    registry: Path = Path("registry.toml")
    skills_dir: Path | None = None
    """The directory holding one folder per skill. Required when ``skills`` is not empty."""
    evals: Path | None = None
    """The eval cases file (``stateway.evals.v1``), relative to the manifest."""
    skills: dict[_Name, SkillPromotion] = Field(default_factory=dict)
    servers: dict[_Name, ServerSpec] = Field(default_factory=dict)
    knowledge: dict[_Name, KnowledgeSpec] = Field(default_factory=dict)
    intent_rules: tuple[AgentIntentRules, ...] = ()
    dev: DevConfig = DevConfig()

    @model_validator(mode="after")
    def _consistent(self) -> AppManifest:
        if self.skills and self.skills_dir is None:
            raise ValueError("skills need skills_dir")
        seen: dict[str, str] = {}
        for server, spec in self.servers.items():
            for tool in spec.tools:
                if tool in seen:
                    raise ValueError(f"Tool {tool!r} is listed under {seen[tool]!r} and {server!r}")
                seen[tool] = server
        searched: dict[str, str] = {}
        for source, named in self.knowledge.items():
            if named.tool not in seen:
                raise ValueError(
                    f"Knowledge source {source!r} names tool {named.tool!r}, which no server lists"
                )
            if named.tool in searched:
                raise ValueError(
                    f"Tool {named.tool!r} searches both {searched[named.tool]!r} and {source!r}"
                )
            searched[named.tool] = source
        agents = [entry.agent for entry in self.intent_rules]
        if len(agents) != len(set(agents)):
            raise ValueError("intent_rules lists an agent twice")
        return self

    def tool_servers(self) -> dict[str, str]:
        """Each enabled tool and the server it comes from."""
        return {tool: server for server, spec in self.servers.items() for tool in spec.tools}


def load_manifest(path: Path) -> AppManifest:
    with path.open("rb") as stream:
        return AppManifest.model_validate(tomllib.load(stream))


class LockedTool(_Model):
    server: str
    owner: str
    digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    """The digest of the tool's name, description and input schema, as approved."""


class ToolLock(_Model):
    format: Literal["stateway.lock.v1"] = "stateway.lock.v1"
    tools: dict[_Name, LockedTool] = Field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> ToolLock:
        return cls.model_validate_json(path.read_text(encoding="utf-8"))

    def save(self, path: Path) -> None:
        ordered = ToolLock(tools=dict(sorted(self.tools.items())))
        path.write_text(ordered.model_dump_json(indent=2) + "\n", encoding="utf-8")


class Artifact(_Model):
    path: str = Field(pattern=r"^[A-Za-z0-9._-]+$")
    """A file or directory name inside the release directory."""
    digest: str


class Release(_Model):
    format: Literal["stateway.release.v1"] = "stateway.release.v1"
    app: str
    version: str
    policy_bundle: Artifact
    """Digest: the bundle's own content digest."""
    catalog: Artifact
    """Digest: SHA-256 of the catalog file."""
    skills: Artifact | None = None
    """Digest: the skills bundle's manifest digest."""
    allowlists: dict[_Name, tuple[str, ...]] = Field(default_factory=dict)
    """For each agent, the tools its intents name."""
    intent_rules: tuple[AgentIntentRules, ...] = ()

    @classmethod
    def load(cls, directory: Path, *, expected_digest: str) -> Release:
        """Read a release index, refusing it when the file doesn't hash to the pinned digest."""
        path = directory / RELEASE_NAME
        if file_digest(path) != expected_digest:
            raise ValueError("Release index does not match release_digest")
        return cls.model_validate_json(path.read_text(encoding="utf-8"))


def file_digest(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
