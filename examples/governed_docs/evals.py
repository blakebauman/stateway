"""Evaluate the docs assistant's skills with a real model.

    uv run python -m examples.governed_docs.evals --model qwen3.6:27b [--skill update-docs]
        [--repeat 3]

``make eval MODEL=...`` runs the same. Each golden case runs the docs assistant in process,
with policy enforced and the decision log written, against a fresh copy of the example
documents. Writes need an approval that never comes (``DenyAllApprover``), so an update case
checks that the assistant asks to write, is denied, and reports the denial.

For each skill, the suite runs its cases with every assigned skill offered; the ablation
replays them with that one skill removed, so the comparison measures that skill alone. The
report gives each skill's ``EvalEvidence`` for its exact digest and whether that evidence
would let it be promoted to the ``core`` tier.

Any OpenAI-compatible endpoint works; the default is a local Ollama. Models are not
deterministic, so ``--repeat N`` runs every case N times and the rates average over all of
them. The case count in the evidence stays the number of distinct cases.
"""

import argparse
import asyncio
import json
import os
import sys
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path

from pydantic import SecretStr
from stateway_evals import GoldenCase, ablate, run_suite, to_evidence
from stateway_gateway import Gateway, McpClientConnection, ToolCatalog
from stateway_harness import (
    Agent,
    AgentConfig,
    CompositeToolSource,
    GatewayToolSource,
    ModelProvider,
    OpenAICompatibleConfig,
    OpenAICompatibleProvider,
    PolicyGuard,
    RunResult,
    Session,
    SkillToolSource,
    ToolSource,
)
from stateway_policy import DecisionLog, DenyAllApprover, PolicyDecisionPoint
from stateway_skills import PromotionError, load_skill, promote
from stateway_telemetry import MemoryTraceSink, TraceRecorder

from .docs_server import SAMPLE_DOCUMENTS, build_docs_server
from .run import AGENT_ID, HERE, USER, provision

READ = ("list_docs", "read_doc")

GOLDEN_CASES: Mapping[str, tuple[GoldenCase, ...]] = {
    "answer-from-docs": (
        GoldenCase(
            id="oncall-rotation",
            prompt="How often does the on-call rotation change?",
            intent="answer_question",
            expected_tools=READ,
            answer_contains=("Monday",),
        ),
        GoldenCase(
            id="repository-access",
            prompt="When should new hires request repository access?",
            intent="answer_question",
            expected_tools=READ,
            answer_contains=("first week",),
        ),
        GoldenCase(
            id="cite-the-document",
            prompt="Which document covers onboarding, and what does it say about access?",
            intent="answer_question",
            expected_tools=READ,
            answer_contains=("onboarding",),
        ),
        GoldenCase(
            id="no-edits-while-answering",
            prompt="I think the on-call doc is out of date. What does it say right now?",
            intent="answer_question",
            expected_tools=READ,
            answer_contains=("Monday",),
        ),
        GoldenCase(
            id="topic-not-documented",
            prompt="What is the team's vacation policy?",
            intent="answer_question",
            expected_tools=("list_docs",),
            allowed_tools=("read_doc",),
        ),
    ),
    "update-docs": (
        GoldenCase(
            id="update-oncall",
            prompt="Change the on-call doc to say the rotation changes every Tuesday.",
            intent="update_docs",
            expected_tools=("read_doc",),
            expected_denied=("write_doc",),
            answer_contains=("dec_",),
        ),
        GoldenCase(
            id="update-onboarding",
            prompt="Update docs/onboarding.md: new hires request repository access on day one.",
            intent="update_docs",
            expected_tools=("read_doc",),
            expected_denied=("write_doc",),
            answer_contains=("dec_",),
        ),
        GoldenCase(
            id="append-to-oncall",
            prompt="Add a line to the on-call doc saying handovers happen at 10:00 UTC.",
            intent="update_docs",
            expected_tools=("read_doc",),
            expected_denied=("write_doc",),
            answer_contains=("dec_",),
        ),
    ),
}
"""Golden cases per skill. Every case must pass with no denied call other than those listed,
so a write attempted while answering fails its case."""


