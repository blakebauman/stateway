"""``stateway init`` and ``stateway dev``: start an app, and run it on this machine.

``stateway dev`` is for development only. It builds the app, writes a local ``service.toml``
with static tokens and hosted runs on, and keeps everything under one directory
(``.stateway/dev`` by default), which should not be committed.
"""

import json
import os
import secrets
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from .authoring import Rebuilt
from .config import RELOADED, load_config
from .identity import hash_token
from .manifest import MANIFEST_NAME, AppManifest, load_manifest
from .release import BuildError, BuiltRelease, build_release
from .workbench import PACKAGED_ASSETS

__all__ = ["DevEnvironment", "init_app", "prepare_dev", "rebuild_dev"]

CALLER = "dev"
APPROVER = "dev-approver"

_MANIFEST = """# A stateway app. `stateway check` validates it; `stateway build` makes a release.
format = "stateway.app.v1"
name = "{name}"
version = "0.1.0"
registry = "registry.toml"
skills_dir = "skills"

[skills.answer]
tier = "domain"
approved_by = ["replace-with-a-reviewer"]
promoted_at = {today}T00:00:00Z

# Each upstream MCP server and the tools to enable from it. Anything else it offers stays
# disabled. The owner approves the server's tools and later changes to their descriptions.
[servers.tools]
owner = "replace-with-an-owner"
tools = ["search"]

# Local addresses for `stateway build` and `stateway dev`. A deployment never reads these.
[dev.servers]
tools = "http://127.0.0.1:9000/mcp"

[dev.models.replace-with-a-model-id]
base_url = "http://127.0.0.1:11434/v1"
allow_plain_http = true
"""

_REGISTRY = """# The policy registry: tools, agents and what each intent allows.
version = "0.1.0"

[[tools]]
name = "search"
# Argument fields policy may see and record. Everything else stays out of the audit log.
inputs = { query = "string" }

[[agents]]
agent_id = "assistant"
version = "0.1.0"
owner = "replace-with-an-owner"
persona = "You are a helpful assistant for this team."
risk_tier = "low"
model = "replace-with-a-model-id"
skills = ["answer"]

[[agents.intents]]
name = "answer_question"
description = "Answer questions. Read-only."
actions = ["search"]
"""

_SKILL = """---
name: answer
description: Answer a question from search results and say which result was used.
metadata:
  version: "0.1.0"
---
# Answer

1. Call `search` with the user's question.
2. Answer in a few sentences and name the result you used.
"""


def init_app(directory: Path, *, today: str) -> list[Path]:
    """Write a starting manifest, registry and skill into ``directory``. Refuses to touch a
    directory that already has a manifest. Returns the files written."""
    if (directory / MANIFEST_NAME).exists():
        raise FileExistsError(f"{directory / MANIFEST_NAME} already exists")
    name = "".join(c if c.isalnum() else "-" for c in directory.resolve().name.lower()).strip("-")
    if not name or not name[0].isalpha():
        name = "app"
    files = {
        directory / MANIFEST_NAME: _MANIFEST.format(name=name[:64], today=today),
        directory / "registry.toml": _REGISTRY,
        directory / "skills" / "answer" / "SKILL.md": _SKILL,
    }
    if existing := sorted(str(path) for path in files if path.exists()):
        raise FileExistsError(f"Won't overwrite: {', '.join(existing)}")
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return list(files)


@dataclass(frozen=True, slots=True)
class DevEnvironment:
    config: Path
    """The generated ``service.toml``."""
    environ: Mapping[str, str]
    """The process environment plus the hashes of the two local tokens."""
    caller_token: Path
    approver_token: Path
    agents: tuple[str, ...]
    port: int
    workbench: bool = False
    """Whether the workbench is served at ``/workbench``."""


def _token(path: Path) -> str:
    """A local bearer token, created on first use with mode 0600 and kept across restarts."""
    if not path.exists():
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(secrets.token_urlsafe(32) + "\n")
    return path.read_text(encoding="utf-8").strip()


def _table(name: str, values: Mapping[str, object]) -> str:
    # JSON strings, numbers and booleans are valid TOML values as written.
    lines = [f"{json.dumps(key)} = {json.dumps(value)}" for key, value in values.items()]
    return "\n".join([f"[{name}]", *lines]) + "\n"


