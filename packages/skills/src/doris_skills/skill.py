"""Load, validate and lint SKILL.md skill folders."""

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import yaml

__all__ = [
    "Skill",
    "SkillError",
    "SkillIssue",
    "file_digest",
    "lint_skill",
    "load_skill",
    "split_frontmatter",
]

_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_MAX_DESCRIPTION = 1024
_MAX_BODY_LINES = 500
_MAX_FILE_BYTES = 1 << 20
_MAX_FILES = 200


class SkillError(ValueError):
    """The folder is not a loadable skill."""


@dataclass(frozen=True, slots=True)
class SkillIssue:
    code: str
    severity: Literal["error", "warning"]
    message: str


@dataclass(frozen=True, slots=True)
class Skill:
    name: str
    description: str
    version: str
    body: str
    root: Path
    files: dict[str, str]
    digest: str
    extra: dict[str, object] = field(default_factory=dict)


def file_digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def split_frontmatter(text: str) -> tuple[dict[str, object], str]:
    """Split SKILL.md into its YAML frontmatter mapping and markdown body."""
    if not text.startswith("---\n"):
        raise SkillError("SKILL.md must start with YAML frontmatter delimited by ---")
    end = text.find("\n---\n", 4)
    if end < 0:
        raise SkillError("SKILL.md frontmatter is not closed")
    try:
        data = yaml.safe_load(text[4:end])
    except yaml.YAMLError:
        raise SkillError("SKILL.md frontmatter is not valid YAML") from None
    if not isinstance(data, dict) or not all(isinstance(key, str) for key in data):
        raise SkillError("SKILL.md frontmatter must be a mapping with string keys")
    return data, text[end + 5 :]


def load_skill(root: Path) -> Skill:
    """Read a skill folder. Errors raise; style problems are left to :func:`lint_skill`."""
    manifest = root / "SKILL.md"
    if not manifest.is_file():
        raise SkillError(f"{root.name}: missing SKILL.md")
    files: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise SkillError(f"{root.name}: symbolic links are not allowed in skills")
        if not path.is_file():
            continue
        data = path.read_bytes()
        if len(data) > _MAX_FILE_BYTES:
            raise SkillError(f"{root.name}: {path.name} exceeds the file size limit")
        files[path.relative_to(root).as_posix()] = file_digest(data)
        if len(files) > _MAX_FILES:
            raise SkillError(f"{root.name}: too many files")
    try:
        text = manifest.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise SkillError(f"{root.name}: SKILL.md must be UTF-8") from None
    meta, body = split_frontmatter(text)
    name, description = meta.pop("name", None), meta.pop("description", None)
    if not isinstance(name, str) or not _NAME.fullmatch(name) or len(name) > 64:
        raise SkillError(f"{root.name}: name must be lowercase words joined by hyphens")
    if name != root.name:
        raise SkillError(f"{root.name}: name {name!r} must match the folder name")
    if not isinstance(description, str) or not description.strip():
        raise SkillError(f"{name}: description is required")
    if len(description) > _MAX_DESCRIPTION:
        raise SkillError(f"{name}: description exceeds {_MAX_DESCRIPTION} characters")
    metadata = meta.get("metadata", {})
    version = metadata.get("version", "0") if isinstance(metadata, dict) else "0"
    if not isinstance(version, str) or not re.fullmatch(r"[0-9A-Za-z.+-]{1,32}", version):
        raise SkillError(f"{name}: metadata.version must be a short version string")
    canonical = "\n".join(f"{path} {sha}" for path, sha in sorted(files.items()))
    return Skill(
        name=name,
        description=" ".join(description.split()),
        version=version,
        body=body.strip(),
        root=root,
        files=files,
        digest=file_digest(canonical.encode()),
        extra=meta,
    )


def lint_skill(skill: Skill) -> list[SkillIssue]:
    """Checks for skills that agents can follow reliably. Warnings do not block publishing."""
    issues: list[SkillIssue] = []
    lines = skill.body.splitlines()
    if not lines:
        issues.append(SkillIssue("S001", "error", "The skill body is empty"))
    if len(lines) > _MAX_BODY_LINES:
        issues.append(
            SkillIssue("S002", "warning", f"Body has {len(lines)} lines; keep it under 500")
        )
    if not any(re.match(r"^\s*\d+\.\s", line) for line in lines):
        issues.append(SkillIssue("S003", "warning", "Use numbered steps"))
    if not any(re.match(r"^#+\s.*\b(error|fail|recover)", line, re.I) for line in lines):
        issues.append(SkillIssue("S004", "warning", "Add a section on errors and recovery"))
    return issues
