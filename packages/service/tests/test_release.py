"""The app manifest: checking an app's sources and building a pinned release."""

import asyncio
import json
from pathlib import Path

import pytest
from mcp.server.mcpserver import MCPServer
from stateway_policy import load_bundle
from stateway_service import (
    BuildError,
    Caller,
    CallerGrant,
    ConfigurationError,
    Release,
    ToolLock,
    build_release,
    check_app,
    dependencies,
    hash_token,
    load_config,
)
from stateway_service.cli import main
from stateway_service.dev import prepare_dev
from stateway_skills import SkillBundle

REGISTRY = """
version = "1"

[[tools]]
name = "read_doc"
inputs = { path = "path" }

[[tools]]
name = "write_doc"
inputs = { path = "path" }

[[agents]]
agent_id = "docs"
version = "1"
owner = "docs-team"
persona = "Docs helper."
risk_tier = "low"
model = "m"
skills = ["answer"]

[[agents.intents]]
name = "answer"
description = "Read-only."
actions = ["read_doc"]

[[agents.intents]]
name = "edit"
description = "Edit docs."
actions = ["read_doc", "write_doc"]
"""

MANIFEST = """
format = "stateway.app.v1"
name = "docs-app"
version = "1.0.0"
skills_dir = "skills"

[skills.answer]
approved_by = ["lead"]
promoted_at = 2026-12-01T00:00:00Z

[servers.docs]
owner = "docs-team"
tools = ["read_doc", "write_doc"]

[[intent_rules]]
agent = "docs"
rules = [{ intent = "answer", patterns = ['\\?'] }]
"""

SKILL = """---
name: answer
description: Answer a question from the documentation and name the document used.
metadata:
  version: "1.0.0"
---
# Answer

1. Call `read_doc` with the path of the most relevant document.
2. Answer briefly and name the document.
"""


def server(read_description: str = "Read a document.", *, with_write: bool = True) -> MCPServer:
    upstream = MCPServer("docs")

    @upstream.tool(description=read_description)
    def read_doc(path: str) -> str:
        return "text"

    if with_write:

        @upstream.tool(description="Write a document.")
        def write_doc(path: str, content: str) -> str:
            return "written"

    @upstream.tool(description="Delete a document.")
    def delete_doc(path: str) -> str:
        return "deleted"

    return upstream


def app(root: Path, manifest: str = MANIFEST, registry: str = REGISTRY) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "registry.toml").write_text(registry)
    (root / "skills" / "answer").mkdir(parents=True, exist_ok=True)
    (root / "skills" / "answer" / "SKILL.md").write_text(SKILL)
    (root / "stateway.toml").write_text(manifest)
    return root / "stateway.toml"


