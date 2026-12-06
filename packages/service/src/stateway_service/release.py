"""Check an app's sources and build them into a pinned release (ADR-0010)."""

import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError
from stateway_evals import EvalCases
from stateway_gateway import (
    CatalogError,
    McpClientConnection,
    ToolCatalog,
    ToolDescriptor,
    descriptor_digest,
)
from stateway_policy import RegistrySnapshot, compile_bundle, load_registry, save_bundle
from stateway_skills import (
    EvalEvidence,
    PromotionError,
    PromotionRecord,
    Skill,
    SkillError,
    build_bundle,
    load_skill,
    promote,
)

from .manifest import (
    LOCK_NAME,
    RELEASE_NAME,
    AppManifest,
    Artifact,
    LockedTool,
    Release,
    ToolLock,
    file_digest,
    load_manifest,
)

__all__ = [
    "BuildError",
    "BuiltRelease",
    "OfferedTool",
    "ToolReport",
    "build_release",
    "check_app",
    "offered_tools",
]

POLICY_BUNDLE = "policy-bundle.json"
CATALOG = "tool-catalog.json"
SKILLS_BUNDLE = "skills-bundle"


class BuildError(Exception):
    """The app can't be built. ``problems`` lists every reason found."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = tuple(problems)


@dataclass(frozen=True, slots=True)
class BuiltRelease:
    directory: Path
    release: Release
    digest: str
    """SHA-256 of ``release.json``: what ``release_digest`` in ``service.toml`` pins."""


@dataclass(frozen=True, slots=True)
class _Sources:
    manifest: AppManifest
    registry: RegistrySnapshot
    skills: tuple[tuple[Skill, PromotionRecord], ...]


def _problem(error: Exception) -> str:
    if isinstance(error, ValidationError):
        return "; ".join(
            f"{'.'.join(str(part) for part in e['loc']) or 'file'}: {e['msg']}"
            for e in error.errors()
        )
    return str(error)


def _load(manifest_path: Path) -> tuple[_Sources | None, list[str]]:
    """Everything that can be checked without the network."""
    root = manifest_path.parent
    try:
        manifest = load_manifest(manifest_path)
    except (OSError, ValueError) as error:
        return None, [f"{manifest_path.name}: {_problem(error)}"]
    try:
        registry = load_registry(root / manifest.registry)
    except (OSError, ValueError) as error:
        return None, [f"{manifest.registry}: {_problem(error)}"]
    problems: list[str] = []

    declared = {tool.name for tool in registry.tools}
    enabled = manifest.tool_servers()
    for tool in sorted(declared - set(enabled)):
        problems.append(f"Tool {tool!r} is in the registry but under no server")
    for tool in sorted(set(enabled) - declared):
        problems.append(f"Tool {tool!r} is under server {enabled[tool]!r} but not in the registry")

    agents = {agent.agent_id: agent for agent in registry.agents}
    for entry in manifest.intent_rules:
        agent = agents.get(entry.agent)
        if agent is None:
            problems.append(f"intent_rules names unregistered agent {entry.agent!r}")
            continue
        intents = {intent.name for intent in agent.intents}
        for rule in entry.rules:
            if rule.intent not in intents:
                problems.append(f"Agent {entry.agent!r} declares no intent {rule.intent!r}")

    needed = sorted({skill for agent in registry.agents for skill in agent.skills})
    for name in sorted(set(manifest.skills) - set(needed)):
        problems.append(f"Skill {name!r} has a promotion but no agent uses it")
    skills: list[tuple[Skill, PromotionRecord]] = []
    for name in needed:
        promotion = manifest.skills.get(name)
        if promotion is None or manifest.skills_dir is None:
            problems.append(f"Skill {name!r} is assigned to an agent but has no [skills] entry")
            continue
        try:
            skill = load_skill(root / manifest.skills_dir / name)
            evidence = (
                EvalEvidence.model_validate_json(
                    (root / promotion.evidence).read_text(encoding="utf-8")
                )
                if promotion.evidence is not None
                else None
            )
            record = promote(
                skill, promotion.tier, approved_by=promotion.approved_by, evidence=evidence
            )
        except (SkillError, PromotionError, OSError, ValueError) as error:
            problems.append(f"Skill {name!r}: {_problem(error)}")
            continue
        skills.append((skill, record.model_copy(update={"promoted_at": promotion.promoted_at})))

    try:
        compile_bundle(registry)
    except ValueError as error:
        problems.append(f"{manifest.registry}: {_problem(error)}")
    if manifest.evals is not None:
        problems += _eval_problems(root / manifest.evals, manifest.evals, registry)
    return _Sources(manifest, registry, tuple(skills)), problems


def _eval_problems(path: Path, name: Path, registry: RegistrySnapshot) -> list[str]:
    """Cases must name agents, intents and skills the registry has."""
    try:
        cases = EvalCases.load(path).cases
    except (OSError, ValueError) as error:
        return [f"{name}: {_problem(error)}"]
    problems: list[str] = []
    for case in cases:
        agent = registry.agent(case.agent)
        if agent is None:
            problems.append(f"{name}: case {case.id!r} names unregistered agent {case.agent!r}")
            continue
        if case.intent not in {intent.name for intent in agent.intents}:
            problems.append(
                f"{name}: case {case.id!r} names intent {case.intent!r}, "
                f"which agent {case.agent!r} doesn't declare"
            )
        if case.skill is not None and case.skill not in agent.skills:
            problems.append(
                f"{name}: case {case.id!r} measures skill {case.skill!r}, "
                f"which agent {case.agent!r} doesn't use"
            )
    return problems


def _lock_problems(manifest: AppManifest, lock_path: Path) -> list[str]:
    if not lock_path.exists():
        return [f"{LOCK_NAME} is missing; run `stateway build --update-lock` and review it"]
    try:
        lock = ToolLock.load(lock_path)
    except (OSError, ValueError) as error:
        return [f"{LOCK_NAME}: {_problem(error)}"]
    problems: list[str] = []
    enabled = manifest.tool_servers()
    for tool in sorted(set(enabled) - set(lock.tools)):
        problems.append(f"Tool {tool!r} has no approved description in {LOCK_NAME}")
    for tool in sorted(set(lock.tools) - set(enabled)):
        problems.append(f"{LOCK_NAME} approves {tool!r}, which the manifest doesn't enable")
    for tool, locked in sorted(lock.tools.items()):
        server = enabled.get(tool)
        if server is None:
            continue
        if locked.server != server or locked.owner != manifest.servers[server].owner:
            problems.append(f"{LOCK_NAME} has a different server or owner for {tool!r}")
    return problems


def check_app(manifest_path: Path) -> list[str]:
    """Validate the manifest, registry, skills and lock without the network. Returns the
    problems found; an empty list means the app is ready to build."""
    sources, problems = _load(manifest_path)
    if sources is not None:
        problems += _lock_problems(sources.manifest, manifest_path.parent / LOCK_NAME)
    return problems


async def _discover(
    manifest: AppManifest, servers: Mapping[str, str | MCPServer]
) -> tuple[dict[str, list[ToolDescriptor]], list[str]]:
    offered: dict[str, list[ToolDescriptor]] = {}
    problems: list[str] = []
    for name in manifest.servers:
        target = servers.get(name)
        if target is None:
            problems.append(f"No address for server {name!r}; pass --server {name}=URL")
            continue
        try:
            async with McpClientConnection(target) as connection:
                offered[name] = await connection.list_tools()
        except Exception as error:
            problems.append(f"Server {name!r} could not be reached ({type(error).__name__})")
    return offered, problems


@dataclass(frozen=True, slots=True)
class OfferedTool:
    """A tool a server offers now, and where it stands against the manifest and the lock."""

    server: str
    descriptor: ToolDescriptor
    digest: str
    state: Literal["approved", "changed", "unapproved", "available"]
    """``approved``: enabled, and the lock approves this description. ``changed``: enabled,
    but the lock approves a different description, server or owner. ``unapproved``: enabled,
    with no entry in the lock. ``available``: offered, but the manifest doesn't enable it."""


