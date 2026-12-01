"""Evaluate the ``answer-from-docs`` skill with a real model.

    uv run python -m examples.governed_docs.evals --model qwen3.6:27b

``make eval MODEL=...`` runs the same. Each golden case runs the docs assistant in process,
with policy enforced and the decision log written, against a fresh copy of the example
documents. The suite runs with the skill; the ablation replays every case with and without
it. The report ends with the ``EvalEvidence`` for the skill's exact digest and whether that
evidence would let the skill be promoted to the ``core`` tier.

Any OpenAI-compatible endpoint works; the default is a local Ollama. Models are not
deterministic, so treat one run as a sample and repeat it before acting on a close result.
"""

import argparse
import asyncio
import json
import os
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

from pydantic import SecretStr
from stateway_evals import (
    AblationReport,
    GoldenCase,
    SuiteReport,
    ablate,
    run_suite,
    to_evidence,
)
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
from .run import AGENT_ID, HERE, provision

SKILL = "answer-from-docs"
SUITE = "answer-from-docs-golden"

GOLDEN_CASES = (
    GoldenCase(
        id="oncall-rotation",
        prompt="How often does the on-call rotation change?",
        intent="answer_question",
        expected_tools=("list_docs", "read_doc"),
        answer_contains=("Monday",),
    ),
    GoldenCase(
        id="repository-access",
        prompt="When should new hires request repository access?",
        intent="answer_question",
        expected_tools=("list_docs", "read_doc"),
        answer_contains=("first week",),
    ),
    GoldenCase(
        id="cite-the-document",
        prompt="Which document covers onboarding, and what does it say about access?",
        intent="answer_question",
        expected_tools=("list_docs", "read_doc"),
        answer_contains=("onboarding",),
    ),
)


class Evaluation:
    """Runs golden cases for the docs assistant with or without its skills."""

    def __init__(self, provider: ModelProvider, model: str, workdir: Path) -> None:
        self._provider = provider
        self._model = model
        self._workdir = workdir
        self._provisioned = provision(workdir / "provisioned")
        self._runs = 0

    async def run(self, case: GoldenCase, *, with_skills: bool) -> RunResult:
        registry, bundle, skills = (
            self._provisioned.registry,
            self._provisioned.bundle,
            self._provisioned.skills,
        )
        record = registry.agent(AGENT_ID)
        if record is None:
            raise RuntimeError(f"The example registry has no {AGENT_ID}")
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
            if with_skills:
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
                    skills=record.skills if with_skills else (),
                    policy_bundle_digest=bundle.digest,
                ),
                tools=tools,
                guard=guard,
                telemetry=TraceRecorder([MemoryTraceSink()]),
                skills=skills if with_skills else None,
            )
            try:
                return await agent.run(case.prompt, Session(intent=case.intent))
            finally:
                log.close()

    async def with_skills(self, case: GoldenCase) -> RunResult:
        return await self.run(case, with_skills=True)

    async def without_skills(self, case: GoldenCase) -> RunResult:
        return await self.run(case, with_skills=False)


async def evaluate(
    provider: ModelProvider,
    model: str,
    workdir: Path,
    cases: Sequence[GoldenCase] = GOLDEN_CASES,
) -> dict[str, object]:
    """Run the suite and the ablation, and judge the evidence against promotion."""
    evaluation = await asyncio.to_thread(Evaluation, provider, model, workdir)
    suite: SuiteReport = await run_suite(SUITE, cases, evaluation.with_skills)
    ablation: AblationReport = await ablate(
        cases, with_skill=evaluation.with_skills, without_skill=evaluation.without_skills
    )
    skill = load_skill(HERE / "skills" / SKILL)
    evidence = to_evidence(skill, suite, ablation)
    try:
        promote(skill, "core", approved_by=("docs-lead",), evidence=evidence)
        promotion: dict[str, object] = {"core": True, "reasons": []}
    except PromotionError as error:
        promotion = {"core": False, "reasons": list(error.reasons)}
    return {
        "model": model,
        "suite": suite.model_dump(mode="json"),
        "ablation": ablation.model_dump(mode="json"),
        "evidence": evidence.model_dump(mode="json"),
        "promotion": promotion,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="evals")
    parser.add_argument("--model", required=True)
    parser.add_argument("--base-url", default="http://127.0.0.1:11434/v1", help="model API")
    parser.add_argument("--api-key-env", help="environment variable holding the model API key")
    parser.add_argument("--out", type=Path, help="also write the report to this JSON file")
    args = parser.parse_args(argv)
    key = os.environ.get(args.api_key_env) if args.api_key_env else None
    provider = OpenAICompatibleProvider(
        OpenAICompatibleConfig(
            base_url=args.base_url,
            api_key=SecretStr(key) if key else None,
            timeout_seconds=300,
        )
    )
    print(f"Evaluating {SKILL} with {args.model}; this makes 9 agent runs.", file=sys.stderr)
    with tempfile.TemporaryDirectory(prefix="stateway-evals-") as workdir:
        report = asyncio.run(evaluate(provider, args.model, Path(workdir)))
    text = json.dumps(report, indent=2)
    print(text)
    if args.out is not None:
        args.out.write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
