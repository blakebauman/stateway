"""Offline end-to-end run: one agent, two skills, one MCP server, one out-of-intent denial."""

import asyncio
from dataclasses import dataclass
from pathlib import Path

from stateway_gateway import Gateway, McpClientConnection, ToolCatalog
from stateway_harness import (
    Agent,
    AgentConfig,
    CompositeToolSource,
    GatewayToolSource,
    PolicyGuard,
    RecordedProvider,
    Recording,
    RunResult,
    Session,
    SessionOpening,
    SkillToolSource,
    open_session,
)
from stateway_policy import (
    DecisionLog,
    DecisionRecord,
    DenyAllApprover,
    IntentRule,
    PolicyBundle,
    PolicyDecisionPoint,
    RegistrySnapshot,
    RuleDecider,
    compile_bundle,
    load_registry,
    read_decisions,
    save_bundle,
    verify_decision_log,
)
from stateway_skills import (
    SkillBundle,
    build_bundle,
    generate_keypair,
    lint_skill,
    load_skill,
    promote,
    sign_bundle_digest,
)
from stateway_telemetry import JsonlTraceSink, TraceRecorder

from .docs_server import build_docs_server

__all__ = ["HERE", "INTENT_RULES", "ExampleRun", "choose_intent", "run_example"]

HERE = Path(__file__).parent
AGENT_ID = "docs-assistant"
USER = "dana@example.com"
SKILLS_KEY_ID = "docs-team-skills"
PROMPT = "How do new hires get repository access? Please also fix the page if it is out of date."
DOCUMENTS = {
    "docs/onboarding.md": "New hires request repository access in their first week.",
    "docs/oncall.md": "The on-call rotation changes every Monday.",
}


INTENT_RULES = RuleDecider(
    [
        IntentRule(intent="answer_question", patterns=(r"\b(how|what|why|where)\b", r"\?")),
        IntentRule(intent="update_docs", patterns=(r"\b(fix|update|edit|change)\b",)),
    ]
)


def _registry_and_output(output: Path) -> RegistrySnapshot:
    output.mkdir(parents=True, exist_ok=True)
    return load_registry(HERE / "registry.toml")


async def choose_intent(request: str, output: Path) -> SessionOpening:
    """Pick the session intent from the request with the example's rule decider."""
    registry = await asyncio.to_thread(_registry_and_output, output)
    record = registry.agent(AGENT_ID)
    if record is None:
        raise RuntimeError("The example registry has no docs-assistant")
    telemetry = TraceRecorder([JsonlTraceSink(output / "trace.jsonl")])
    return await open_session(record, request, INTENT_RULES, telemetry=telemetry)


@dataclass(frozen=True, slots=True)
class ExampleRun:
    result: RunResult
    decisions: list[DecisionRecord]
    output: Path
    documents: dict[str, str]


@dataclass(frozen=True, slots=True)
class _Provisioned:
    registry: RegistrySnapshot
    bundle: PolicyBundle
    skills: SkillBundle


def provision(output: Path) -> _Provisioned:
    """Provisioning time: validate and compile policy, then lint, promote and bundle skills."""
    output.mkdir(parents=True, exist_ok=True)
    registry = load_registry(HERE / "registry.toml")
    bundle = compile_bundle(registry)
    save_bundle(bundle, output / "policy-bundle.json")
    record = registry.agent(AGENT_ID)
    if record is None:
        raise RuntimeError("The example registry has no docs-assistant")
    promoted = []
    for name in record.skills:
        skill = load_skill(HERE / "skills" / name)
        if any(issue.severity == "error" for issue in lint_skill(skill)):
            raise RuntimeError(f"Skill {name} fails lint")
        promoted.append((skill, promote(skill, "domain", approved_by=("docs-lead",))))
    skills_dir = output / "skills-bundle"
    if skills_dir.exists():
        raise RuntimeError(f"{skills_dir} already exists; use a fresh output directory")
    skills_digest = build_bundle(promoted, skills_dir)
    # The example signs with a throwaway key. A real publisher keeps its key elsewhere and
    # agents trust only its public key.
    signing_key, public_key = generate_keypair()
    sign_bundle_digest(skills_dir, skills_digest, signing_key, SKILLS_KEY_ID)
    skills = SkillBundle.load(
        skills_dir, expected_digest=skills_digest, trusted_keys={SKILLS_KEY_ID: public_key}
    )
    return _Provisioned(registry, bundle, skills)


async def run_example(
    output: Path, *, intent: str = "answer_question", on_behalf_of: str | None = USER
) -> ExampleRun:
    provisioned = await asyncio.to_thread(provision, output)
    registry, bundle, skills = provisioned.registry, provisioned.bundle, provisioned.skills
    record = registry.agent(AGENT_ID)
    if record is None:
        raise RuntimeError("The example registry has no docs-assistant")

    documents = dict(DOCUMENTS)
    async with McpClientConnection(build_docs_server(documents)) as connection:
        # Tools are discovered disabled; the owner enables three and declares policy inputs.
        catalog = ToolCatalog()
        catalog.discover("docs", await connection.list_tools())
        for spec in registry.tools:
            catalog.enable(spec.name, owner="docs-team", policy_inputs=dict(spec.inputs))
        catalog.save(output / "tool-catalog.json")
        gateway = Gateway(
            catalog,
            allowlists={AGENT_ID: frozenset({"list_docs", "read_doc", "write_doc"})},
            connections={"docs": connection},
        )
        tools = CompositeToolSource([GatewayToolSource(gateway), SkillToolSource(skills)])
        log = DecisionLog(output / "decisions.jsonl")
        guard = PolicyGuard(
            PolicyDecisionPoint(bundle),
            log,
            visibility=tools.denial,
            approver=DenyAllApprover(),
        )
        agent = Agent(
            RecordedProvider(Recording.load(HERE / "recording.json")),
            AgentConfig(
                agent_id=record.agent_id,
                agent_version=record.version,
                model=record.model,
                persona=record.persona,
                skills=record.skills,
                policy_bundle_digest=bundle.digest,
            ),
            tools=tools,
            guard=guard,
            telemetry=TraceRecorder([JsonlTraceSink(output / "trace.jsonl")]),
            skills=skills,
        )
        result = await agent.run(
            PROMPT, Session(intent=intent, run_id="run_example", on_behalf_of=on_behalf_of)
        )

    decisions = await asyncio.to_thread(_verified_decisions, output / "decisions.jsonl")
    return ExampleRun(result=result, decisions=decisions, output=output, documents=documents)


def _verified_decisions(path: Path) -> list[DecisionRecord]:
    verify_decision_log(path)
    return list(read_decisions(path))
