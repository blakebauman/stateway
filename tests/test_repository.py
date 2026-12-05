"""Repository-wide rules that every change must keep."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# Installed dependencies and build output, none of it committed.
_SKIPPED = {
    ".git",
    ".venv",
    "node_modules",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "dist",
    "build",
}


def _files() -> list[Path]:
    return [
        path
        for path in ROOT.rglob("*")
        if path.is_file() and not _SKIPPED.intersection(path.relative_to(ROOT).parts)
    ]


def test_no_third_party_notice_files() -> None:
    offenders = [
        path.relative_to(ROOT)
        for path in _files()
        if "NOTICE" in path.name.upper() or path.name.upper().endswith(".LICENSE")
    ]
    assert offenders == []


def test_only_project_license_files() -> None:
    licenses = sorted(path.relative_to(ROOT) for path in _files() if path.name == "LICENSE")
    expected = sorted(
        [Path("LICENSE")]
        + [
            path.parent.relative_to(ROOT) / "LICENSE"
            for path in ROOT.glob("packages/*/pyproject.toml")
        ]
    )
    assert licenses == expected
    original = (ROOT / "LICENSE").read_bytes()
    assert all((ROOT / path).read_bytes() == original for path in licenses)


def test_packages_follow_naming_and_layout() -> None:
    for manifest in ROOT.glob("packages/*/pyproject.toml"):
        project = tomllib.loads(manifest.read_text(encoding="utf-8"))["project"]
        name: str = project["name"]
        assert name.startswith("stateway-"), name
        assert project["license"] == "MIT" and project["requires-python"] == ">=3.14"
        package = manifest.parent / "src" / name.replace("-", "_")
        assert (package / "__init__.py").is_file() and (package / "py.typed").is_file()
        assert (manifest.parent / "README.md").is_file()
        assert (manifest.parent / "tests").is_dir()


def test_format_schemas_are_current() -> None:
    from tools.generate_schemas import main

    assert main(["--check"]) == 0
