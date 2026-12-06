"""The tool catalog: every discovered tool starts disabled, and description changes need
owner approval before the tool is visible again."""

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "CatalogEntry",
    "CatalogError",
    "CatalogFile",
    "DiscoveryReport",
    "ToolCatalog",
    "ToolDescriptor",
    "descriptor_digest",
]

type PolicyInputType = Literal["string", "path", "long"]


class CatalogError(ValueError):
    pass


def _object_schema() -> dict[str, object]:
    return {"type": "object"}


class ToolDescriptor(BaseModel):
    """A tool as an MCP server describes it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    description: str = ""
    input_schema: dict[str, object] = Field(default_factory=_object_schema)


def descriptor_digest(descriptor: ToolDescriptor) -> str:
    canonical = json.dumps(
        descriptor.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
    )
    return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


class CatalogEntry(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    server: str
    descriptor: ToolDescriptor
    digest: str
    enabled: bool = False
    approved_digest: str | None = None
    owner: str | None = None
    policy_inputs: dict[str, PolicyInputType] = Field(default_factory=dict)
    passes_user: bool = False
    """Send the verified user the call is for to the tool's server, in the call's ``_meta``."""
    knowledge: str | None = Field(default=None, pattern=r"^[a-z][a-z0-9_-]{0,63}$")
    """The knowledge source this tool searches, when it is one."""

    @property
    def name(self) -> str:
        return self.descriptor.name

    @property
    def usable(self) -> bool:
        return self.enabled and self.approved_digest == self.digest


class DiscoveryReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    added: tuple[str, ...]
    changed: tuple[str, ...]
    removed: tuple[str, ...]


class CatalogFile(BaseModel):
    """The persisted ``stateway.gateway.catalog.v1`` document."""

    model_config = ConfigDict(extra="forbid")

    schema_: Literal["stateway.gateway.catalog.v1"] = Field(
        default="stateway.gateway.catalog.v1", alias="schema"
    )
    entries: list[CatalogEntry]


class ToolCatalog:
    def __init__(self, entries: list[CatalogEntry] | None = None) -> None:
        self._entries = {entry.name: entry for entry in entries or []}

    def get(self, name: str) -> CatalogEntry | None:
        return self._entries.get(name)

    def entries(self) -> list[CatalogEntry]:
        return sorted(self._entries.values(), key=lambda entry: entry.name)

    def discover(self, server: str, descriptors: list[ToolDescriptor]) -> DiscoveryReport:
        """Record what a server offers. New tools are disabled; changed tools keep their
        state but stop being usable until the owner approves the new description.

        The listing is checked before anything changes, so a rejected listing leaves the
        catalog exactly as it was."""
        added: list[str] = []
        changed: list[str] = []
        seen: set[str] = set()
        for descriptor in descriptors:
            if descriptor.name in seen:
                raise CatalogError(f"Server {server} lists {descriptor.name} twice")
            seen.add(descriptor.name)
            existing = self._entries.get(descriptor.name)
            if existing is not None and existing.server != server:
                raise CatalogError(
                    f"Tool {descriptor.name} is already provided by server {existing.server}"
                )
        for descriptor in descriptors:
            digest = descriptor_digest(descriptor)
            existing = self._entries.get(descriptor.name)
            if existing is None:
                self._entries[descriptor.name] = CatalogEntry(
                    server=server, descriptor=descriptor, digest=digest
                )
                added.append(descriptor.name)
            elif existing.digest != digest:
                self._entries[descriptor.name] = existing.model_copy(
                    update={"descriptor": descriptor, "digest": digest}
                )
                changed.append(descriptor.name)
        removed = [
            name
            for name, entry in self._entries.items()
            if entry.server == server and name not in seen
        ]
        for name in removed:
            self._entries[name] = self._entries[name].model_copy(update={"enabled": False})
        return DiscoveryReport(added=tuple(added), changed=tuple(changed), removed=tuple(removed))

    def _require(self, name: str) -> CatalogEntry:
        entry = self._entries.get(name)
        if entry is None:
            raise CatalogError(f"Unknown tool {name}")
        return entry

    def enable(
        self,
        name: str,
        *,
        owner: str,
        policy_inputs: dict[str, PolicyInputType],
        passes_user: bool = False,
        knowledge: str | None = None,
    ) -> CatalogEntry:
        """Enable a tool and approve its current description. The owner declares which
        argument fields are policy inputs, whether its server is told the verified user,
        and the knowledge source it searches, if any."""
        entry = self._require(name)
        properties = entry.descriptor.input_schema.get("properties", {})
        if not isinstance(properties, dict) or (unknown := set(policy_inputs) - set(properties)):
            raise CatalogError(f"Policy inputs are not tool arguments: {sorted(unknown)}")
        updated = entry.model_copy(
            update={
                "enabled": True,
                "approved_digest": entry.digest,
                "owner": owner,
                "policy_inputs": policy_inputs,
                "passes_user": passes_user,
                "knowledge": knowledge,
            }
        )
        self._entries[name] = updated
        return updated

    def approve_description(self, name: str, *, digest: str, owner: str) -> CatalogEntry:
        entry = self._require(name)
        if entry.owner is not None and owner != entry.owner:
            raise CatalogError(f"Only {entry.owner} can approve changes to {name}")
        if digest != entry.digest:
            raise CatalogError(f"Digest does not match the current description of {name}")
        updated = entry.model_copy(update={"approved_digest": digest})
        self._entries[name] = updated
        return updated

    def disable(self, name: str) -> None:
        self._entries[name] = self._require(name).model_copy(update={"enabled": False})

    def save(self, path: Path) -> None:
        data = CatalogFile(entries=self.entries())
        path.write_text(data.model_dump_json(by_alias=True, indent=2) + "\n", encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> ToolCatalog:
        data = CatalogFile.model_validate_json(path.read_text(encoding="utf-8"))
        return cls(data.entries)
