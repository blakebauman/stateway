"""Trajectory grading, suites, ablation and promotion evidence."""

from pathlib import Path
from typing import Literal

import pytest
from hypothesis import given
from hypothesis import strategies as st
from stateway_evals import GoldenCase, ablate, grade_trajectory, run_suite, to_evidence
from stateway_harness import GuardVerdict, RunResult, ToolCallRecord, Usage
from stateway_skills import load_skill, promote

MODES: tuple[Literal["exact", "in_order"], ...] = ("exact", "in_order")

tools = st.lists(st.sampled_from(["list_docs", "read_doc", "write_doc"]), max_size=6)


@given(tools, tools)
def test_trajectory_scores_are_bounded_and_symmetric(
    expected: list[str], actual: list[str]
) -> None:
    grade = grade_trajectory(expected, actual)
    assert 0 <= grade.score <= 1
    assert grade.score == grade_trajectory(actual, expected).score
    assert len(grade.missing) + len(expected) - len(grade.missing) == len(expected)


@given(tools)
def test_identical_trajectories_pass_with_full_score(sequence: list[str]) -> None:
    for mode in MODES:
        grade = grade_trajectory(sequence, sequence, mode=mode)
        assert grade.passed and grade.score == 1.0


def test_in_order_tolerates_extras_but_exact_does_not() -> None:
    expected = ["list_docs", "read_doc"]
    actual = ["list_docs", "list_docs", "read_doc"]
    assert grade_trajectory(expected, actual).passed
    assert grade_trajectory(expected, actual).unexpected == ("list_docs",)
    assert not grade_trajectory(expected, actual, mode="exact").passed
    assert grade_trajectory(expected, ["read_doc", "list_docs"]).missing == ("read_doc",)


def result(*tools: str, denied: tuple[str, ...] = (), text: str = "answer") -> RunResult:
    records = [
        ToolCallRecord(
            turn=index + 1,
            call_id=f"c{index}",
            tool=tool,
            verdict=GuardVerdict(
                allowed=tool not in denied,
                decision_id="d",
                outcome="deny" if tool in denied else "allow",
                reason_code="x",
                message="",
            ),
            executed=tool not in denied,
            is_error=tool in denied,
        )
        for index, tool in enumerate(tools)
    ]
    return RunResult(
        run_id="r",
        end_reason="completed",
        final_text=text,
        turns=len(tools) + 1,
        usage=Usage(),
        tool_calls=records,
    )


CASES = [
    GoldenCase(id=f"case-{n}", prompt="q", intent="answer", expected_tools=("read_doc",))
    for n in range(4)
]


@pytest.mark.asyncio
async def test_suite_ablation_and_evidence_gate_promotion(tmp_path: Path) -> None:
    async def with_skill(case: GoldenCase) -> RunResult:
        return result("read_doc")

    async def without_skill(case: GoldenCase) -> RunResult:
        return result("list_docs", "list_docs", "read_doc")

    suite = await run_suite("docs-suite", CASES, with_skill)
    ablation = await ablate(CASES, with_skill=with_skill, without_skill=without_skill)
    assert suite.pass_rate == 1.0
    assert (ablation.wins, ablation.win_rate) == (4, 1.0)
    assert ablation.tool_calls_with < ablation.tool_calls_without

    folder = tmp_path / "answer"
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        "---\nname: answer\ndescription: d\n---\n1. Read.\n\n## Errors\n\nRetry once.\n"
    )
    skill = load_skill(folder)
    record = promote(
        skill, "core", approved_by=("lead",), evidence=to_evidence(skill, suite, ablation)
    )
    assert record.evidence is not None and record.evidence.ablation_win_rate == 1.0


