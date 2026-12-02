"""Policy compilation, decisions, audit log integrity, replay and approvals."""

import asyncio
import json
import os
import threading
from datetime import UTC, datetime
from pathlib import Path

import cedarpy
import jsonschema
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError
from stateway_policy import (
    AgentRecord,
    AllowedPrefixes,
    ApprovalOutcome,
    ApprovalRequest,
    CedarEngine,
    DecisionLog,
    DecisionLogError,
    DecisionRequest,
    Delegation,
    DeniedPatterns,
    Enforcer,
    EngineRequest,
    EngineResult,
    Intent,
    MaxValue,
    MinValue,
    OrgPolicy,
    PolicyBundle,
    PolicyDecisionPoint,
    PolicyRegistryError,
    RegistrySnapshot,
    Revocations,
    StaticApprover,
    ToolPolicySpec,
    compile_bundle,
    load_bundle,
    read_decisions,
    replay,
    request_approval,
    save_bundle,
    verify_decision_log,
)
from stateway_policy.cedar import _parsed

FIXTURES = Path(__file__).parent / "fixtures"
DOCS = Path(__file__).parents[1] / "docs"


def snapshot(**changes: object) -> RegistrySnapshot:
    base: dict[str, object] = {
        "version": "1",
        "tools": (
            ToolPolicySpec(name="read_doc", inputs={"path": "string"}),
            ToolPolicySpec(name="write_doc", inputs={"path": "string"}),
            ToolPolicySpec(name="refund", inputs={"amount": "long"}),
        ),
        "org": OrgPolicy(
            constraints=(DeniedPatterns(name="no-secrets", input="path", patterns=("*.env*",)),)
        ),
        "agents": (
            AgentRecord(
                agent_id="docs",
                version="1",
                owner="team",
                persona="p",
                risk_tier="low",
                model="m",
                skills=("answer",),
                intents=(
                    Intent(name="answer", description="d", actions=("read_doc",)),
                    Intent(
                        name="edit",
                        description="d",
                        actions=("read_doc", "write_doc"),
                        approval_required=("write_doc",),
                        constraints=(
                            AllowedPrefixes(name="docs-only", input="path", prefixes=("docs/",)),
                        ),
                    ),
                    Intent(
                        name="refunds",
                        description="d",
                        actions=("refund",),
                        constraints=(MaxValue(name="cap", input="amount", maximum=100),),
                    ),
                ),
            ),
        ),
    }
    return RegistrySnapshot.model_validate({**base, **changes})


def ask(pdp: PolicyDecisionPoint, tool: str, intent: str, **inputs: str | int) -> str:
    request = DecisionRequest(agent_id="docs", tool=tool, intent=intent, inputs=inputs)
    return pdp.decide(request).reason_code


@pytest.mark.parametrize(
    ("tool", "intent", "inputs", "code"),
    [
        ("read_doc", "answer", {"path": "docs/a.md"}, "permitted"),
        ("write_doc", "answer", {"path": "docs/a.md"}, "out_of_intent"),
        ("read_doc", "answer", {"path": "docs/.env"}, "forbidden"),
        ("write_doc", "edit", {"path": "docs/a.md"}, "approval_required"),
        ("write_doc", "edit", {"path": "src/a.py"}, "forbidden"),
        ("refund", "refunds", {"amount": 101}, "forbidden"),
        ("refund", "refunds", {"amount": 100}, "permitted"),
        ("load_skill", "answer", {"skill": "answer"}, "permitted"),
        ("load_skill", "answer", {"skill": "other"}, "skill_not_assigned"),
        ("read_doc", "answer", {}, "invalid_policy_input"),
        ("read_doc", "answer", {"path": "x", "extra": "y"}, "invalid_policy_input"),
        ("refund", "refunds", {"amount": "5"}, "invalid_policy_input"),
        ("read_doc", "unknown", {"path": "x"}, "intent_not_permitted"),
        ("delete_doc", "answer", {}, "unknown_tool"),
    ],
)
def test_decisions(tool: str, intent: str, inputs: dict[str, str | int], code: str) -> None:
    assert ask(PolicyDecisionPoint(compile_bundle(snapshot())), tool, intent, **inputs) == code


