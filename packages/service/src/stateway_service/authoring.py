"""Authoring under ``stateway dev``: read and write the app's files, check it and rebuild it.

This exists only in ``stateway dev``. ``stateway serve`` never constructs it, so a deployment
has no route that edits an app (ADR-0011). It edits the files in the app directory and
nothing else; the developer reviews and commits the result.
"""

import asyncio
import json
import os
import re
import tempfile
import tomllib
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Literal

from mcp.server.mcpserver import MCPServer
from stateway_evals import EVALS_SCHEMA, EvalCase, EvalCases
from stateway_policy import (
    PolicyDecisionPoint,
    ReplayReport,
    compile_bundle,
    load_registry,
    recent_decisions,
    replay,
)

from .manifest import LOCK_NAME, load_manifest
from .release import BuildError, ToolReport, check_app, offered_tools

__all__ = ["AppFile", "Authoring", "AuthoringError", "Rebuilt"]

_SKILL_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_SKILL_FILE = "SKILL.md"
_EVIDENCE_DIR = "evidence"


class AuthoringError(Exception):
    """A file request that can't be served. ``code`` is the error the route answers with."""

    def __init__(self, code: Literal["not_found", "not_editable", "no_evals_file"]) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class AppFile:
    path: str
    """Relative to the app directory, with forward slashes."""
    kind: Literal["manifest", "registry", "skill", "evals", "lock"]
    editable: bool


@dataclass(frozen=True, slots=True)
class Rebuilt:
    release_digest: str
    restart_for: tuple[str, ...]
    """Settings the rebuild changed that only a restart of ``stateway dev`` applies."""


def _toml(value: str | tuple[str, ...]) -> str:
    """A TOML basic string, or an array of them. JSON's escapes are TOML's, bar DEL."""
    if isinstance(value, tuple):
        return "[" + ", ".join(_toml(item) for item in value) + "]"
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007F")


def _case_table(case: EvalCase) -> str:
    """One ``[[cases]]`` table, with fields at their defaults left out."""
    fields = case.model_dump(exclude_defaults=True)
    order = ("id", "agent", "skill", "intent", "user", "prompt", "mode")
    lists = ("expected_tools", "allowed_tools", "expected_denied", "answer_contains")
    lines = ["[[cases]]"]
    lines += [f"{name} = {_toml(fields[name])}" for name in (*order, *lists) if name in fields]
    return "\n".join(lines) + "\n"