@dataclass(frozen=True, slots=True)
class ToolReport:
    tools: tuple[OfferedTool, ...]
    missing: tuple[tuple[str, str], ...]
    """Each (server, tool) the manifest enables that its server doesn't offer."""
    problems: tuple[str, ...]
    """Servers that couldn't be asked, and a lock that couldn't be read."""


async def offered_tools(
    manifest_path: Path, *, servers: Mapping[str, str | MCPServer] | None = None
) -> ToolReport:
    """Ask each server what it offers and compare it with the manifest and the lock. Reads
    only; approving a description is a build with ``update_lock``. Raises :class:`BuildError`
    when the manifest itself doesn't load."""
    try:
        manifest = load_manifest(manifest_path)
    except (OSError, ValueError) as error:
        raise BuildError([f"{manifest_path.name}: {_problem(error)}"]) from None
    offered, problems = await _discover(manifest, {**manifest.dev.servers, **(servers or {})})
    locked: dict[str, LockedTool] = {}
    lock_path = manifest_path.parent / LOCK_NAME
    if lock_path.exists():
        try:
            locked = dict(ToolLock.load(lock_path).tools)
        except (OSError, ValueError) as error:
            problems.append(f"{LOCK_NAME}: {_problem(error)}")
    tools: list[OfferedTool] = []
    missing: list[tuple[str, str]] = []
    for server, spec in manifest.servers.items():
        if server not in offered:
            continue
        names = {descriptor.name for descriptor in offered[server]}
        missing += [(server, tool) for tool in spec.tools if tool not in names]
        for descriptor in sorted(offered[server], key=lambda item: item.name):
            digest = descriptor_digest(descriptor)
            approval = locked.get(descriptor.name)
            state: Literal["approved", "changed", "unapproved", "available"]
            if descriptor.name not in spec.tools:
                state = "available"
            elif approval is None:
                state = "unapproved"
            elif approval == LockedTool(server=server, owner=spec.owner, digest=digest):
                state = "approved"
            else:
                state = "changed"
            tools.append(OfferedTool(server, descriptor, digest, state))
    return ToolReport(tuple(tools), tuple(missing), tuple(problems))


