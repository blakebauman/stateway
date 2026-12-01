"""Choosing a session intent with a typed decider and confidence bands."""

from collections.abc import Sequence

import pytest
from hypothesis import given
from hypothesis import strategies as st
from stateway_policy import (
    AgentRecord,
    Choice,
    Intent,
    IntentBands,
    IntentRule,
    RuleDecider,
    select_intent,
)

AGENT = AgentRecord(
    agent_id="docs",
    version="1",
    owner="o",
    persona="p",
    risk_tier="low",
    model="m",
    intents=(
        Intent(name="answer", description="d", actions=("read",)),
        Intent(name="edit", description="d", actions=("write",)),
    ),
)
RULES = RuleDecider(
    [
        IntentRule(intent="answer", patterns=(r"\bhow\b", r"\bwhat\b", r"\?")),
        IntentRule(intent="edit", patterns=(r"\b(fix|update|edit)\b",)),
        IntentRule(intent="delete_everything", patterns=(r".",)),
    ]
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_text", "outcome", "intent"),
    [
        ("How do I get access?", "bind", "answer"),
        ("Please update the page", "bind", "edit"),
        ("How do I get access? Please fix the page.", "escalate", "answer"),
        ("How do I fix this?", "escalate", "answer"),
        ("Fix it?", "escalate", None),
        ("banana", "escalate", None),
    ],
)
async def test_bands_bind_escalate_or_refuse(
    request_text: str, outcome: str, intent: str | None
) -> None:
    selection = await select_intent(AGENT, request_text, RULES, IntentBands())
    assert (selection.outcome, selection.intent) == (outcome, intent)


@pytest.mark.asyncio
async def test_low_confidence_is_refused_and_undeclared_intents_are_rejected() -> None:
    strict = IntentBands(bind_at=0.95, refuse_below=0.6)
    selection = await select_intent(AGENT, "banana", RULES, strict)
    assert selection.outcome == "refuse" and selection.intent is None

    class Rogue:
        async def decide(self, state: str, options: Sequence[str]) -> Choice[str]:
            return Choice("delete_everything", 1.0, (("delete_everything", 1.0),), "rogue")

    with pytest.raises(ValueError, match="undeclared intent"):
        await select_intent(AGENT, "x", Rogue(), IntentBands())


@pytest.mark.asyncio
@given(text=st.text(max_size=200))
async def test_rule_probabilities_are_a_distribution(text: str) -> None:
    choice = await RULES.decide(text, ["answer", "edit"])
    assert abs(sum(p for _, p in choice.probabilities) - 1) < 1e-9
    assert choice.value in {"answer", "edit"} and choice.decider_version.startswith("rules:")


def test_bands_must_be_ordered() -> None:
    with pytest.raises(ValueError):
        IntentBands(bind_at=0.3, refuse_below=0.5)