def test_policies_are_parsed_once_and_decide_exactly_as_policy_text() -> None:
    """The engine reuses a parsed policy set per bundle. It must give the same results,
    reasons and errors as evaluating the policy text, and parse each text only once."""
    bundle = compile_bundle(snapshot())
    engine = CedarEngine()
    cases = [
        ("read_doc", {"path": "docs/a.md"}, "answer"),
        ("read_doc", {"path": "docs/.env"}, "answer"),
        ("write_doc", {"path": "src/a.py"}, "edit"),
        ("write_doc", {"path": "docs/a.md"}, "edit"),
        ("refund", {"amount": 101}, "refunds"),
        ("refund", {"amount": "wrong type"}, "refunds"),
    ]
    for policies in (bundle.policies, bundle.approval_policies):
        engine.evaluate(policies, EngineRequest("docs", "read_doc", {"intent": "answer"}))
        misses = _parsed.cache_info().misses
        for tool, inputs, intent in cases:
            context = {"intent": intent, "risk_tier": "low", "input": inputs, "input_folded": {}}
            parsed = engine.evaluate(policies, EngineRequest("docs", tool, context))
            text = cedarpy.is_authorized(
                {
                    "principal": {"type": "Agent", "id": "docs"},
                    "action": {"type": "Action", "id": tool},
                    "resource": {"type": "Tool", "id": tool},
                    "context": context,
                },
                policies,
                [],
            )
            ids = text.diagnostics.id_annotations_by_reason
            assert parsed.allowed == text.allowed
            assert parsed.policy_ids == tuple(
                sorted(ids.get(r, r) for r in text.diagnostics.reasons)
            )
            assert len(parsed.errors) == len(text.diagnostics.errors)
        assert _parsed.cache_info().misses == misses


def test_unregistered_agent_and_policy_ids_explain_the_outcome() -> None:
    pdp = PolicyDecisionPoint(compile_bundle(snapshot()))
    other = DecisionRequest(agent_id="nobody", tool="read_doc", intent="answer")
    assert pdp.decide(other).reason_code == "unregistered_agent"
    decision = pdp.decide(
        DecisionRequest(agent_id="docs", tool="write_doc", intent="edit", inputs={"path": "x"})
    )
    assert decision.outcome == "deny"
    assert decision.policy_ids == ("agent:docs/intent:edit/constraint:docs-only/write_doc",)
    assert "docs-only" in decision.explain()


def test_registry_rejects_unknown_tools_and_constraints_that_apply_to_nothing() -> None:
    with pytest.raises(ValidationError, match="unknown tool"):
        snapshot(tools=(ToolPolicySpec(name="read_doc", inputs={"path": "string"}),))
    bad = snapshot(org=OrgPolicy(constraints=(MaxValue(name="cap", input="missing", maximum=1),)))
    with pytest.raises(PolicyRegistryError, match="applies to no action"):
        compile_bundle(bad)


def test_revocation_overrides_every_permit() -> None:
    bundle = compile_bundle(snapshot(org=OrgPolicy(revoked_agents=("docs",))))
    pdp = PolicyDecisionPoint(bundle)
    request = DecisionRequest(
        agent_id="docs", tool="read_doc", intent="answer", inputs={"path": "a"}
    )
    decision = pdp.decide(request)
    assert decision.reason_code == "forbidden"
    assert decision.policy_ids == ("org/revoked-agent:docs",)


def test_engine_failure_is_a_denial() -> None:
    class Broken:
        def evaluate(self, policies: str, request: EngineRequest) -> EngineResult:
            raise RuntimeError("engine down")

    pdp = PolicyDecisionPoint(compile_bundle(snapshot()), engine=Broken())
    assert ask(pdp, "read_doc", "answer", path="docs/a") == "pdp_error"


def test_bundle_digest_is_stable_and_content_addressed() -> None:
    assert compile_bundle(snapshot()).digest == compile_bundle(snapshot()).digest
    assert compile_bundle(snapshot()).digest != compile_bundle(snapshot(version="2")).digest