@pytest.mark.asyncio
async def test_failures_are_reported_per_case() -> None:
    case = GoldenCase(
        id="c",
        prompt="q",
        intent="answer",
        expected_tools=("read_doc",),
        expected_denied=("write_doc",),
        answer_contains=("first week",),
    )

    async def runner(case: GoldenCase) -> RunResult:
        return result("read_doc", "write_doc", denied=("write_doc",), text="in the first week")

    async def wrong(case: GoldenCase) -> RunResult:
        return result("write_doc", text="no idea")

    assert (await run_suite("s", [case], runner)).pass_rate == 1.0
    report = await run_suite("s", [case], wrong)
    failures = report.results[0]["failures"]
    assert isinstance(failures, list) and len(failures) == 3


@pytest.mark.asyncio
async def test_loading_the_skill_is_not_counted_against_it() -> None:
    """Regression: the load_skill call made every skill lose to a model that already did the
    task, because it counted as an extra, unexpected step."""
    case = GoldenCase(id="c", prompt="q", intent="answer", expected_tools=("list_docs", "read_doc"))

    async def with_skill(case: GoldenCase) -> RunResult:
        return result("load_skill", "list_docs", "read_doc")

    async def without_skill(case: GoldenCase) -> RunResult:
        return result("list_docs", "read_doc")

    suite = await run_suite("s", [case], with_skill)
    assert suite.results[0]["trajectory_score"] == 1.0
    ablation = await ablate([case], with_skill=with_skill, without_skill=without_skill)
    assert (ablation.ties, ablation.win_rate) == (1, 0.5)
    assert ablation.tool_calls_with == ablation.tool_calls_without == 2


@pytest.mark.asyncio
async def test_allowed_tools_do_not_count_against_a_run() -> None:
    """A read to confirm that a topic isn't documented used to lose the ablation to a run
    that only listed the documents."""
    case = GoldenCase(
        id="c",
        prompt="q",
        intent="answer",
        expected_tools=("list_docs",),
        allowed_tools=("read_doc",),
    )

    async def confirms(case: GoldenCase) -> RunResult:
        return result("list_docs", "read_doc", "read_doc")

    async def lists(case: GoldenCase) -> RunResult:
        return result("list_docs")

    suite = await run_suite("s", [case], confirms)
    assert suite.results[0]["trajectory_score"] == 1.0
    ablation = await ablate([case], with_skill=confirms, without_skill=lists)
    assert (ablation.ties, ablation.tool_calls_with) == (1, 1)
    with pytest.raises(ValueError, match="both expected and allowed"):
        GoldenCase(id="c", prompt="q", intent="a", expected_tools=("x",), allowed_tools=("x",))


@pytest.mark.asyncio
async def test_repeats_average_over_trials_but_never_add_cases(tmp_path: Path) -> None:
    """One run per case let a single sampled answer decide promotion."""
    case = GoldenCase(id="c", prompt="q", intent="answer", expected_tools=("read_doc",))
    answers = iter(["read_doc", "list_docs", "read_doc", "read_doc"])

    async def flaky(case: GoldenCase) -> RunResult:
        return result(next(answers))

    suite = await run_suite("s", [case], flaky, repeat=4)
    assert (suite.cases, suite.trials, suite.passed, suite.pass_rate) == (1, 4, 3, 0.75)
    summary = suite.results[0]
    assert (summary["passes"], summary["runs"], summary["passed"]) == (3, 4, False)
    assert summary["trajectory_score"] == 0.75
    assert summary["failures"] == ["trajectory missing ['read_doc']"]

    async def same(case: GoldenCase) -> RunResult:
        return result("read_doc")

    ablation = await ablate([case], with_skill=same, without_skill=same, repeat=3)
    assert (ablation.cases, ablation.trials, ablation.ties, ablation.win_rate) == (1, 3, 3, 0.5)

    folder = tmp_path / "s"
    folder.mkdir()
    (folder / "SKILL.md").write_text("---\nname: s\ndescription: d\n---\n1. Read.\n")
    evidence = to_evidence(load_skill(folder), suite, ablation)
    assert (evidence.cases, evidence.pass_rate) == (1, 0.75)
    with pytest.raises(ValueError, match="at least 1"):
        await run_suite("s", [case], same, repeat=0)
