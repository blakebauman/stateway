"""Build digest-pinned skill bundles and load them for progressive disclosure."""

import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .promotion import PromotionRecord, Tier
from .skill import Skill, SkillError, file_digest, split_frontmatter

__all__ = ["BundleManifest", "BundleSkill", "SkillBundle", "SkillSummary", "build_bundle"]

MANIFEST = "bundle-manifest.json"


class BundleSkill(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    description: str
    version: str
    digest: str
    tier: Tier
    files: dict[str, str]
    promotion: PromotionRecord


class BundleManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    schema_: Literal["stateway.skills.bundle.v1"] = Field(
        default="stateway.skills.bundle.v1", alias="schema"
    )
    skills: tuple[BundleSkill, ...]

    def digest(self) -> str:
        canonical = json.dumps(
            self.model_dump(mode="json", by_alias=True), sort_keys=True, separators=(",", ":")
        )
        return file_digest(canonical.encode())


@dataclass(frozen=True, slots=True)
class SkillSummary:
    """What the model sees before a skill is invoked: about a hundred tokens."""

    name: str
    description: str
    version: str
    tier: Tier


def build_bundle(entries: list[tuple[Skill, PromotionRecord]], out: Path) -> str:
    """Copy promoted skills into ``out`` with a manifest. Returns the bundle digest."""
    if out.exists() and any(out.iterdir()):
        raise SkillError("Bundle output directory must be empty")
    names = [skill.name for skill, _ in entries]
    if len(names) != len(set(names)):
        raise SkillError("Skill names in a bundle must be unique")
    skills: list[BundleSkill] = []
    for skill, record in sorted(entries, key=lambda entry: entry[0].name):
        for relative in skill.files:
            target = out / "skills" / skill.name / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(skill.root / relative, target)
        skills.append(
            BundleSkill(
                name=skill.name,
                description=skill.description,
                version=skill.version,
                digest=skill.digest,
                tier=record.tier,
                files=skill.files,
                promotion=record,
            )
        )
    manifest = BundleManifest(skills=tuple(skills))
    (out / MANIFEST).write_text(
        manifest.model_dump_json(by_alias=True, indent=2) + "\n", encoding="utf-8"
    )
    return manifest.digest()


class SkillBundle:
    """A verified bundle. Bodies are read only when a skill is invoked."""

    def __init__(self, root: Path, manifest: BundleManifest, digest: str) -> None:
        self.root = root
        self.manifest = manifest
        self.digest = digest
        self._skills = {skill.name: skill for skill in manifest.skills}

    @classmethod
    def load(cls, root: Path, *, expected_digest: str) -> SkillBundle:
        """Refuse the bundle unless its manifest and every file match the pinned digest."""
        manifest = BundleManifest.model_validate_json((root / MANIFEST).read_text(encoding="utf-8"))
        digest = manifest.digest()
        if digest != expected_digest:
            raise SkillError("Skill bundle digest does not match the pinned digest")
        for skill in manifest.skills:
            for relative, expected in skill.files.items():
                path = root / "skills" / skill.name / relative
                if path.is_symlink() or file_digest(path.read_bytes()) != expected:
                    raise SkillError(f"Skill bundle file changed: {skill.name}/{relative}")
        return cls(root, manifest, digest)

    def summaries(self, allowed: tuple[str, ...] | None = None) -> list[SkillSummary]:
        return [
            SkillSummary(skill.name, skill.description, skill.version, skill.tier)
            for skill in self.manifest.skills
            if allowed is None or skill.name in allowed or skill.tier == "always_on"
        ]

    def entry(self, name: str) -> BundleSkill | None:
        return self._skills.get(name)

    def body(self, name: str) -> str:
        """Read a skill body on invocation, re-checking its digest first."""
        skill = self._skills.get(name)
        if skill is None:
            raise SkillError(f"Unknown skill {name!r}")
        data = (self.root / "skills" / name / "SKILL.md").read_bytes()
        if file_digest(data) != skill.files["SKILL.md"]:
            raise SkillError(f"Skill {name!r} changed after the bundle was loaded")
        return split_frontmatter(data.decode("utf-8"))[1].strip()