@settings(max_examples=40, deadline=None)
@given(
    prefix=st.text(alphabet=st.characters(codec="utf-8", exclude_categories=["Cs"]), min_size=1),
    suffix=st.text(max_size=5),
)
def test_prefix_values_are_literal_in_cedar(prefix: str, suffix: str) -> None:
    """Quotes, backslashes and stars in configured values never change policy meaning."""
    agent = (
        snapshot()
        .agents[0]
        .model_copy(
            update={
                "intents": (
                    Intent(
                        name="edit",
                        description="d",
                        actions=("write_doc",),
                        constraints=(
                            AllowedPrefixes(name="scoped", input="path", prefixes=(prefix,)),
                        ),
                    ),
                )
            }
        )
    )
    pdp = PolicyDecisionPoint(compile_bundle(snapshot(org=OrgPolicy(), agents=(agent,))))
    assert ask(pdp, "write_doc", "edit", path=prefix + suffix) == "permitted"
    if not ("*" + "x").startswith(prefix):
        assert ask(pdp, "write_doc", "edit", path="*x") == "forbidden"


def _log_with(tmp_path: Path, count: int) -> Path:
    pdp = PolicyDecisionPoint(compile_bundle(snapshot()))
    log = DecisionLog(tmp_path / "decisions.jsonl")
    request = DecisionRequest(
        agent_id="docs", tool="read_doc", intent="answer", inputs={"path": "a"}
    )
    for _ in range(count):
        log.append(request, pdp.decide(request), final_outcome="allow")
    return tmp_path / "decisions.jsonl"


def test_decision_log_chains_across_reopen(tmp_path: Path) -> None:
    path = _log_with(tmp_path, 2)
    pdp = PolicyDecisionPoint(compile_bundle(snapshot()))
    request = DecisionRequest(
        agent_id="docs", tool="read_doc", intent="answer", inputs={"path": "a"}
    )
    DecisionLog(path).append(request, pdp.decide(request), final_outcome="allow")
    assert verify_decision_log(path) == 3


@settings(max_examples=30, deadline=None)
@given(index=st.integers(min_value=0, max_value=2), field=st.sampled_from(["tool", "intent"]))
def test_any_edit_breaks_the_chain(
    tmp_path_factory: pytest.TempPathFactory, index: int, field: str
) -> None:
    path = _log_with(tmp_path_factory.mktemp("log"), 3)
    lines = path.read_text().splitlines()
    record = json.loads(lines[index])
    record["request"][field] = "tampered"
    lines[index] = json.dumps(record)
    path.write_text("\n".join(lines) + "\n")
    with pytest.raises(DecisionLogError):
        verify_decision_log(path)


def test_deleting_or_reordering_records_is_detected(tmp_path: Path) -> None:
    path = _log_with(tmp_path, 3)
    lines = path.read_text().splitlines()
    path.write_text("\n".join([lines[0], lines[2]]) + "\n")
    with pytest.raises(DecisionLogError):
        verify_decision_log(path)
    path.write_text("\n".join([lines[1], lines[0], lines[2]]) + "\n")
    with pytest.raises(DecisionLogError):
        verify_decision_log(path)


def test_unwritable_log_raises(tmp_path: Path) -> None:
    path = tmp_path / "decisions.jsonl"
    log = DecisionLog(path)
    path.mkdir()
    pdp = PolicyDecisionPoint(compile_bundle(snapshot()))
    request = DecisionRequest(
        agent_id="docs", tool="read_doc", intent="answer", inputs={"path": "a"}
    )
    with pytest.raises(DecisionLogError):
        log.append(request, pdp.decide(request), final_outcome="allow")


def test_golden_decision_fixture_verifies_and_matches_schema() -> None:
    path = FIXTURES / "decisions.jsonl"
    assert verify_decision_log(path) == 3
    schema = json.loads((DOCS / "decision.schema.json").read_text())
    for line in path.read_text().splitlines():
        jsonschema.validate(json.loads(line), schema)
    denied = [record for record in read_decisions(path) if record.final_outcome == "deny"]
    assert [record.decision.reason_code for record in denied] == ["out_of_intent"]


def test_replay_reports_outcome_changes(tmp_path: Path) -> None:
    path = _log_with(tmp_path, 2)
    stricter = snapshot(org=OrgPolicy(revoked_tools=("read_doc",)))
    report = replay(read_decisions(path), PolicyDecisionPoint(compile_bundle(stricter)))
    assert report.total == 2 and report.newly_denied == 2 and report.unchanged == 0
    assert report.changes[0].candidate_policy_ids == ("org/revoked-tool:read_doc",)


