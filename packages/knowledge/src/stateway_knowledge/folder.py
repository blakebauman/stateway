"""Keyword search over a folder of Markdown and text files.

The index lives in memory and is rebuilt when a file changes. Nothing is written anywhere.
An ``access.toml`` in the folder can limit paths to users.
"""

import math
import re
import time
import tomllib
from collections import Counter
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from .results import Passage, SearchResults

__all__ = ["ACCESS_FILE", "AccessRule", "FolderSource"]

ACCESS_FILE = "access.toml"
_SUFFIXES = {".md", ".markdown", ".txt"}
_MAX_FILE_BYTES = 1024 * 1024
_MAX_FILES = 5000
_PASSAGE_CHARS = 1500
_RESCAN_SECONDS = 2.0
_HEADING = re.compile(r"^#{1,6}\s+(.*\S)\s*$")
_WORD = re.compile(r"[a-z0-9]+")
# Words a question carries that say nothing about its subject. In a small folder they are
# not common enough for ranking to discount them on its own.
_FILLER = frozenset(
    "a about an and any are as at be by can could do does for from had has have how i if in "
    "is it its me much my of on or our should so that the their there this to was we what "
    "when where which who why will with without would you your".split()
)
# BM25 with the usual constants.
_K1, _B = 1.5, 0.75


class AccessRule(BaseModel):
    """Files matching ``paths`` are shown only to ``users``. In both, ``*`` matches any
    run of characters, ``/`` included."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    paths: tuple[str, ...] = Field(min_length=1)
    users: tuple[str, ...] = Field(min_length=1)


class _Access(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rules: tuple[AccessRule, ...] = ()


@dataclass(frozen=True, slots=True)
class _Indexed:
    passage: Passage
    path: str
    words: Counter[str]
    length: int


class FolderSource:
    """Search the text files under ``root``. Links are never followed, so the source can't
    be pointed outside its folder."""

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()
        if not self._root.is_dir():
            raise ValueError(f"{root} is not a directory")
        self._stamp: tuple[tuple[str, int, int], ...] | None = None
        self._checked = 0.0
        self._passages: list[_Indexed] = []
        self._rules: tuple[AccessRule, ...] = ()
        self._refresh(force=True)

    @property
    def documents(self) -> int:
        return len({item.path for item in self._passages})

    def search(self, query: str, *, user: str | None = None, limit: int = 5) -> SearchResults:
        """The passages that best match ``query`` among the files ``user`` may see. A file
        under an access rule is hidden from a call that names no user."""
        self._refresh()
        words = _WORD.findall(query.lower())
        terms = [word for word in words if word not in _FILLER] or words
        visible = [item for item in self._passages if self._visible(item.path, user)]
        if not terms or not visible:
            return SearchResults()
        average = sum(item.length for item in visible) / len(visible)
        scored: list[tuple[float, int]] = []
        for index, item in enumerate(visible):
            score = 0.0
            for term in set(terms):
                count = item.words.get(term, 0)
                if not count:
                    continue
                holding = sum(1 for other in visible if term in other.words)
                rarity = math.log(1 + (len(visible) - holding + 0.5) / (holding + 0.5))
                weight = count * (_K1 + 1) / (count + _K1 * (1 - _B + _B * item.length / average))
                score += rarity * weight
            if score > 0:
                scored.append((score, index))
        # Ties keep file order, so the same folder and query always answer the same.
        scored.sort(key=lambda pair: (-pair[0], pair[1]))
        top = scored[: max(1, min(limit, 20))]
        return SearchResults(results=tuple(visible[index].passage for _, index in top))

    def _visible(self, path: str, user: str | None) -> bool:
        governing = [
            rule
            for rule in self._rules
            if any(fnmatchcase(path, pattern) for pattern in rule.paths)
        ]
        if not governing:
            return True
        return user is not None and any(
            fnmatchcase(user, pattern) for rule in governing for pattern in rule.users
        )

    def _files(self) -> list[Path]:
        found: list[Path] = []
        for path in sorted(self._root.rglob("*")):
            if len(found) >= _MAX_FILES:
                break
            relative = path.relative_to(self._root)
            if any(part.startswith(".") for part in relative.parts):
                continue
            if path.is_symlink() or any(p.is_symlink() for p in path.parents if p != path):
                continue
            if path.suffix.lower() in _SUFFIXES and path.is_file():
                if path.stat().st_size <= _MAX_FILE_BYTES:
                    found.append(path)
        return found

    def _refresh(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._checked < _RESCAN_SECONDS:
            return
        self._checked = now
        files = self._files()
        access = self._root / ACCESS_FILE
        watched = [*files, access] if access.is_file() and not access.is_symlink() else files
        stamp = tuple((str(path), path.stat().st_mtime_ns, path.stat().st_size) for path in watched)
        if stamp == self._stamp:
            return
        rules: tuple[AccessRule, ...] = ()
        if access in watched:
            # Rules that can't be read hide everything: a typo must not publish a folder.
            try:
                rules = _Access.model_validate(tomllib.loads(access.read_text("utf-8"))).rules
            except OSError, ValueError:
                rules = (AccessRule(paths=("*",), users=("\x00",)),)
        passages: list[_Indexed] = []
        for path in files:
            try:
                text = path.read_text(encoding="utf-8")
            except OSError, UnicodeDecodeError:
                continue
            relative = path.relative_to(self._root).as_posix()
            for number, (title, body) in enumerate(_split(relative, text), 1):
                words = Counter(_WORD.findall(f"{title} {body}".lower()))
                passages.append(
                    _Indexed(
                        Passage(id=f"{relative}#{number}", title=title[:300], text=body),
                        relative,
                        words,
                        max(1, sum(words.values())),
                    )
                )
        self._passages, self._rules, self._stamp = passages, rules, stamp


def _split(path: str, text: str) -> list[tuple[str, str]]:
    """Passages of a document: one per heading, cut further where a section runs long."""
    document = path
    sections: list[tuple[str, list[str]]] = [(path, [])]
    for line in text.splitlines():
        heading = _HEADING.match(line) if path.endswith((".md", ".markdown")) else None
        if heading is not None:
            name = heading.group(1)
            if document == path:
                document = name
            title = name if name == document else f"{document}: {name}"
            sections.append((title, []))
        else:
            sections[-1][1].append(line)
    passages: list[tuple[str, str]] = []
    for title, lines in sections:
        piece = ""
        for paragraph in re.split(r"\n\s*\n", "\n".join(lines)):
            paragraph = paragraph.strip()
            if not paragraph:
                continue
            if piece and len(piece) + len(paragraph) + 2 > _PASSAGE_CHARS:
                passages.append((title, piece))
                piece = ""
            piece = f"{piece}\n\n{paragraph}" if piece else paragraph
            while len(piece) > _PASSAGE_CHARS:
                passages.append((title, piece[:_PASSAGE_CHARS]))
                piece = piece[_PASSAGE_CHARS:]
        if piece:
            passages.append((title, piece))
    return passages
