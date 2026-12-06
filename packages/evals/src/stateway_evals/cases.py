"""An app's eval cases as a file: ``stateway.evals.v1``."""

import tomllib
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .runner import GoldenCase

__all__ = ["EVALS_SCHEMA", "EvalCase", "EvalCases"]

EVALS_SCHEMA = "stateway.evals.v1"


class EvalCase(GoldenCase):
    """A golden case for one of an app's agents."""

    id: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=64)
    prompt: str = Field(min_length=1, max_length=4000)
    agent: str = Field(min_length=1, max_length=128)
    skill: str | None = Field(default=None, min_length=1, max_length=64)
    """The skill this case measures, when it measures one. An ablation runs the case with
    and without it."""
    user: str | None = Field(default=None, min_length=1, max_length=256)
    """The user the run acts for. Defaults to whoever runs the evals."""


class EvalCases(BaseModel):
    """The cases file an app manifest names with ``evals``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    format: Literal["stateway.evals.v1"]
    cases: tuple[EvalCase, ...] = ()

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        seen: set[tuple[str, str]] = set()
        for case in self.cases:
            key = (case.agent, case.id)
            if key in seen:
                raise ValueError(f"Agent {case.agent!r} has two cases named {case.id!r}")
            seen.add(key)
        return self

    @classmethod
    def load(cls, path: Path) -> EvalCases:
        with path.open("rb") as stream:
            return cls.model_validate(tomllib.load(stream))

    def by_agent(self) -> dict[str, tuple[EvalCase, ...]]:
        """The cases of each agent, in file order."""
        grouped: dict[str, list[EvalCase]] = {}
        for case in self.cases:
            grouped.setdefault(case.agent, []).append(case)
        return {agent: tuple(cases) for agent, cases in grouped.items()}
