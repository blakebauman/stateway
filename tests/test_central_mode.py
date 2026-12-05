"""The harness agent loop running against the central service, configured exactly like the
local stack: JWT tokens that bind the intent, a delegated user, and a human approval."""

import asyncio
import os
import shutil
import signal
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import httpx2
import pytest
from pydantic import JsonValue
from stateway_harness import (
    Agent,
    AgentConfig,
    AssistantMessage,
    CentralService,
    RecordedProvider,
    RecordedResponse,
    Recording,
    RunResult,
    Session,
    ToolCall,
    ToolMessage,
)
from stateway_policy import read_decisions
from stateway_service import (
    ConfigurationError,
    ServiceDependencies,
    build_app,
    dependencies,
    load_config,
)
from stateway_skills import build_bundle, load_private_key, load_skill, promote, sign_bundle_digest
from stateway_telemetry import MemoryTraceSink, ToolCallTraced, TraceRecorder

from examples.governed_docs.docs_server import SAMPLE_DOCUMENTS, build_docs_server
from tools.local_service import provision
from tools.local_token import mint

BASE = "http://127.0.0.1:8080"
EXAMPLE_SKILLS = Path(__file__).parents[1] / "examples" / "governed_docs" / "skills"


def _service(
    tmp_path: Path, documents: dict[str, str], *, reloadable: bool = False
) -> ServiceDependencies:
    """The local stack's generated config, with container paths moved into ``tmp_path`` and
    the docs server in process instead of over HTTP."""
    provision(tmp_path)
    config = tmp_path / "config"
    text = (config / "service.toml").read_text(encoding="utf-8")
    text = text.replace("/etc/stateway/", f"{config}/")
    text = text.replace("/var/lib/stateway/", f"{tmp_path}/data/")
    path = config / "service.test.toml"
    path.write_text(text, encoding="utf-8")
    service = dependencies(load_config(path), {}, config_path=path if reloadable else None)
    return replace(service, upstreams={"docs": build_docs_server(documents)})


@asynccontextmanager
async def _running(service: ServiceDependencies) -> AsyncIterator[httpx2.ASGITransport]:
    app = build_app(service)
    async with app.router.lifespan_context(app):
        yield httpx2.ASGITransport(app=app)


def _calls(*items: tuple[str, dict[str, JsonValue]]) -> Recording:
    responses = [
        RecordedResponse(
            message=AssistantMessage(
                tool_calls=(ToolCall(id=f"c{index}", name=name, arguments=args),)
            )
        )
        for index, (name, args) in enumerate(items)
    ]
    responses.append(RecordedResponse(message=AssistantMessage(content="done")))
    return Recording(model="m", responses=tuple(responses))


async def _run(
    transport: httpx2.ASGITransport, token: str, intent: str, recording: Recording
) -> tuple[RunResult, MemoryTraceSink]:
    sink = MemoryTraceSink()
    session = Session(intent=intent)
    async with CentralService(BASE, token=token, session=session, transport=transport) as central:
        agent = Agent(
            RecordedProvider(recording),
            AgentConfig(
                agent_id="docs-assistant",
                agent_version="1.0.0",
                model="m",
                persona="p",
                policy_bundle_digest="central",
            ),
            tools=central.tools,
            guard=central.guard,
            telemetry=TraceRecorder([sink]),
        )
        return await agent.run("help", session), sink