@pytest.mark.asyncio
async def test_approvals_deny_on_timeout_and_failure() -> None:
    request = ApprovalRequest(decision_id="d", agent_id="a", tool="t", intent="i", reasons=())

    class Slow:
        async def request(self, request: ApprovalRequest) -> ApprovalOutcome:
            await asyncio.sleep(5)
            raise AssertionError("unreachable")

    class Failing:
        async def request(self, request: ApprovalRequest) -> ApprovalOutcome:
            raise ConnectionError("down")

    timed_out = await request_approval(Slow(), request, timeout_seconds=0.01)
    failed = await request_approval(Failing(), request, timeout_seconds=1)
    approved = await request_approval(StaticApprover(approve=True), request, timeout_seconds=1)
    assert (timed_out.approved, timed_out.reason) == (False, "Approval timed out")
    assert not failed.approved and "ConnectionError" in failed.reason
    assert approved.approved


def delegated(**changes: object) -> PolicyDecisionPoint:
    agent = snapshot().agents[0]
    intents = tuple(
        intent.model_copy(update={"delegation": Delegation(users=("*@example.com",))})
        if intent.name == "edit"
        else intent
        for intent in agent.intents
    )
    agent = agent.model_copy(update={"intents": intents})
    return PolicyDecisionPoint(compile_bundle(snapshot(agents=(agent,), **changes)))


@pytest.mark.parametrize(
    ("user", "code"),
    [(None, "forbidden"), ("dana@example.com", "approval_required"), ("eve@evil.com", "forbidden")],
)
def test_intent_delegation_requires_a_matching_user(user: str | None, code: str) -> None:
    request = DecisionRequest(
        agent_id="docs",
        tool="write_doc",
        intent="edit",
        inputs={"path": "docs/a"},
        on_behalf_of=user,
    )
    decision = delegated().decide(request)
    assert decision.reason_code == code
    if code == "forbidden":
        assert decision.policy_ids == ("agent:docs/intent:edit/delegation",)
    other_intent = DecisionRequest(
        agent_id="docs", tool="read_doc", intent="answer", inputs={"path": "docs/a"}
    )
    assert delegated().decide(other_intent).reason_code == "permitted"


def test_org_delegation_applies_to_every_agent_and_action() -> None:
    org = OrgPolicy(delegation=Delegation())
    pdp = PolicyDecisionPoint(compile_bundle(snapshot(org=org)))
    anonymous = DecisionRequest(
        agent_id="docs", tool="read_doc", intent="answer", inputs={"path": "a"}
    )
    assert pdp.decide(anonymous).policy_ids == ("org/delegation",)
    with_user = anonymous.model_copy(update={"on_behalf_of": "anyone"})
    assert pdp.decide(with_user).reason_code == "permitted"


def test_tampered_bundle_content_cannot_load_under_its_pinned_digest(tmp_path: Path) -> None:
    """Regression for the review finding: the pin used to compare an unverified field."""
    bundle = compile_bundle(snapshot())
    save_bundle(bundle, tmp_path / "bundle.json")
    data = json.loads((tmp_path / "bundle.json").read_text())
    data["policies"] = "permit(principal, action, resource);\n"
    (tmp_path / "bundle.json").write_text(json.dumps(data))
    with pytest.raises(ValidationError, match="does not match its digest"):
        load_bundle(tmp_path / "bundle.json", expected_digest=bundle.digest)
    assert load_bundle(_saved(bundle, tmp_path), expected_digest=bundle.digest) == bundle


def _saved(bundle: PolicyBundle, tmp_path: Path) -> Path:
    save_bundle(bundle, tmp_path / "clean.json")
    return tmp_path / "clean.json"