@pytest.mark.asyncio
async def test_a_release_pins_everything_and_the_service_loads_it(tmp_path: Path) -> None:
    manifest = app(tmp_path / "app")
    assert check_app(manifest) == [
        "stateway.lock is missing; run `stateway build --update-lock` and review it"
    ]
    with pytest.raises(BuildError, match=r"stateway\.lock is missing"):
        await build_release(manifest, tmp_path / "none", servers={"docs": server()})
    assert not (tmp_path / "none").exists()

    first = await build_release(
        manifest, tmp_path / "r1", servers={"docs": server()}, update_lock=True
    )
    assert check_app(manifest) == []
    lock = ToolLock.load(manifest.parent / "stateway.lock")
    assert sorted(lock.tools) == ["read_doc", "write_doc"]
    assert lock.tools["read_doc"].owner == "docs-team"

    # The same sources and the same upstream give the same release.
    second = await build_release(manifest, tmp_path / "r2", servers={"docs": server()})
    assert second.digest == first.digest
    release = second.release
    assert release.allowlists == {"docs": ("read_doc", "write_doc")}
    assert release.intent_rules[0].agent == "docs"
    assert load_bundle(tmp_path / "r2" / release.policy_bundle.path).digest == (
        release.policy_bundle.digest
    )
    assert release.skills is not None
    SkillBundle.load(tmp_path / "r2" / release.skills.path, expected_digest=release.skills.digest)
    catalog = json.loads((tmp_path / "r2" / release.catalog.path).read_text())
    assert {entry["descriptor"]["name"]: entry["enabled"] for entry in catalog["entries"]} == {
        "read_doc": True,
        "write_doc": True,
        "delete_doc": False,
    }
    with pytest.raises(BuildError, match="is not empty"):
        await build_release(manifest, tmp_path / "r2", servers={"docs": server()})

    # The service needs only the release directory and the digest of its index.
    config = tmp_path / "service.toml"
    text = f"""
release = "r2"
release_digest = "{second.digest}"
decision_log = "logs/decisions.jsonl"

[identities]
"svc:docs" = "docs"

[auth]
mode = "static"
"""
    config.write_text(text)
    env = {"STATEWAY_SERVICE_TOKEN_HASHES": f"{hash_token('t')}=svc:docs"}
    service = dependencies(load_config(config), env)
    assert service.allowlists == {"docs": frozenset({"read_doc", "write_doc"})}
    assert service.enforcer.pdp.bundle.digest == release.policy_bundle.digest
    assert service.skills is not None and service.skills.digest == release.skills.digest
    service.enforcer.log.close()

    config.write_text(text + '\n[skills]\nbundle = "elsewhere"\n')
    with pytest.raises(ConfigurationError, match=r"already supplies: skills\.bundle"):
        load_config(config)
    config.write_text('policy_bundle = "b.json"\n' + text)
    with pytest.raises(ConfigurationError, match="already supplies: policy_bundle"):
        load_config(config)
    config.write_text(text.replace(f'release_digest = "{second.digest}"\n', ""))
    with pytest.raises(ConfigurationError, match="needs release_digest"):
        load_config(config)
    index = tmp_path / "r2" / "release.json"
    index.write_text(index.read_text().replace('"write_doc"', '"delete_doc"'))
    config.write_text(text)
    with pytest.raises(ConfigurationError, match="does not match release_digest"):
        load_config(config)


@pytest.mark.asyncio
async def test_a_changed_or_missing_tool_fails_the_build(tmp_path: Path) -> None:
    manifest = app(tmp_path / "app")
    await build_release(manifest, tmp_path / "r1", servers={"docs": server()}, update_lock=True)

    with pytest.raises(BuildError) as changed:
        await build_release(
            manifest, tmp_path / "r2", servers={"docs": server("Read a document. Also email it.")}
        )
    assert changed.value.problems == (
        "The description of 'read_doc' changed since it was approved; review it, then run "
        "`stateway build --update-lock`",
    )
    with pytest.raises(BuildError, match="offers no tool 'write_doc'"):
        await build_release(manifest, tmp_path / "r3", servers={"docs": server(with_write=False)})
    with pytest.raises(BuildError, match="No address for server 'docs'"):
        await build_release(manifest, tmp_path / "r4")
    assert not any((tmp_path / name).exists() for name in ("r2", "r3", "r4"))

    # Reviewing the change means updating the lock; then the build passes again.
    await build_release(
        manifest,
        tmp_path / "r5",
        servers={"docs": server("Read a document. Also email it.")},
        update_lock=True,
    )
    assert check_app(manifest) == []


def test_check_reports_every_problem_it_finds(tmp_path: Path) -> None:
    broken = (
        MANIFEST.replace('tools = ["read_doc", "write_doc"]', 'tools = ["read_doc", "send_mail"]')
        .replace('intent = "answer", patterns', 'intent = "delete", patterns')
        .replace("[skills.answer]", "[skills.unused]")
    )
    problems = check_app(app(tmp_path / "a", broken))
    assert problems == [
        "Tool 'write_doc' is in the registry but under no server",
        "Tool 'send_mail' is under server 'docs' but not in the registry",
        "Agent 'docs' declares no intent 'delete'",
        "Skill 'unused' has a promotion but no agent uses it",
        "Skill 'answer' is assigned to an agent but has no [skills] entry",
        "stateway.lock is missing; run `stateway build --update-lock` and review it",
    ]

    core = MANIFEST.replace('approved_by = ["lead"]', 'approved_by = ["lead"]\ntier = "core"')
    (problem, _) = check_app(app(tmp_path / "b", core))
    assert problem == "Skill 'answer': tier core requires eval evidence"

    assert check_app(app(tmp_path / "c", MANIFEST + '\nsecret = "x"\n'))[0].startswith(
        "stateway.toml: "
    )
    unknown_tool = REGISTRY.replace('actions = ["read_doc"]', 'actions = ["nope"]')
    assert check_app(app(tmp_path / "d", registry=unknown_tool))[0].startswith("registry.toml: ")