@pytest.mark.asyncio
async def test_the_service_decides_and_the_harness_reports_it(tmp_path: Path) -> None:
    documents = dict(SAMPLE_DOCUMENTS)
    service = await asyncio.to_thread(_service, tmp_path, documents)
    token = mint(tmp_path, intent="answer_question")
    recording = _calls(
        ("read_doc", {"path": "docs/oncall.md"}),
        ("write_doc", {"path": "docs/oncall.md", "content": "changed"}),
        ("load_skill", {"skill": "answer-from-docs"}),
        ("load_skill", {"skill": "deploy-production"}),
        ("delete_doc", {"path": "docs/oncall.md"}),
    )
    async with _running(service) as transport:
        result, sink = await _run(transport, token, "answer_question", recording)
    read, write, skill, unassigned, hidden = result.tool_calls
    assert read.executed and read.verdict.reason_code == "permitted"
    assert not write.executed and write.verdict.reason_code == "out_of_intent"
    assert skill.executed and skill.verdict.reason_code == "permitted"
    assert not unassigned.executed and unassigned.verdict.reason_code == "skill_not_assigned"
    assert not hidden.executed and hidden.verdict.reason_code == "unknown_tool"
    assert documents == SAMPLE_DOCUMENTS, "the denied write never reached the docs server"
    body = (EXAMPLE_SKILLS / "answer-from-docs" / "SKILL.md").read_text(encoding="utf-8")
    served = [m.content for m in result.messages if isinstance(m, ToolMessage)][2]
    assert served.strip() and served.strip() in body, "the skill body came from the bundle"
    recorded = list(read_decisions(tmp_path / "data" / "decisions.jsonl"))
    assert [r.decision.decision_id for r in recorded] == [
        read.verdict.decision_id,
        write.verdict.decision_id,
        skill.verdict.decision_id,
        unassigned.verdict.decision_id,
    ], "the service recorded each call once; the hidden tool never left the harness"
    assert recorded[2].request.inputs == {"skill": "answer-from-docs"}
    traced = [e for e in sink.events if isinstance(e, ToolCallTraced)]
    assert [(e.executed, e.reason_code) for e in traced] == [
        (True, "permitted"),
        (False, "out_of_intent"),
        (True, "permitted"),
        (False, "skill_not_assigned"),
        (False, "unknown_tool"),
    ]


@pytest.mark.asyncio
async def test_a_delegated_write_waits_for_a_human_approval(tmp_path: Path) -> None:
    documents = dict(SAMPLE_DOCUMENTS)
    service = await asyncio.to_thread(_service, tmp_path, documents)
    agent = mint(tmp_path, intent="update_docs", user="dana@example.com")
    approver = {"authorization": f"Bearer {mint(tmp_path, approver=True)}"}
    recording = _calls(("write_doc", {"path": "docs/oncall.md", "content": "Rotates Tuesdays."}))
    async with _running(service) as transport:

        async def approve() -> str:
            async with httpx2.AsyncClient(transport=transport, base_url=BASE) as http:
                for _ in range(200):
                    pending = (await http.get("/v1/approvals", headers=approver)).json()
                    if pending["pending"]:
                        item = pending["pending"][0]
                        assert item["on_behalf_of"] == "dana@example.com"
                        decision = f"/v1/approvals/{item['decision_id']}"
                        body = {"approved": True, "reason": "Reviewed the change"}
                        await http.post(decision, headers=approver, json=body)
                        return str(item["decision_id"])
                    await asyncio.sleep(0.02)
            raise AssertionError("no approval request appeared")

        (result, _), approved = await asyncio.gather(
            _run(transport, agent, "update_docs", recording), approve()
        )
    (write,) = result.tool_calls
    assert write.executed and write.verdict.outcome == "escalate"
    assert write.verdict.decision_id == approved
    assert documents["docs/oncall.md"] == "Rotates Tuesdays."
    (record,) = read_decisions(tmp_path / "data" / "decisions.jsonl")
    assert record.request.on_behalf_of == "dana@example.com"
    assert record.approval is not None and record.approval.approver == "Local approver"


@pytest.mark.asyncio
async def test_the_central_example_runs_the_registry_agent(tmp_path: Path) -> None:
    """examples.governed_docs.central, as `make agent` runs it, with a recorded model."""
    from examples.governed_docs.central import run_central

    service = await asyncio.to_thread(_service, tmp_path, dict(SAMPLE_DOCUMENTS))
    token = mint(tmp_path, intent="answer_question")
    provider = RecordedProvider(_calls(("read_doc", {"path": "docs/oncall.md"})))
    async with _running(service) as transport:
        result = await run_central(
            "How often does on-call rotate?",
            intent="answer_question",
            token=token,
            model="m",
            provider=provider,
            url=BASE,
            transport=transport,
        )
    (read,) = result.tool_calls
    assert read.executed and read.verdict.reason_code == "permitted"
    assert result.final_text == "done"
    system = provider.requests[0].messages[0].content
    assert "documentation assistant" in system, "the persona comes from the registry"