def test_failed_fsync_or_short_write_leaves_the_chain_intact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression for the review finding: a failed append used to break the chain."""
    path = _log_with(tmp_path, 1)
    log = DecisionLog(path)
    pdp = PolicyDecisionPoint(compile_bundle(snapshot()))
    request = DecisionRequest(
        agent_id="docs", tool="read_doc", intent="answer", inputs={"path": "a"}
    )
    real_fsync, real_write = os.fsync, os.write
    calls = {"fsync": 0}

    def failing_fsync(fd: int) -> None:
        calls["fsync"] += 1
        if calls["fsync"] == 1:
            raise OSError(5, "I/O error")
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", failing_fsync)
    with pytest.raises(DecisionLogError):
        log.append(request, pdp.decide(request), final_outcome="allow")
    monkeypatch.setattr(os, "fsync", real_fsync)
    monkeypatch.setattr(os, "write", lambda fd, data: real_write(fd, bytes(data)[:10]) and 0)
    with pytest.raises(DecisionLogError):
        log.append(request, pdp.decide(request), final_outcome="allow")
    monkeypatch.setattr(os, "write", real_write)
    log.append(request, pdp.decide(request), final_outcome="allow")
    assert verify_decision_log(path) == 2


def test_partial_last_line_from_a_crash_is_trimmed_at_startup(tmp_path: Path) -> None:
    path = _log_with(tmp_path, 2)
    with path.open("ab") as stream:
        stream.write(b'{"schema":"stateway.decision.v1","sequ')
    log = DecisionLog(path)
    pdp = PolicyDecisionPoint(compile_bundle(snapshot()))
    request = DecisionRequest(
        agent_id="docs", tool="read_doc", intent="answer", inputs={"path": "a"}
    )
    log.append(request, pdp.decide(request), final_outcome="allow")
    assert verify_decision_log(path) == 3


def test_a_log_whose_last_record_was_edited_is_refused_at_startup(tmp_path: Path) -> None:
    path = _log_with(tmp_path, 2)
    lines = path.read_text().splitlines()
    lines[-1] = lines[-1].replace('"final_outcome":"allow"', '"final_outcome":"deny"')
    path.write_text("\n".join(lines) + "\n")
    with pytest.raises(DecisionLogError, match="modified"):
        DecisionLog(path)


def test_health_reflects_a_closed_log(tmp_path: Path) -> None:
    log = DecisionLog(tmp_path / "decisions.jsonl")
    assert log.healthy and log.next_sequence == 0
    log.close()
    assert not log.healthy


def hardened() -> PolicyDecisionPoint:
    tools = (
        ToolPolicySpec(name="read_doc", inputs={"path": "path"}),
        ToolPolicySpec(name="refund", inputs={"amount": "long"}),
    )
    agent = AgentRecord(
        agent_id="docs",
        version="1",
        owner="o",
        persona="p",
        risk_tier="low",
        model="m",
        intents=(
            Intent(
                name="answer",
                description="d",
                actions=("read_doc",),
                constraints=(AllowedPrefixes(name="docs-only", input="path", prefixes=("docs/",)),),
            ),
            Intent(
                name="refunds",
                description="d",
                actions=("refund",),
                constraints=(
                    MaxValue(name="cap", input="amount", maximum=100),
                    MinValue(name="floor", input="amount", minimum=1),
                ),
            ),
        ),
    )
    org = OrgPolicy(
        constraints=(
            DeniedPatterns(
                name="no-secrets", input="path", patterns=("*.env*",), case_insensitive=True
            ),
        )
    )
    snap = RegistrySnapshot(version="1", tools=tools, agents=(agent,), org=org)
    return PolicyDecisionPoint(compile_bundle(snap))


@pytest.mark.parametrize(
    ("tool", "intent", "value", "code"),
    [
        ("read_doc", "answer", "docs/a.md", "permitted"),
        ("read_doc", "answer", "docs/../../etc/passwd", "invalid_policy_input"),
        ("read_doc", "answer", "/etc/passwd", "invalid_policy_input"),
        ("read_doc", "answer", "docs/./a.md", "invalid_policy_input"),
        ("read_doc", "answer", "docs/a\\b", "invalid_policy_input"),
        ("read_doc", "answer", "docs/a\0.md", "invalid_policy_input"),
        ("read_doc", "answer", "docs/X.ENV", "forbidden"),
        ("refund", "refunds", -5, "forbidden"),
        ("refund", "refunds", 50, "permitted"),
    ],
)
def test_constraints_resist_the_reviewed_bypasses(
    tool: str, intent: str, value: str | int, code: str
) -> None:
    """Regression for the review finding: traversal, case and negative-value bypasses."""
    name = "path" if tool == "read_doc" else "amount"
    request = DecisionRequest(agent_id="docs", tool=tool, intent=intent, inputs={name: value})
    assert hardened().decide(request).reason_code == code


@pytest.mark.asyncio
async def test_records_hold_only_declared_inputs_and_identifiers(tmp_path: Path) -> None:
    """Regression for SR-1: caller-controlled text never reaches the decision log."""
    path = tmp_path / "decisions.jsonl"
    enforcer = Enforcer(PolicyDecisionPoint(compile_bundle(snapshot())), DecisionLog(path))
    secret = "IGNORE PREVIOUS INSTRUCTIONS " * 50
    smuggled = await enforcer.enforce(
        DecisionRequest(
            agent_id="docs",
            tool="read_doc",
            intent="answer",
            inputs={"path": "docs/a.md", "note": secret, secret: 1},
        )
    )
    long_fields = await enforcer.enforce(
        DecisionRequest(
            agent_id="docs",
            tool="read_doc",
            intent=secret,
            inputs={"path": "docs/a.md"},
            run_id=secret,
            call_id=secret,
        )
    )
    unknown = await enforcer.enforce(
        DecisionRequest(agent_id="docs", tool=secret, intent="answer", inputs={"x": secret})
    )
    allowed = await enforcer.enforce(
        DecisionRequest(agent_id="docs", tool="read_doc", intent="answer", inputs={"path": "a"})
    )
    assert not smuggled.allowed and smuggled.decision.reason_code == "invalid_policy_input"
    assert smuggled.decision.reasons == ("Undeclared policy inputs: note and 1 more",)
    assert long_fields.decision.reason_code == "intent_not_permitted"
    assert unknown.decision.reason_code == "unknown_tool"
    assert allowed.allowed
    assert "IGNORE" not in path.read_text(encoding="utf-8")
    first, second, third, fourth = read_decisions(path)
    assert first.request.inputs == {"path": "docs/a.md"}
    assert second.request.intent.startswith("sha256:")
    assert second.request.run_id.startswith("sha256:")
    assert second.request.call_id.startswith("sha256:")
    assert third.request.tool.startswith("sha256:") and third.request.inputs == {}
    assert fourth.request.intent == "answer" and fourth.request.inputs == {"path": "a"}
    assert verify_decision_log(path) == 4


@pytest.mark.asyncio
async def test_enforcer_appends_off_the_event_loop(tmp_path: Path) -> None:
    """Regression for SR-3: the fsyncing append must not block the event loop thread."""
    log = DecisionLog(tmp_path / "decisions.jsonl")
    threads: list[str] = []
    original = log.append

    def tracking(*args: object, **kwargs: object) -> object:
        threads.append(threading.current_thread().name)
        return original(*args, **kwargs)  # type: ignore[arg-type]

    log.append = tracking  # type: ignore[method-assign,assignment]
    enforcer = Enforcer(PolicyDecisionPoint(compile_bundle(snapshot())), log)
    request = DecisionRequest(
        agent_id="docs", tool="read_doc", intent="answer", inputs={"path": "a"}
    )
    result = await enforcer.enforce(request)
    assert result.allowed and result.record.sequence == 0
    assert threads and threading.main_thread().name not in threads


@pytest.mark.asyncio
async def test_revocations_deny_first_and_after_an_approval_wait(tmp_path: Path) -> None:
    """Regression for SR-5: the kill switch applies at once, even to a call awaiting approval."""
    pdp = PolicyDecisionPoint(compile_bundle(snapshot()))

    class RevokeWhileWaiting:
        async def request(self, request: ApprovalRequest) -> ApprovalOutcome:
            enforcer.revocations = Revocations(agents=frozenset({"docs"}))
            return ApprovalOutcome(
                approved=True, approver="lead", reason="ok", decided_at=datetime.now(UTC)
            )

    enforcer = Enforcer(
        pdp, DecisionLog(tmp_path / "decisions.jsonl"), approver=RevokeWhileWaiting()
    )
    read = DecisionRequest(agent_id="docs", tool="read_doc", intent="answer", inputs={"path": "a"})
    write = DecisionRequest(
        agent_id="docs", tool="write_doc", intent="edit", inputs={"path": "docs/a"}
    )
    tools_revoked = Enforcer(
        pdp,
        DecisionLog(tmp_path / "other.jsonl"),
        revocations=Revocations(tools=frozenset({"read_doc"})),
    )
    assert (await tools_revoked.enforce(read)).decision.reason_code == "revoked_tool"
    waited = await enforcer.enforce(write)
    assert waited.approval is not None and waited.approval.approved
    assert not waited.allowed and waited.decision.reason_code == "revoked_agent"
    assert waited.record.final_outcome == "deny"
    assert (await enforcer.enforce(read)).decision.reason_code == "revoked_agent"
    enforcer.revocations = Revocations()
    assert (await enforcer.enforce(read)).allowed