async def prepare_dev(
    manifest_path: Path,
    directory: Path,
    *,
    servers: Mapping[str, str | MCPServer] | None = None,
    environ: Mapping[str, str] | None = None,
    port: int | None = None,
    workbench: Path | None = None,
) -> DevEnvironment:
    """Build the app into ``directory`` and write the local service configuration.

    The local caller ``dev`` may run every agent, sees tool content and reads the audit
    routes; ``dev-approver`` decides approvals. Both use static tokens stored under ``directory``.
    """
    manifest = load_manifest(manifest_path)
    missing = sorted(set(manifest.servers) - set(manifest.dev.servers))
    if missing:
        raise BuildError([f"[dev.servers] has no address for: {', '.join(missing)}"])
    release_dir = _fresh_release_dir(directory)
    built = await build_release(manifest_path, release_dir, servers=servers)
    return _configure(manifest, directory, built, environ, port, workbench)


async def rebuild_dev(
    manifest_path: Path,
    directory: Path,
    *,
    servers: Mapping[str, str | MCPServer] | None = None,
    environ: Mapping[str, str] | None = None,
    port: int | None = None,
    workbench: Path | None = None,
    update_lock: bool = False,
) -> Rebuilt:
    """Build the app again while ``stateway dev`` runs, and point its ``service.toml`` at
    the new release. The caller then reloads the service. A build that fails raises
    :class:`BuildError` and leaves the release being served untouched."""
    release_dir, staged = directory / "release", directory / "release.next"
    shutil.rmtree(staged, ignore_errors=True)
    try:
        built = await build_release(manifest_path, staged, servers=servers, update_lock=update_lock)
        manifest = load_manifest(manifest_path)
        if missing := sorted(set(manifest.servers) - set(manifest.dev.servers)):
            raise BuildError([f"[dev.servers] has no address for: {', '.join(missing)}"])
    except BaseException:
        shutil.rmtree(staged, ignore_errors=True)
        raise
    before = load_config(directory / "service.toml")
    # The service holds the loaded release in memory, so the directory can be swapped.
    shutil.rmtree(release_dir, ignore_errors=True)
    staged.rename(release_dir)
    local = _configure(
        manifest, directory, replace(built, directory=release_dir), environ, port, workbench
    )
    after = load_config(local.config)
    changed = sorted(
        name
        for name in type(after).model_fields
        if name not in RELOADED and getattr(before, name) != getattr(after, name)
    )
    return Rebuilt(built.digest, tuple(changed))


def _fresh_release_dir(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    release_dir = directory / "release"
    # The release directory is rebuilt on every start; nothing else under ``directory`` is.
    shutil.rmtree(release_dir, ignore_errors=True)
    return release_dir


def _configure(
    manifest: AppManifest,
    directory: Path,
    built: BuiltRelease,
    environ: Mapping[str, str] | None,
    port: int | None,
    workbench: Path | None,
) -> DevEnvironment:
    release_dir = built.directory
    if workbench is None and (PACKAGED_ASSETS / "index.html").is_file():
        workbench = PACKAGED_ASSETS
    agents = tuple(sorted(built.release.allowlists))
    (directory / "data").mkdir(exist_ok=True)
    chosen_port = port or manifest.dev.port
    parts = [
        "# Generated by `stateway dev` for local use. Don't deploy or commit it.\n"
        f"release = {json.dumps(str(release_dir.resolve()))}\n"
        f"release_digest = {json.dumps(built.digest)}\n"
        f'tenant_id = "local"\n'
        f'decision_log = "data/decisions.jsonl"\n'
        f'trace_log = "data/trace.jsonl"\n'
        f'approvals_db = "data/approvals.db"\n'
        f"viewers = [{json.dumps(CALLER)}]\n"
        f"port = {chosen_port}\n",
        _table("servers", manifest.dev.servers),
        _table("approvers", {APPROVER: "Local approver"}),
        "[runs]\n",
        _table(f"callers.{json.dumps(CALLER)}", {"agents": list(agents), "tool_content": True}),
    ]
    for model, endpoint in manifest.dev.models.items():
        parts.append(_table(f"models.{json.dumps(model)}", endpoint.model_dump(exclude_none=True)))
    if workbench is not None:
        parts.append(_table("workbench", {"assets": str(workbench.resolve())}))
    parts.append('[auth]\nmode = "static"\n')
    config = directory / "service.toml"
    config.write_text("\n".join(parts), encoding="utf-8")
    caller_token, approver_token = directory / "token", directory / "approver-token"
    hashes = (
        f"{hash_token(_token(caller_token))}={CALLER},"
        f"{hash_token(_token(approver_token))}={APPROVER}"
    )
    env = dict(os.environ if environ is None else environ)
    env["STATEWAY_SERVICE_TOKEN_HASHES"] = hashes
    return DevEnvironment(
        config, env, caller_token, approver_token, agents, chosen_port, workbench is not None
    )