class Authoring:
    """The app's files, and a way to rebuild the running release from them."""

    def __init__(
        self,
        manifest_path: Path,
        rebuild: Callable[[bool], Awaitable[Rebuilt]],
        *,
        subject: str,
        servers: Mapping[str, str | MCPServer] | None = None,
    ) -> None:
        self.manifest_path = manifest_path
        self._servers = servers
        self.subject = subject
        """The one verified subject that may use the authoring routes."""
        self._rebuild = rebuild
        self._building = asyncio.Lock()

    @property
    def root(self) -> Path:
        return self.manifest_path.parent

    def _inside(self, relative: Path) -> str | None:
        """``relative`` as a path under the app directory, or None when it leaves it."""
        if relative.is_absolute():
            return None
        resolved = (self.root / relative).resolve()
        try:
            return resolved.relative_to(self.root.resolve()).as_posix()
        except ValueError:
            return None

    def _skills_dir(self) -> str | None:
        try:
            manifest = load_manifest(self.manifest_path)
        except OSError, ValueError:
            return None
        return self._inside(manifest.skills_dir) if manifest.skills_dir is not None else None

    def files(self) -> list[AppFile]:
        """The manifest, the registry, each skill, the eval cases and the tool lock. A
        manifest that doesn't load lists only itself and the lock, so it can be fixed."""
        found = [AppFile(self.manifest_path.name, "manifest", editable=True)]
        try:
            manifest = load_manifest(self.manifest_path)
        except OSError, ValueError:
            manifest = None
        if manifest is not None:
            registry = self._inside(manifest.registry)
            if registry is not None and (self.root / registry).is_file():
                found.append(AppFile(registry, "registry", editable=True))
            skills = self._inside(manifest.skills_dir) if manifest.skills_dir else None
            if skills is not None and (self.root / skills).is_dir():
                for folder in sorted((self.root / skills).iterdir()):
                    skill = folder / _SKILL_FILE
                    # A link could point outside the app directory, so it is not listed.
                    if skill.is_file() and not skill.is_symlink() and not folder.is_symlink():
                        path = (PurePosixPath(skills) / folder.name / _SKILL_FILE).as_posix()
                        found.append(AppFile(path, "skill", editable=True))
            evals = self._inside(manifest.evals) if manifest.evals else None
            if evals is not None and (self.root / evals).is_file():
                if not (self.root / evals).is_symlink():
                    found.append(AppFile(evals, "evals", editable=True))
        if (self.root / LOCK_NAME).is_file():
            # The lock is the record of approved tool descriptions. A build rewrites it when
            # asked to; it is never typed by hand here.
            found.append(AppFile(LOCK_NAME, "lock", editable=False))
        return found

    def read(self, path: str) -> str:
        if path not in {file.path for file in self.files()}:
            raise AuthoringError("not_found")
        if (self.root / path).is_symlink() or self._inside(Path(path)) != path:
            raise AuthoringError("not_found")
        return (self.root / path).read_text(encoding="utf-8")

    def _new_skill(self, path: str) -> bool:
        skills = self._skills_dir()
        parts = PurePosixPath(path).parts
        return (
            skills is not None
            and len(parts) >= 2
            and parts[-1] == _SKILL_FILE
            and PurePosixPath(*parts[:-2]).as_posix() == PurePosixPath(skills).as_posix()
            and _SKILL_NAME.fullmatch(parts[-2]) is not None
            and len(parts[-2]) <= 64
        )

    def write(self, path: str, text: str) -> None:
        """Replace one of the app's files, or add a skill. The file is swapped in whole, so
        a crash never leaves half of it."""
        known = {file.path: file for file in self.files()}
        file = known.get(path)
        if file is None and not self._new_skill(path):
            raise AuthoringError("not_found")
        if file is not None and not file.editable:
            raise AuthoringError("not_editable")
        target = self.root / path
        if target.is_symlink() or self._inside(Path(path)) != path:
            raise AuthoringError("not_found")
        self._replace(target, text)

    def save_evidence(self, skill: str, text: str) -> tuple[str, bool]:
        """Write a skill's eval evidence where the manifest's ``[skills.<name>]`` entry names
        it with ``evidence``, or to ``evidence/<name>.json`` when it names none. Returns the
        path and whether the manifest names it; a build reads the file only when it does."""
        try:
            promotion = load_manifest(self.manifest_path).skills.get(skill)
        except OSError, ValueError:
            promotion = None
        if promotion is None or _SKILL_NAME.fullmatch(skill) is None:
            raise AuthoringError("not_found")
        named = promotion.evidence is not None
        path = self._inside(promotion.evidence or Path(_EVIDENCE_DIR) / f"{skill}.json")
        if path is None or (self.root / path).is_symlink() or (self.root / path).is_dir():
            raise AuthoringError("not_editable")
        if path in {file.path for file in self.files()}:
            # The manifest must not point evidence at one of the app's own sources.
            raise AuthoringError("not_editable")
        self._replace(self.root / path, text)
        return path, named

    @staticmethod
    def _replace(target: Path, text: str) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=target.parent, prefix=".stateway-")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(text)
            if target.exists():
                os.chmod(temporary, target.stat().st_mode & 0o777)
            else:
                os.chmod(temporary, 0o644)
            os.replace(temporary, target)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def check(self) -> list[str]:
        """What ``stateway check`` reports for the files as they are now."""
        return check_app(self.manifest_path)

    def replay(self, decision_log: Path, *, limit: int) -> ReplayReport:
        """Decide the newest ``limit`` recorded requests again under the policy the files on
        disk compile to, and report which outcomes would change. Nothing is written, and the
        policy in force is untouched. Raises :class:`BuildError` when the registry doesn't
        compile."""
        try:
            manifest = load_manifest(self.manifest_path)
            registry = self._inside(manifest.registry)
            if registry is None:
                raise ValueError("the registry is outside the app directory")
            candidate = PolicyDecisionPoint(compile_bundle(load_registry(self.root / registry)))
        except (OSError, ValueError) as error:
            raise BuildError([str(error)]) from None
        records = recent_decisions(decision_log, limit=limit)
        return replay(reversed(records), candidate)

    def eval_cases(self) -> EvalCases | None:
        """The cases in the file the manifest names with ``evals``, or None when it names
        none. Raises :class:`BuildError` when the file can't be read."""
        try:
            manifest = load_manifest(self.manifest_path)
            if manifest.evals is None:
                return None
            path = self._inside(manifest.evals)
            if path is None:
                raise ValueError(f"{manifest.evals} is outside the app directory")
            return EvalCases.load(self.root / path)
        except (OSError, ValueError) as error:
            raise BuildError([str(error)]) from None

    def evals_file(self) -> str | None:
        """The cases file the manifest names, inside the app directory, or None."""
        try:
            manifest = load_manifest(self.manifest_path)
        except OSError, ValueError:
            return None
        return self._inside(manifest.evals) if manifest.evals is not None else None

    def add_eval_case(self, case: EvalCase) -> str:
        """Append ``case`` to the cases file, leaving what is there as written, and return
        the file's path. Raises :class:`AuthoringError` when the manifest names no cases
        file, and :class:`BuildError` when the file with the case added would not load,
        such as a second case with the same id for the agent."""
        path = self.evals_file()
        if path is None:
            raise AuthoringError("no_evals_file")
        target = self.root / path
        if target.is_symlink() or target.is_dir():
            raise AuthoringError("not_editable")
        try:
            before = target.read_text(encoding="utf-8") if target.exists() else ""
        except (OSError, UnicodeDecodeError) as error:
            raise BuildError([f"{path}: {error}"]) from None
        start = before.rstrip("\n") + "\n\n" if before.strip() else f'format = "{EVALS_SCHEMA}"\n\n'
        text = start + _case_table(case)
        try:
            added = EvalCases.model_validate(tomllib.loads(text)).cases[-1]
        except ValueError as error:
            raise BuildError([f"{path}: {error}"]) from None
        if added != case:  # The file must hold exactly the case that was asked for.
            raise BuildError([f"{path}: the case could not be written as TOML"])
        self._replace(target, text)
        return path

    async def tools(self) -> ToolReport:
        """What each server offers now, against the manifest and the lock. Reads only."""
        return await offered_tools(self.manifest_path, servers=self._servers)

    async def rebuild(self, *, update_lock: bool) -> Rebuilt:
        """Build the files into the release ``stateway dev`` serves. One build at a time.
        Raises :class:`~stateway_service.release.BuildError` and changes nothing when the
        app can't be built."""
        async with self._building:
            return await self._rebuild(update_lock)
