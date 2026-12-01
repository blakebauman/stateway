"""System prompt composition with t-strings.

Skill names and descriptions come from bundles that other teams author, so they are
untrusted text. Template literals (PEP 750) keep the trusted prompt structure separate
from interpolated values, and :func:`render` sanitizes only the interpolations: they
cannot add lines, headings or fences to the prompt.
"""

import re
import unicodedata
from collections.abc import Sequence
from string.templatelib import Interpolation, Template

from stateway_skills import SkillSummary

__all__ = ["render", "system_prompt"]

_FENCE = re.compile(r"`{3,}|~{3,}")


def _clean(value: object, limit: int) -> str:
    text = "".join(
        " " if unicodedata.category(char).startswith(("C", "Z")) else char for char in str(value)
    )
    text = _FENCE.sub("'", " ".join(text.split()))
    return text if len(text) <= limit else text[: limit - 1] + "…"


def render(template: Template, *, limit: int = 1024) -> str:
    """Render a template, flattening each interpolated value to one bounded line."""
    parts: list[str] = []
    for item in template:
        if isinstance(item, Interpolation):
            value = format(item.value, item.format_spec) if item.format_spec else item.value
            parts.append(_clean(value, limit))
        else:
            parts.append(item)
    return "".join(parts)


def system_prompt(persona: str, intent: str, skills: Sequence[SkillSummary]) -> str:
    header = render(
        t"{persona}\n\n"
        t"This session is limited to the intent: {intent}. Tool calls outside it are denied "
        t"by policy; when that happens, explain the limitation instead of retrying.\n"
    )
    if not skills:
        return header
    lines = [render(t"- {skill.name}: {skill.description}") for skill in skills]
    return (
        header
        + "\nSkills are available. Call load_skill with a skill name to read its full "
        + "instructions before following them:\n"
        + "\n".join(lines)
        + "\n"
    )