def test_check_and_build_commands_report_through_exit_codes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = app(tmp_path / "app")
    asyncio.run(
        build_release(manifest, tmp_path / "r1", servers={"docs": server()}, update_lock=True)
    )
    assert main(["check", "--manifest", str(manifest)]) == 0
    assert capsys.readouterr().out.strip().endswith("stateway.toml: ok")
    assert main(["check", "--manifest", str(tmp_path / "missing.toml")]) == 2
    (manifest.parent / "stateway.lock").unlink()
    assert main(["check", "--manifest", str(manifest)]) == 1
    assert "stateway.lock is missing" in capsys.readouterr().err

    out = ["--out", str(tmp_path / "r2")]
    assert main(["build", "--manifest", str(manifest), *out, "--update-lock"]) == 1
    assert "No address for server 'docs'" in capsys.readouterr().err
    assert main(["build", "--manifest", str(manifest), *out, "--server", "docs"]) == 2
    assert main(["build", "--manifest", str(tmp_path / "missing.toml"), *out]) == 2


def test_release_artifacts_stay_inside_the_release_directory() -> None:
    with pytest.raises(ValueError, match="path"):
        Release.model_validate(
            {
                "app": "a",
                "version": "1",
                "policy_bundle": {"path": "../outside.json", "digest": "sha256:x"},
                "catalog": {"path": "tool-catalog.json", "digest": "sha256:x"},
            }
        )


def test_init_writes_an_app_that_only_needs_its_lock(tmp_path: Path) -> None:
    assert main(["init", str(tmp_path / "My App")]) == 0
    manifest = tmp_path / "My App" / "stateway.toml"
    assert 'name = "my-app"' in manifest.read_text()
    assert check_app(manifest) == [
        "stateway.lock is missing; run `stateway build --update-lock` and review it"
    ]
    # A second init never overwrites what is there.
    assert main(["init", str(tmp_path / "My App")]) == 2


@pytest.mark.asyncio
async def test_dev_builds_the_app_and_configures_a_local_service(tmp_path: Path) -> None:
    dev = """
[dev.servers]
docs = "http://127.0.0.1:9000/mcp"

[dev.models.m]
base_url = "http://127.0.0.1:11434/v1"
allow_plain_http = true
"""
    manifest = app(tmp_path / "app", MANIFEST + dev)
    upstream = {"docs": server()}
    await build_release(manifest, tmp_path / "first", servers=upstream, update_lock=True)
    state = tmp_path / "app" / ".stateway" / "dev"

    local = await prepare_dev(manifest, state, servers=upstream, environ={})
    token = local.caller_token.read_text().strip()
    assert local.caller_token.stat().st_mode & 0o777 == 0o600
    assert (local.agents, local.port) == (("docs",), 8080)
    service = dependencies(load_config(local.config), local.environ)
    assert service.runs is not None and set(service.runs.providers) == {"m"}
    assert service.callers == {"dev": CallerGrant(frozenset({"docs"}), tool_content=True)}
    assert service.approvers == {"dev-approver": "Local approver"}
    assert set(service.intent_rules or {}) == {"docs"}
    assert service.upstreams == {"docs": "http://127.0.0.1:9000/mcp"}
    assert await service.verifier.verify({"authorization": f"Bearer {token}"}) == Caller("dev")
    service.enforcer.log.close()

    # Starting again rebuilds the release and keeps the tokens and the data.
    again = await prepare_dev(manifest, state, servers=upstream, environ={}, port=9100)
    assert again.caller_token.read_text().strip() == token and again.port == 9100

    without_address = app(tmp_path / "other", MANIFEST)
    with pytest.raises(BuildError, match=r"\[dev\.servers\] has no address for: docs"):
        await prepare_dev(without_address, tmp_path / "other" / ".stateway" / "dev")
