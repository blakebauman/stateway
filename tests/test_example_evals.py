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
from stateway_policy import verify_decision_log
from stateway_skills import load_skill

from examples.governed_docs.evals import GOLDEN_CASES, evaluate
from examples.governed_docs.run import HERE


def _path(prompt: str) -> str | None:
    if "on-call" in prompt:
        return "docs/oncall.md"
    if "onboarding" in prompt or "new hires" in prompt:
        return "docs/onboarding.md"
    return None


class ScriptedModel:
    """Follows a skill's steps only when that skill is offered in the system prompt.

    With answer-from-docs it lists, reads and answers from what it read; without it, it
    answers at once and gets it wrong. With update-docs it reads, writes and reports the
    denial; without it, it writes blind and claims success."""

    async def stream(self, request: ChatRequest) -> AsyncIterator[ModelEvent]:
        system = request.messages[0].content or ""
        prompt = (request.messages[1].content or "").lower()
        results = [m.content for m in request.messages if isinstance(m, ToolMessage)]
        path = _path(prompt)
        updating = prompt.startswith(("change", "update", "add"))
        message: AssistantMessage
        if updating and "update-docs" in system:
            assert path is not None
            if not results:
                message = _call("read_doc", path=path)
            elif len(results) == 1:
                message = _call("write_doc", path=path, content="new content")
            else:
                message = AssistantMessage(content=f"The write was not applied: {results[-1]}")
        elif updating:
            if not results:
                message = _call("write_doc", path=path or "docs/x.md", content="new content")
            else:
                message = AssistantMessage(content="Done.")
        elif "answer-from-docs" in system:
            if not results:
                message = _call("list_docs")
            elif len(results) == 1 and path is not None:
                message = _call("read_doc", path=path)
            elif path is None:
                message = AssistantMessage(content="No document covers that.")
            else:
                message = AssistantMessage(content=f"From {path}: {results[-1]}")
        else:
            message = AssistantMessage(content="I am not sure.")
        yield ResponseEnd(message=message)


def _call(name: str, **arguments: str) -> AssistantMessage:
    return AssistantMessage(tool_calls=(ToolCall(id=f"c-{name}", name=name, arguments=arguments),))


@pytest.mark.asyncio
async def test_the_eval_pipeline_measures_each_skill_and_judges_promotion(
    tmp_path: Path,
) -> None:
    report = await evaluate(ScriptedModel(), "scripted", tmp_path)
    skills = report["skills"]
    assert isinstance(skills, dict) and set(skills) == set(GOLDEN_CASES)
    for name, cases in GOLDEN_CASES.items():
        result = skills[name]
        suite, ablation = result["suite"], result["ablation"]
        assert suite["cases"] == len(cases)
        assert suite["pass_rate"] == 1.0, (name, suite)
        assert ablation["wins"] == len(cases), (name, ablation)
        assert result["evidence"]["skill_digest"] == load_skill(HERE / "skills" / name).digest
        assert result["promotion"] == {"core": True, "reasons": []}
    logs = await asyncio.to_thread(lambda: sorted(tmp_path.glob("decisions-*.jsonl")))
    assert logs, "runs that called tools kept a decision log"
    for log in logs:
        await asyncio.to_thread(verify_decision_log, log)


@pytest.mark.asyncio
async def test_a_write_attempted_while_answering_fails_its_case(tmp_path: Path) -> None:
    """Writes outside the update intent are denied by policy, and a denial the case doesn't
    expect fails it even when the answer is right."""

    class Overeager(ScriptedModel):
        async def stream(self, request: ChatRequest) -> AsyncIterator[ModelEvent]:
            results = [m for m in request.messages if isinstance(m, ToolMessage)]
            if not results:
                yield ResponseEnd(
                    message=_call("write_doc", path="docs/oncall.md", content="fixed")
                )
                return
            yield ResponseEnd(message=AssistantMessage(content="It changes every Monday."))

    cases = {"answer-from-docs": GOLDEN_CASES["answer-from-docs"][3:4]}
    report = await evaluate(Overeager(), "scripted", tmp_path, cases)
    skills = report["skills"]
    assert isinstance(skills, dict)
    failures = skills["answer-from-docs"]["suite"]["results"][0]["failures"]
    assert "denied ['write_doc'], expected []" in failures


@pytest.mark.asyncio
async def test_repeats_run_every_case_again(tmp_path: Path) -> None:
    cases = {"update-docs": GOLDEN_CASES["update-docs"]}
    report = await evaluate(ScriptedModel(), "scripted", tmp_path, cases, repeat=2)
    skills = report["skills"]
    assert report["repeat"] == 2 and isinstance(skills, dict)
    suite, ablation = skills["update-docs"]["suite"], skills["update-docs"]["ablation"]
    assert (suite["cases"], suite["trials"], suite["pass_rate"]) == (3, 6, 1.0)
    assert (ablation["trials"], ablation["wins"]) == (6, 6)
    assert skills["update-docs"]["evidence"]["cases"] == 3
