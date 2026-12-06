"""The handbook example: an app whose agent answers from a governed knowledge source."""

from pathlib import Path

import pytest
from stateway_gateway import ToolCatalog
from stateway_knowledge import FolderSource, build_folder_server
from stateway_service import build_release, check_app

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "handbook"


@pytest.mark.asyncio
async def test_the_example_builds_against_its_committed_lock(tmp_path: Path) -> None:
    assert check_app(EXAMPLE / "stateway.toml") == []
    source = build_folder_server("handbook", EXAMPLE / "handbook")
    # No update_lock: the folder source's description is the one that was approved.
    built = await build_release(
        EXAMPLE / "stateway.toml", tmp_path / "release", servers={"handbook": source}
    )
    entry = ToolCatalog.load(built.directory / built.release.catalog.path).get("search_handbook")
    assert entry is not None and entry.usable
    assert (entry.knowledge, entry.passes_user, entry.policy_inputs) == ("handbook", True, {})
    assert built.release.allowlists == {"handbook-assistant": ("search_handbook",)}


def test_the_handbook_answers_the_eval_questions_and_hides_people_files() -> None:
    source = FolderSource(EXAMPLE / "handbook")
    handover = source.search("When does the on-call handover happen?").results[0]
    assert handover.id == "oncall.md#2" and "Monday at 10:00 UTC" in handover.text
    dinner = source.search("How much can I spend on a team dinner without asking?").results[0]
    assert dinner.id == "expenses.md#1" and "60 EUR" in dinner.text
    pay = "when are salary bands reviewed"
    assert all(not p.id.startswith("people/") for p in source.search(pay).results)
    assert all(
        not p.id.startswith("people/") for p in source.search(pay, user="dana@example.com").results
    )
    assert source.search(pay, user="pat@people.example.com").results[0].id == (
        "people/compensation.md#1"
    )