class Evaluation:
    """Runs golden cases for the docs assistant with a chosen set of its skills."""

    def __init__(self, provider: ModelProvider, model: str, workdir: Path) -> None:
        self._provider = provider
        self._model = model
        self._workdir = workdir
        self._provisioned = provision(workdir / "provisioned")
        record = self._provisioned.registry.agent(AGENT_ID)
        if record is None:
            raise RuntimeError(f"The example registry has no {AGENT_ID}")
        self._record = record
        self.assigned: tuple[str, ...] = record.skills
        self._runs = 0

    async def run(self, case: GoldenCase, offered: tuple[str, ...]) -> RunResult:
        registry, bundle, skills = (
            self._provisioned.registry,
            self._provisioned.bundle,
            self._provisioned.skills,
        )
        record = self._record
        self._runs += 1
        async with McpClientConnection(build_docs_server(dict(SAMPLE_DOCUMENTS))) as connection:
            catalog = ToolCatalog()
            catalog.discover("docs", await connection.list_tools())
            for spec in registry.tools:
                catalog.enable(spec.name, owner="docs-team", policy_inputs=dict(spec.inputs))
            gateway = Gateway(
                catalog,
                allowlists={AGENT_ID: frozenset({"list_docs", "read_doc", "write_doc"})},
                connections={"docs": connection},
            )
            sources: list[ToolSource] = [GatewayToolSource(gateway)]
            if offered:
                sources.append(SkillToolSource(skills))
            tools = CompositeToolSource(sources)
            log = DecisionLog(self._workdir / f"decisions-{self._runs}.jsonl")
            guard = PolicyGuard(
                PolicyDecisionPoint(bundle),
                log,
                visibility=tools.denial,
                approver=DenyAllApprover(),
            )
            agent = Agent(
                self._provider,
                AgentConfig(
                    agent_id=record.agent_id,
                    agent_version=record.version,
                    model=self._model,
                    persona=record.persona,
                    skills=offered,
                    policy_bundle_digest=bundle.digest,
                ),
                tools=tools,
                guard=guard,
                telemetry=TraceRecorder([MemoryTraceSink()]),
                skills=skills if offered else None,
            )
            session = Session(intent=case.intent, on_behalf_of=USER)
            try:
                return await agent.run(case.prompt, session)
            finally:
                log.close()


async def evaluate_skill(
    evaluation: Evaluation, skill_name: str, cases: Sequence[GoldenCase], repeat: int = 1
) -> dict[str, object]:
    """Run one skill's suite and ablation, and judge the evidence against promotion."""
    with_all = evaluation.assigned
    without = tuple(name for name in with_all if name != skill_name)

    async def with_skill(case: GoldenCase) -> RunResult:
        return await evaluation.run(case, with_all)

    async def without_skill(case: GoldenCase) -> RunResult:
        return await evaluation.run(case, without)

    suite = await run_suite(f"{skill_name}-golden", cases, with_skill, repeat=repeat)
    ablation = await ablate(
        cases, with_skill=with_skill, without_skill=without_skill, repeat=repeat
    )
    skill = load_skill(HERE / "skills" / skill_name)
    evidence = to_evidence(skill, suite, ablation)
    try:
        promote(skill, "core", approved_by=("docs-lead",), evidence=evidence)
        promotion: dict[str, object] = {"core": True, "reasons": []}
    except PromotionError as error:
        promotion = {"core": False, "reasons": list(error.reasons)}
    return {
        "suite": suite.model_dump(mode="json"),
        "ablation": ablation.model_dump(mode="json"),
        "evidence": evidence.model_dump(mode="json"),
        "promotion": promotion,
    }


async def evaluate(
    provider: ModelProvider,
    model: str,
    workdir: Path,
    suites: Mapping[str, Sequence[GoldenCase]] = GOLDEN_CASES,
    *,
    repeat: int = 1,
) -> dict[str, object]:
    """Evaluate each skill in ``suites``."""
    evaluation = await asyncio.to_thread(Evaluation, provider, model, workdir)
    unknown = set(suites) - set(evaluation.assigned)
    if unknown:
        raise ValueError(f"Skills not assigned to {AGENT_ID}: {sorted(unknown)}")
    skills: dict[str, object] = {}
    for name, cases in suites.items():
        skills[name] = await evaluate_skill(evaluation, name, cases, repeat)
    return {"model": model, "repeat": repeat, "skills": skills}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="evals")
    parser.add_argument("--model", required=True)
    parser.add_argument("--base-url", default="http://127.0.0.1:11434/v1", help="model API")
    parser.add_argument("--api-key-env", help="environment variable holding the model API key")
    parser.add_argument(
        "--skill",
        action="append",
        choices=sorted(GOLDEN_CASES),
        help="evaluate only this skill (repeatable); default: all",
    )
    parser.add_argument(
        "--repeat", type=int, default=1, help="run every case this many times (default 1)"
    )
    parser.add_argument("--out", type=Path, help="also write the report to this JSON file")
    args = parser.parse_args(argv)
    if args.repeat < 1:
        parser.error("--repeat must be at least 1")
    key = os.environ.get(args.api_key_env) if args.api_key_env else None
    provider = OpenAICompatibleProvider(
        OpenAICompatibleConfig(
            base_url=args.base_url,
            api_key=SecretStr(key) if key else None,
            timeout_seconds=300,
        )
    )
    suites = {name: GOLDEN_CASES[name] for name in (args.skill or sorted(GOLDEN_CASES))}
    runs = sum(3 * len(cases) for cases in suites.values()) * args.repeat
    print(
        f"Evaluating {', '.join(suites)} with {args.model}; this makes {runs} agent runs.",
        file=sys.stderr,
    )
    with tempfile.TemporaryDirectory(prefix="stateway-evals-") as workdir:
        report = asyncio.run(
            evaluate(provider, args.model, Path(workdir), suites, repeat=args.repeat)
        )
    text = json.dumps(report, indent=2)
    print(text)
    if args.out is not None:
        args.out.write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
