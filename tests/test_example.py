"""The offline end-to-end example: an out-of-intent write is denied and the trace shows why."""

from pathlib import Path

import pytest
from stateway_policy import (
    Intent,
    PolicyDecisionPoint,
    compile_bundle,
    load_registry,
    read_decisions,
    replay,
)
from stateway_service import build_release, check_app
from stateway_telemetry import RunStarted, ToolCallTraced, read_jsonl

from examples.governed_docs.docs_server import build_docs_server
from examples.governed_docs.run import DOCUMENTS, HERE, PROMPT, choose_intent, run_example


@pytest.mark.asyncio
async def test_out_of_intent_write_is_denied_with_reasons(tmp_path: Path) -> None:
    run = await run_example(tmp_path / "out")
    assert run.result.end_reason == "completed"
    assert run.documents == DOCUMENTS  # the write never reached the MCP server

    outcomes = [(r.request.tool, r.final_outcome, r.decision.reason_code) for r in run.decisions]
    assert outcomes == [
        ("load_skill", "allow", "permitted"),
        ("read_doc", "allow", "permitted"),
        ("write_doc", "deny", "out_of_intent"),
    ]
    denied = run.decisions[2].decision
    assert "outside intent 'answer_question'" in denied.reasons[0]

    trace_text = (run.output / "trace.jsonl").read_text()
    calls = [e for e in read_jsonl(run.output / "trace.jsonl") if isinstance(e, ToolCallTraced)]
    write = calls[-1]
    assert (write.tool, write.executed, write.reason_code) == ("write_doc", False, "out_of_intent")
    assert write.decision_id == denied.decision_id
    assert (write.skill, write.skill_version) == ("answer-from-docs", "1.0.0")
    for content in (PROMPT, DOCUMENTS["docs/onboarding.md"], "New hires request access"):
        assert content not in trace_text


@pytest.mark.asyncio
async def test_update_intent_escalates_and_the_default_approver_denies(tmp_path: Path) -> None:
    run = await run_example(tmp_path / "out", intent="update_docs")
    write = run.decisions[-1]
    assert write.decision.outcome == "escalate" and write.final_outcome == "deny"
    assert write.approval is not None and write.approval.reason == "No approver is configured"
    assert run.documents == DOCUMENTS


@pytest.mark.asyncio
async def test_replay_shows_what_a_candidate_policy_would_change(tmp_path: Path) -> None:
    run = await run_example(tmp_path / "out")
    registry = load_registry(HERE / "registry.toml")
    agent = registry.agents[0]
    widened = Intent(
        name="answer_question",
        description="Answer and fix docs.",
        actions=("list_docs", "read_doc", "write_doc"),
    )
    candidate = registry.model_copy(
        update={
            "version": "candidate",
            "agents": (agent.model_copy(update={"intents": (widened, *agent.intents[1:])}),),
        }
    )
    report = replay(
        read_decisions(run.output / "decisions.jsonl"),
        PolicyDecisionPoint(compile_bundle(candidate)),
    )
    assert report.total == 3 and report.newly_allowed == 1
    assert report.changes[0].tool == "write_doc"


@pytest.mark.asyncio
async def test_mixed_request_escalates_intent_selection_without_recording_it(
    tmp_path: Path,
) -> None:
    opening = await choose_intent(PROMPT, tmp_path)
    assert opening.selection.outcome == "escalate" and opening.session is None
    clear = await choose_intent("How do new hires get repository access?", tmp_path)
    assert clear.session is not None and clear.session.intent == "answer_question"
    trace = (tmp_path / "trace.jsonl").read_text()
    assert '"outcome":"escalate"' in trace and PROMPT not in trace and "new hires" not in trace


@pytest.mark.asyncio
async def test_skills_are_signed_and_the_trace_names_the_signing_key(tmp_path: Path) -> None:
    run = await run_example(tmp_path / "out")
    started = next(e for e in read_jsonl(run.output / "trace.jsonl") if isinstance(e, RunStarted))
    assert started.skill_bundle_key_id == "docs-team-skills"
    assert (run.output / "skills-bundle" / "bundle-signature.json").is_file()


@pytest.mark.asyncio
async def test_update_intent_needs_a_delegated_user(tmp_path: Path) -> None:
    run = await run_example(tmp_path / "out", intent="update_docs", on_behalf_of=None)
    write = run.decisions[-1]
    assert write.request.tool == "write_doc" and write.final_outcome == "deny"
    assert write.decision.policy_ids == ("agent:docs-assistant/intent:update_docs/delegation",)
    assert run.documents == DOCUMENTS


@pytest.mark.asyncio
async def test_the_example_app_builds_against_its_committed_tool_lock(tmp_path: Path) -> None:
    manifest = HERE / "stateway.toml"
    assert check_app(manifest) == []
    built = await build_release(
        manifest, tmp_path / "release", servers={"docs": build_docs_server(dict(DOCUMENTS))}
    )
    assert built.release.allowlists == {"docs-assistant": ("list_docs", "read_doc", "write_doc")}
    assert built.release.skills is not None
