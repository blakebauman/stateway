"""The folder source: what it indexes, how it ranks, and who sees which files."""

import os
import time
from pathlib import Path

import pytest
from mcp import Client
from stateway_knowledge import (
    USER_META,
    FolderSource,
    SearchResults,
    build_folder_server,
)

HANDBOOK = """# Handbook

Welcome to the team.

## On-call

The on-call rotation changes every Monday. Handovers happen at 10:00 UTC.

## Access

New hires request repository access in their first week.
"""


def folder(root: Path) -> Path:
    (root / "hr").mkdir(parents=True)
    (root / "handbook.md").write_text(HANDBOOK)
    (root / "notes.txt").write_text("# not a heading\n\nThe rotation calendar is in the wiki.")
    (root / "hr" / "salaries.md").write_text("# Salaries\n\nSalary bands are reviewed in March.")
    return root


def ids(results: SearchResults) -> list[str]:
    return [passage.id for passage in results.results]


def test_passages_follow_headings_and_the_best_match_comes_first(tmp_path: Path) -> None:
    source = FolderSource(folder(tmp_path))
    assert source.documents == 3
    found = source.search("when does the on-call rotation change")
    assert ids(found)[0] == "handbook.md#2"
    best = found.results[0]
    assert best.title == "Handbook: On-call"
    assert best.text.startswith("The on-call rotation changes every Monday.")
    # A text file has no headings: its first line is text, and its title is its path.
    (note,) = source.search("wiki calendar").results
    assert (note.id, note.title) == ("notes.txt#1", "notes.txt")
    assert note.text.startswith("# not a heading")
    # The same folder and query always answer the same, and limits are respected.
    assert source.search("rotation") == source.search("rotation")
    assert len(source.search("rotation the in", limit=1).results) == 1
    assert len(source.search("the", limit=0).results) == 1
    for nothing in ("", "   ", "zebra", "!!!"):
        assert source.search(nothing).results == ()


def test_long_sections_are_cut_into_passages_that_fit_the_format(tmp_path: Path) -> None:
    paragraphs = "\n\n".join(f"Paragraph {n} about quotas. " + "word " * 120 for n in range(8))
    (tmp_path / "long.md").write_text(f"# Quotas\n\n{paragraphs}\n\n" + "x" * 5000)
    found = FolderSource(tmp_path).search("quotas", limit=20)
    assert len(found.results) > 3
    assert all(len(passage.text) <= 1500 for passage in found.results)
    assert {passage.title for passage in found.results} == {"Quotas"}


def test_only_text_files_inside_the_folder_are_read(tmp_path: Path) -> None:
    root = folder(tmp_path / "kb")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("# Secret\n\nThe launch codes are zebra.")
    (root / "linked.md").symlink_to(outside / "secret.md")
    (root / "linked-dir").symlink_to(outside, target_is_directory=True)
    (root / ".hidden.md").write_text("zebra")
    (root / ".git").mkdir()
    (root / ".git" / "config.md").write_text("zebra")
    (root / "data.json").write_text('{"zebra": true}')
    (root / "binary.md").write_bytes(b"\xff\xfe zebra")
    (root / "huge.txt").write_text("zebra " * 200_000)
    source = FolderSource(root)
    assert source.search("zebra").results == ()
    assert source.documents == 3
    with pytest.raises(ValueError, match="not a directory"):
        FolderSource(tmp_path / "missing")


def test_access_rules_limit_files_to_people(tmp_path: Path) -> None:
    root = folder(tmp_path)
    (root / "access.toml").write_text(
        '[[rules]]\npaths = ["hr/*"]\nusers = ["*@hr.example.com", "lead@example.com"]\n'
    )
    source = FolderSource(root)
    query = "salary bands reviewed rotation"
    assert ids(source.search(query, user="pat@hr.example.com"))[0] == "hr/salaries.md#1"
    assert "hr/salaries.md#1" in ids(source.search(query, user="lead@example.com"))
    for outsider in (None, "dana@example.com", "pat@hr.example.com.evil.test", ""):
        seen = ids(source.search(query, user=outsider))
        assert seen and all(not passage.startswith("hr/") for passage in seen)
    # The rules file is never a document.
    assert source.search("rules paths users").results == ()


def test_unreadable_rules_hide_everything(tmp_path: Path) -> None:
    root = folder(tmp_path)
    for broken in ("[[rules]]\npaths = [", '[[rules]]\npaths = ["hr/*"]\n', "[[rule]]\nx = 1\n"):
        (root / "access.toml").write_text(broken)
        source = FolderSource(root)
        assert source.search("rotation", user="lead@example.com").results == ()


def test_changed_files_are_picked_up(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = FolderSource(folder(tmp_path))
    assert source.search("zebra").results == ()
    (tmp_path / "new.md").write_text("# Zoo\n\nThe zebra enclosure opens at nine.")
    # Within the rescan interval the old index answers; after it, the new one does.
    assert source.search("zebra").results == ()
    clock = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: clock + 10)
    assert ids(source.search("zebra")) == ["new.md#1"]
    (tmp_path / "new.md").unlink()
    monkeypatch.setattr(time, "monotonic", lambda: clock + 20)
    assert source.search("zebra").results == ()
    os.utime(tmp_path / "handbook.md")


@pytest.mark.asyncio
async def test_the_server_takes_the_user_from_the_call_and_never_from_an_argument(
    tmp_path: Path,
) -> None:
    root = folder(tmp_path)
    (root / "access.toml").write_text('[[rules]]\npaths = ["hr/*"]\nusers = ["pat@example.com"]\n')
    async with Client(build_folder_server("handbook", root)) as client:
        (tool,) = (await client.list_tools()).tools
        assert tool.name == "search_handbook"
        # Nothing about the user is in the schema a model sees.
        assert set(tool.input_schema["properties"]) == {"query", "limit"}

        async def search(meta: dict[str, object] | None, **extra: object) -> SearchResults:
            arguments = {"query": "salary bands reviewed", **extra}
            reply = await client.call_tool(
                "search_handbook",
                arguments,
                meta=meta,  # type: ignore[arg-type]
            )
            assert not reply.is_error
            return SearchResults.model_validate(reply.structured_content)

        assert (await search(None)).results == ()
        assert (await search({USER_META: "dana@example.com"})).results == ()
        assert (await search({USER_META: ["pat@example.com"]})).results == ()
        assert ids(await search({USER_META: "pat@example.com"})) == ["hr/salaries.md#1"]
    for name in ("Handbook", "hand-book", "", "9lives"):
        with pytest.raises(ValueError):
            build_folder_server(name, root)