@pytest.mark.asyncio
async def test_served_skills_are_listed_verified_and_pinned(tmp_path: Path) -> None:
    service = await asyncio.to_thread(_service, tmp_path, dict(SAMPLE_DOCUMENTS))
    token = mint(tmp_path, intent="answer_question")
    skill_file = (
        tmp_path
        / "config"
        / "release"
        / "skills-bundle"
        / "skills"
        / "answer-from-docs"
        / "SKILL.md"
    )
    async with _running(service) as transport:
        session = Session(intent="answer_question")
        async with CentralService(BASE, token=token, session=session, transport=transport) as c:
            listed = {d.name: d for d in c.tools.definitions("docs-assistant")}
            skill_file.write_text(skill_file.read_text(encoding="utf-8") + "\nInjected.\n")
            tampered = await c.call("load_skill", {"skill": "answer-from-docs"})
    description = listed["load_skill"].description
    assert "answer-from-docs" in description and "update-docs" in description
    assert tampered.is_error and tampered.content == "Skill unavailable"
    assert str(tmp_path) not in tampered.content, "the host path stays in the operator's log"

    config = tmp_path / "config" / "service.test.toml"
    text = config.read_text(encoding="utf-8")
    pinned = text.split('bundle_digest = "', 2)[2].split('"', 1)[0]
    config.write_text(text.replace(pinned, "sha256:" + "0" * 64), encoding="utf-8")
    with pytest.raises(ConfigurationError, match="Skill bundle"):
        dependencies(load_config(config), {})


def _publish_skills(tmp_path: Path, note: str) -> str:
    """Publish a new signed skills bundle beside the provisioned one, with ``note`` appended to
    answer-from-docs, and point the test config at it. Returns the new bundle's digest."""
    source = tmp_path / "source"
    shutil.copytree(EXAMPLE_SKILLS, source)
    skill_md = source / "answer-from-docs" / "SKILL.md"
    skill_md.write_text(skill_md.read_text(encoding="utf-8") + f"\n{note}\n", encoding="utf-8")
    entries = [
        (skill, promote(skill, "domain", approved_by=("docs-lead",)))
        for skill in (load_skill(source / name) for name in ("answer-from-docs", "update-docs"))
    ]
    root = tmp_path / "config" / "release" / "skills-bundle-2"
    digest = build_bundle(entries, root)
    key = load_private_key(tmp_path / "skills-signing-key.pem")
    sign_bundle_digest(root, digest, key, "local-skills")
    config = tmp_path / "config" / "service.test.toml"
    text = config.read_text(encoding="utf-8")
    old_digest = text.split("[skills]", 1)[1].split('bundle_digest = "', 1)[1].split('"', 1)[0]
    text = text.replace('skills-bundle"', 'skills-bundle-2"').replace(old_digest, digest)
    config.write_text(text, encoding="utf-8")
    return digest


async def _reloaded(transport: httpx2.ASGITransport, previous: object) -> object:
    """Send SIGHUP to this process and wait until /ready reports a new reload result."""
    async with httpx2.AsyncClient(transport=transport, base_url=BASE) as http:
        os.kill(os.getpid(), signal.SIGHUP)
        for _ in range(300):
            await asyncio.sleep(0.01)
            status = (await http.get("/ready")).json()["policy_reload"]
            if status is not previous:
                return status
    raise AssertionError("the reload never finished")


@pytest.mark.asyncio
async def test_sighup_serves_a_new_skills_bundle_without_a_restart(tmp_path: Path) -> None:
    """A new skills bundle used to need a restart, unlike the policy bundle and catalog. A
    bundle that fails verification keeps the current one in service."""
    service = await asyncio.to_thread(_service, tmp_path, dict(SAMPLE_DOCUMENTS), reloadable=True)
    token = mint(tmp_path, intent="answer_question")
    session = Session(intent="answer_question")
    async with _running(service) as transport:
        async with CentralService(BASE, token=token, session=session, transport=transport) as c:
            before = await c.call("load_skill", {"skill": "answer-from-docs"})

            await asyncio.to_thread(_publish_skills, tmp_path, "Revision two.")
            assert await _reloaded(transport, None) is True
            after = await c.call("load_skill", {"skill": "answer-from-docs"})

            config = tmp_path / "config" / "service.test.toml"
            text = await asyncio.to_thread(config.read_text, encoding="utf-8")
            digest = text.split("[skills]", 1)[1].split('bundle_digest = "', 1)[1][:71]
            await asyncio.to_thread(
                config.write_text, text.replace(digest, "sha256:" + "0" * 64), encoding="utf-8"
            )
            assert await _reloaded(transport, True) is False
            kept = await c.call("load_skill", {"skill": "answer-from-docs"})
    assert not before.is_error and "Revision two." not in before.content
    assert not after.is_error and "Revision two." in after.content
    assert not kept.is_error and "Revision two." in kept.content, "a bad bundle changes nothing"
