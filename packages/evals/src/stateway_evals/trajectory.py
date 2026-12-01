"""Trajectory grading: did the agent use the right tools in the right order?"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

__all__ = ["TrajectoryGrade", "grade_trajectory"]


@dataclass(frozen=True, slots=True)
class TrajectoryGrade:
    score: float
    passed: bool
    missing: tuple[str, ...]
    unexpected: tuple[str, ...]


def _lcs(left: Sequence[str], right: Sequence[str]) -> list[str]:
    table = [[0] * (len(right) + 1) for _ in range(len(left) + 1)]
    for i, a in enumerate(left):
        for j, b in enumerate(right):
            table[i + 1][j + 1] = (
                table[i][j] + 1 if a == b else max(table[i][j + 1], table[i + 1][j])
            )
    common: list[str] = []
    i, j = len(left), len(right)
    while i and j:
        if left[i - 1] == right[j - 1]:
            common.append(left[i - 1])
            i, j = i - 1, j - 1
        elif table[i - 1][j] >= table[i][j - 1]:
            i -= 1
        else:
            j -= 1
    return common[::-1]


def _difference(items: Sequence[str], remove: Sequence[str]) -> tuple[str, ...]:
    remaining = list(remove)
    out: list[str] = []
    for item in items:
        if item in remaining:
            remaining.remove(item)
        else:
            out.append(item)
    return tuple(out)


def grade_trajectory(
    expected: Sequence[str],
    actual: Sequence[str],
    *,
    mode: Literal["exact", "in_order"] = "in_order",
) -> TrajectoryGrade:
    """Score in [0, 1]. ``in_order`` rewards the expected calls appearing in order and
    penalizes extra calls; ``exact`` passes only on an identical sequence."""
    common = _lcs(expected, actual)
    missing = _difference(expected, common)
    unexpected = _difference(actual, common)
    if not expected and not actual:
        return TrajectoryGrade(1.0, True, (), ())
    score = 2 * len(common) / (len(expected) + len(actual))
    passed = list(expected) == list(actual) if mode == "exact" else not missing
    return TrajectoryGrade(round(score, 6), passed, missing, unexpected)
