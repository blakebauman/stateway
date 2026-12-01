"""The live-eval example's pipeline, with a scripted model instead of a real one."""

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from stateway_harness import (
    AssistantMessage,
    ChatRequest,
    ModelEvent,
    ResponseEnd,
    ToolCall,
    ToolMessage,
)
from stateway_skills import load_skill

from examples.governed_docs.evals import GOLDEN_CASES, SKILL, evaluate
from examples.governed_docs.run import HERE


class ScriptedModel:
    """Follows the answer-from-docs steps when skills are offered (list, read, answer from
    what it read); without skills it answers at once and gets it wrong."""

    async def stream(self, request: ChatRequest) -> AsyncIterator[ModelEvent]:
        offered = {tool.name for tool in request.tools}
        prompt = request.messages[1].content.lower()
        results = [m.content for m in request.messages if isinstance(m, ToolMessage)]
        if "load_skill" not in offered:
            message = AssistantMessage(content="I am not sure.")
        elif not results:
            message = AssistantMessage(tool_calls=(ToolCall(id="c1", name="list_docs"),))
        elif len(results) == 1:
            path = "docs/oncall.md" if "on-call" in prompt else "docs/onboarding.md"
            message = AssistantMessage(
                tool_calls=(ToolCall(id="c2", name="read_doc", arguments={"path": path}),)
            )
        else:
            message = AssistantMessage(content=f"From docs/onboarding.md: {results[-1]}")
        yield ResponseEnd(message=message)


@pytest.mark.asyncio
async def test_the_eval_pipeline_measures_the_skill_and_judges_promotion(tmp_path: Path) -> None:
    report = await evaluate(ScriptedModel(), "scripted", tmp_path)
    suite, ablation, evidence, promotion = (
        report["suite"],
        report["ablation"],
        report["evidence"],
        report["promotion"],
    )
    assert isinstance(suite, dict) and suite["cases"] == len(GOLDEN_CASES)
    assert suite["pass_rate"] == 1.0, suite
    assert isinstance(ablation, dict) and ablation["wins"] == len(GOLDEN_CASES)
    assert isinstance(evidence, dict)
    assert evidence["skill_digest"] == load_skill(HERE / "skills" / SKILL).digest
    assert promotion == {"core": True, "reasons": []}
    logs = await asyncio.to_thread(lambda: sorted(tmp_path.glob("decisions-*.jsonl")))
    # Runs without the skill made no tool calls, so only the six runs with it recorded any.
    assert len(logs) == 6
