"""SKILL.md loading, lint, eval-gated promotion and digest-pinned bundles."""

import json
from pathlib import Path

import jsonschema
import pytest
from stateway_skills import (
    EvalEvidence,
    PromotionError,
    SkillBundle,
    SkillError,
    build_bundle,
    lint_skill,
    load_skill,
    promote,
)

SCHEMA = json.loads((Path(__file__).parents[1] / "docs/bundle-manifest.schema.json").read_text())
GOOD = """---
name: {name}
description: Answer questions from the docs.
metadata:
  version: "1.2.0"
license: MIT
---
# Steps

1. Read the doc.
2. Answer.

## Errors

- If reading fails, say so.
"""


def make(root: Path, name: str = "answer", text: str | None = None) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(text if text is not None else GOOD.format(name=name))
    return folder


def test_load_valid_skill_keeps_unknown_frontmatter(tmp_path: Path) -> None:
    skill = load_skill(make(tmp_path))
    assert (skill.name, skill.version) == ("answer", "1.2.0")
    assert skill.extra["license"] == "MIT"
    assert skill.digest.startswith("sha256:") and lint_skill(skill) == []


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("no frontmatter", "frontmatter"),
        ("---\nname: other\ndescription: d\n---\nbody", "match the folder"),
        ("---\nname: answer\n---\nbody", "description is required"),
        ("---\nname: Answer_Skill\ndescription: d\n---\nbody", "lowercase"),
        ("---\n- a\n---\nbody", "mapping"),
    ],
)
def test_invalid_skills_are_rejected(tmp_path: Path, text: str, error: str) -> None:
    with pytest.raises(SkillError, match=error):
        load_skill(make(tmp_path, text=text))


def test_symlinks_are_rejected(tmp_path: Path) -> None:
    folder = make(tmp_path)
    (folder / "link").symlink_to(tmp_path)
    with pytest.raises(SkillError, match="symbolic"):
        load_skill(folder)


def test_lint_flags_unstructured_bodies(tmp_path: Path) -> None:
    skill = load_skill(make(tmp_path, text="---\nname: answer\ndescription: d\n---\nJust do it."))
    assert {issue.code for issue in lint_skill(skill)} == {"S003", "S004"}


def evidence(digest: str, **changes: object) -> EvalEvidence:
    values: dict[str, object] = {
        "skill": "answer",
        "skill_digest": digest,
        "suite": "s",
        "cases": 5,
        "pass_rate": 0.9,
        "ablation_win_rate": 0.7,
    }
    return EvalEvidence.model_validate(values | changes)


def test_promotion_gates(tmp_path: Path) -> None:
    skill = load_skill(make(tmp_path))
    with pytest.raises(PromotionError, match="approval"):
        promote(skill, "domain", approved_by=())
    assert promote(skill, "domain", approved_by=("lead",)).tier == "domain"
    with pytest.raises(PromotionError, match="requires eval evidence"):
        promote(skill, "core", approved_by=("lead",))
    with pytest.raises(PromotionError, match="different skill version"):
        promote(skill, "core", approved_by=("lead",), evidence=evidence("sha256:old"))
    with pytest.raises(PromotionError) as failed:
        promote(
            skill,
            "core",
            approved_by=("lead",),
            evidence=evidence(skill.digest, pass_rate=0.5, ablation_win_rate=None),
        )
    assert len(failed.value.reasons) == 2
    record = promote(skill, "core", approved_by=("lead",), evidence=evidence(skill.digest))
    assert record.evidence is not None and record.tier == "core"


def test_bundle_is_pinned_and_progressive(tmp_path: Path) -> None:
    answer = load_skill(make(tmp_path / "src", "answer"))
    helper = load_skill(make(tmp_path / "src", "helper"))
    digest = build_bundle(
        [
            (answer, promote(answer, "domain", approved_by=("a",))),
            (
                helper,
                promote(
                    helper,
                    "always_on",
                    approved_by=("a",),
                    evidence=evidence(helper.digest, skill="helper"),
                ),
            ),
        ],
        tmp_path / "bundle",
    )
    manifest = json.loads((tmp_path / "bundle/bundle-manifest.json").read_text())
    jsonschema.validate(manifest, SCHEMA)
    bundle = SkillBundle.load(tmp_path / "bundle", expected_digest=digest)
    assert [s.name for s in bundle.summaries(allowed=())] == ["helper"]
    assert {s.name for s in bundle.summaries(allowed=("answer",))} == {"answer", "helper"}
    assert bundle.body("answer").startswith("# Steps")
    with pytest.raises(SkillError, match="pinned digest"):
        SkillBundle.load(tmp_path / "bundle", expected_digest="sha256:other")
    (tmp_path / "bundle/skills/answer/SKILL.md").write_text("tampered")
    with pytest.raises(SkillError, match="changed"):
        bundle.body("answer")
    with pytest.raises(SkillError, match="changed"):
        SkillBundle.load(tmp_path / "bundle", expected_digest=digest)


def test_bundle_manifest_rejects_paths_outside_the_skill() -> None:
    from stateway_skills import BundleSkill

    with pytest.raises(ValueError, match="relative and normalized"):
        BundleSkill.model_validate(
            {
                "name": "answer",
                "description": "d",
                "version": "1",
                "digest": "sha256:x",
                "tier": "domain",
                "files": {"../../etc/passwd": "sha256:x"},
                "promotion": {
                    "tier": "domain",
                    "approved_by": ["a"],
                    "evidence": None,
                    "promoted_at": "2026-12-01T00:00:00Z",
                },
            }
        )