async def build_release(
    manifest_path: Path,
    out: Path,
    *,
    servers: Mapping[str, str | MCPServer] | None = None,
    update_lock: bool = False,
) -> BuiltRelease:
    """Build the app into ``out``, which must be empty or absent.

    Connects to each upstream server and compares every enabled tool's description with the
    lock. A tool that is missing or whose description changed fails the build, so a release
    never quietly lacks a tool. With ``update_lock``, the lock is rewritten from what the
    servers offer now, for review, and the build continues.
    """
    sources, problems = _load(manifest_path)
    if sources is None or problems:
        raise BuildError(problems)
    manifest = sources.manifest
    lock_path = manifest_path.parent / LOCK_NAME
    if not update_lock and (problems := _lock_problems(manifest, lock_path)):
        raise BuildError(problems)
    addresses = {**manifest.dev.servers, **(servers or {})}
    offered, problems = await _discover(manifest, addresses)
    if problems:
        raise BuildError(problems)
    return _assemble(sources, lock_path, offered, out, update_lock=update_lock)


def _assemble(
    sources: _Sources,
    lock_path: Path,
    offered: Mapping[str, list[ToolDescriptor]],
    out: Path,
    *,
    update_lock: bool,
) -> BuiltRelease:
    manifest, registry = sources.manifest, sources.registry
    problems: list[str] = []
    catalog = ToolCatalog()
    current: dict[str, LockedTool] = {}
    for server, descriptors in offered.items():
        try:
            catalog.discover(server, descriptors)
        except CatalogError as error:
            raise BuildError([str(error)]) from None
        by_name = {descriptor.name: descriptor for descriptor in descriptors}
        for tool in manifest.servers[server].tools:
            descriptor = by_name.get(tool)
            if descriptor is None:
                problems.append(f"Server {server!r} offers no tool {tool!r}")
                continue
            current[tool] = LockedTool(
                server=server,
                owner=manifest.servers[server].owner,
                digest=descriptor_digest(descriptor),
            )
    if problems:
        raise BuildError(problems)
    if update_lock:
        ToolLock(tools=current).save(lock_path)
    else:
        lock = ToolLock.load(lock_path)
        changed = sorted(tool for tool, now in current.items() if lock.tools[tool] != now)
        if changed:
            raise BuildError(
                [
                    f"The description of {tool!r} changed since it was approved; review it, "
                    "then run `stateway build --update-lock`"
                    for tool in changed
                ]
            )
    inputs = {tool.name: dict(tool.inputs) for tool in registry.tools}
    try:
        searches = {spec.tool: name for name, spec in manifest.knowledge.items()}
        for tool, locked in current.items():
            catalog.enable(
                tool,
                owner=locked.owner,
                policy_inputs=inputs[tool],
                passes_user=manifest.servers[locked.server].passes_user,
                knowledge=searches.get(tool),
            )
    except CatalogError as error:
        raise BuildError([str(error)]) from None

    if out.exists() and any(out.iterdir()):
        raise BuildError([f"{out} is not empty"])
    out.mkdir(parents=True, exist_ok=True)
    bundle = compile_bundle(registry)
    save_bundle(bundle, out / POLICY_BUNDLE)
    catalog.save(out / CATALOG)
    skills: Artifact | None = None
    if sources.skills:
        try:
            digest = build_bundle(list(sources.skills), out / SKILLS_BUNDLE)
        except SkillError as error:
            shutil.rmtree(out, ignore_errors=True)
            raise BuildError([str(error)]) from None
        skills = Artifact(path=SKILLS_BUNDLE, digest=digest)
    release = Release(
        app=manifest.name,
        version=manifest.version,
        policy_bundle=Artifact(path=POLICY_BUNDLE, digest=bundle.digest),
        catalog=Artifact(path=CATALOG, digest=file_digest(out / CATALOG)),
        skills=skills,
        allowlists={
            agent.agent_id: tuple(
                sorted({action for intent in agent.intents for action in intent.actions})
            )
            for agent in registry.agents
        },
        intent_rules=manifest.intent_rules,
    )
    index = out / RELEASE_NAME
    index.write_text(release.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return BuiltRelease(out, release, file_digest(index))
