"""Verify that locked distributions were built by their expected source repository.

For each package in ``TRUSTED``, every wheel pinned in ``uv.lock`` is downloaded, checked
against its locked SHA-256 and then checked with ``gh attestation verify``. The attestation
must come from the named repository and workflow, built from the release tag of the locked
version. Downloads are only hashed and verified, never installed or run.

Usage: uv run python tools/verify_provenance.py   (needs the GitHub CLI, authenticated)
"""

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import tomllib
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True, slots=True)
class Source:
    repository: str
    workflow: str
    tag: str
    """The release tag for a version, with ``{version}`` replaced."""


TRUSTED = {
    # Python bindings for the official Cedar Rust crates (ADR-0001).
    "cedarpy": Source("k9securityio/cedar-py", ".github/workflows/CI.yml", "v{version}"),
}


@dataclass(frozen=True, slots=True)
class LockedWheel:
    package: str
    version: str
    url: str
    sha256: str

    @property
    def filename(self) -> str:
        return self.url.rsplit("/", 1)[-1]


def locked_wheels(lock: Path, packages: set[str]) -> list[LockedWheel]:
    """Every wheel ``uv.lock`` pins for the given packages. A package that isn't locked, or
    is locked without wheels, is an error: the check must never pass vacuously."""
    data = tomllib.loads(lock.read_text(encoding="utf-8"))
    wheels: list[LockedWheel] = []
    found: set[str] = set()
    for package in data.get("package", []):
        if package["name"] not in packages:
            continue
        found.add(package["name"])
        entries = package.get("wheels", [])
        if not entries:
            raise ValueError(f"{package['name']} is locked without wheels")
        for wheel in entries:
            algorithm, _, digest = wheel["hash"].partition(":")
            if algorithm != "sha256" or not digest:
                raise ValueError(f"{wheel['url']} has no SHA-256 in uv.lock")
            wheels.append(LockedWheel(package["name"], package["version"], wheel["url"], digest))
    if missing := packages - found:
        raise ValueError(f"Not locked: {sorted(missing)}")
    return wheels


def matches_lock(path: Path, sha256: str) -> bool:
    return hashlib.sha256(path.read_bytes()).hexdigest() == sha256


def verify(wheel: LockedWheel, directory: Path) -> str | None:
    """Return None when the wheel verifies, otherwise the reason it doesn't."""
    source = TRUSTED[wheel.package]
    path = directory / wheel.filename
    if not wheel.url.startswith("https://"):
        return "the locked URL isn't https"
    with urllib.request.urlopen(wheel.url, timeout=60) as response:  # noqa: S310 - https only
        path.write_bytes(response.read())
    if not matches_lock(path, wheel.sha256):
        return "the download doesn't match the SHA-256 in uv.lock"
    tag = source.tag.format(version=wheel.version)
    # Arguments are a fixed list built here; no shell is involved.
    result = subprocess.run(  # noqa: S603
        [
            shutil.which("gh") or "gh",
            "attestation",
            "verify",
            str(path),
            "--repo",
            source.repository,
            "--source-ref",
            f"refs/tags/{tag}",
            "--signer-workflow",
            f"{source.repository}/{source.workflow}",
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if result.returncode != 0:
        return (result.stderr or result.stdout).strip().splitlines()[-1]
    return None


def main() -> int:
    if shutil.which("gh") is None:
        print("verify_provenance: the GitHub CLI (gh) is required", file=sys.stderr)
        return 2
    wheels = locked_wheels(ROOT / "uv.lock", set(TRUSTED))
    report: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="stateway-provenance-") as scratch:
        for wheel in wheels:
            problem = verify(wheel, Path(scratch))
            report[wheel.filename] = "verified" if problem is None else f"FAILED: {problem}"
    print(json.dumps(report, indent=2))
    return 0 if all(status == "verified" for status in report.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
