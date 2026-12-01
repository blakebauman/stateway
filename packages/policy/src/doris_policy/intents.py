"""Typed decisions for choosing a session's intent (ADR-0006).

A ``Decider`` answers a fixed-choice question with a probability and a version. It never
decides policy: its answer only selects which declared intent a session is bound to, and
the confidence bands decide whether to bind, ask, or refuse.
"""

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .registry import AgentRecord

__all__ = [
    "Choice",
    "Decider",
    "IntentBands",
    "IntentRule",
    "IntentSelection",
    "RuleDecider",
    "select_intent",
]


@dataclass(frozen=True, slots=True)
class Choice[T]:
    """The chosen option, its probability, every option's probability, and who decided."""

    value: T
    probability: float
    probabilities: tuple[tuple[T, float], ...]
    decider_version: str


class Decider[T](Protocol):
    async def decide(self, state: str, options: Sequence[T]) -> Choice[T]: ...


class IntentRule(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    intent: str
    patterns: tuple[str, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _compiles(self) -> IntentRule:
        for pattern in self.patterns:
            re.compile(pattern)
        return self


class RuleDecider:
    """Deterministic: each matching pattern adds one point to its intent; probabilities are
    the normalized points. No matches gives a uniform distribution."""

    def __init__(self, rules: Sequence[IntentRule]) -> None:
        self._rules = tuple(rules)
        self._compiled = [
            (rule.intent, [re.compile(p, re.IGNORECASE) for p in rule.patterns]) for rule in rules
        ]
        canonical = json.dumps([rule.model_dump() for rule in rules], sort_keys=True)
        self.version = "rules:sha256:" + hashlib.sha256(canonical.encode()).hexdigest()[:16]

    async def decide(self, state: str, options: Sequence[str]) -> Choice[str]:
        if not options:
            raise ValueError("A decision needs at least one option")
        points = dict.fromkeys(options, 0)
        for intent, patterns in self._compiled:
            if intent in points:
                points[intent] += sum(1 for pattern in patterns if pattern.search(state))
        total = sum(points.values())
        probabilities = tuple(
            (option, points[option] / total if total else 1 / len(options)) for option in options
        )
        best = max(probabilities, key=lambda item: item[1])
        return Choice(best[0], best[1], probabilities, self.version)


class IntentBands(BaseModel):
    """At or above ``bind_at``: bind. Below ``refuse_below``: refuse. Between: escalate."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    bind_at: float = Field(default=0.8, gt=0, le=1)
    refuse_below: float = Field(default=0.34, ge=0, le=1)

    @model_validator(mode="after")
    def _ordered(self) -> IntentBands:
        if self.refuse_below > self.bind_at:
            raise ValueError("refuse_below must not exceed bind_at")
        return self


@dataclass(frozen=True, slots=True)
class IntentSelection:
    outcome: Literal["bind", "escalate", "refuse"]
    intent: str | None
    choice: Choice[str]

    def explain(self) -> str:
        ranked = ", ".join(f"{name}={p:.2f}" for name, p in self.choice.probabilities)
        return f"{self.outcome} {self.intent or '-'} ({ranked}; {self.choice.decider_version})"


async def select_intent(
    agent: AgentRecord, request: str, decider: Decider[str], bands: IntentBands
) -> IntentSelection:
    """Choose among the agent's declared intents only. A tie at the top always escalates,
    because a deterministic tie-break would hide the ambiguity."""
    options = [intent.name for intent in agent.intents]
    choice = await decider.decide(request, options)
    if choice.value not in options:
        raise ValueError(f"Decider returned undeclared intent {choice.value!r}")
    top = sorted((p for _, p in choice.probabilities), reverse=True)
    tied = len(top) > 1 and top[0] == top[1]
    if choice.probability < bands.refuse_below:
        return IntentSelection("refuse", None, choice)
    if choice.probability >= bands.bind_at and not tied:
        return IntentSelection("bind", choice.value, choice)
    return IntentSelection("escalate", None if tied else choice.value, choice)
