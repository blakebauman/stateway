"""The offline parts of tools/verify_provenance.py: what it checks, and that it can't pass empty."""

import hashlib
from pathlib import Path

import pytest

from tools.verify_provenance import ROOT, TRUSTED, locked_wheels, matches_lock


def test_every_trusted_package_is_locked_with_hashed_wheels() -> None:
    wheels = locked_wheels(ROOT / "uv.lock", set(TRUSTED))
    assert {wheel.package for wheel in wheels} == set(TRUSTED)
    assert all(wheel.url.startswith("https://") and len(wheel.sha256) == 64 for wheel in wheels)
    assert any("cp314-cp314-manylinux" in wheel.filename for wheel in wheels)


def test_a_missing_or_wheelless_package_is_an_error(tmp_path: Path) -> None:
    lock = tmp_path / "uv.lock"
    lock.write_text('version = 1\n[[package]]\nname = "cedarpy"\nversion = "1.0.0"\n')
    with pytest.raises(ValueError, match="without wheels"):
        locked_wheels(lock, {"cedarpy"})
    with pytest.raises(ValueError, match="Not locked"):
        locked_wheels(lock, {"other"})


def test_downloads_must_match_the_locked_hash(tmp_path: Path) -> None:
    wheel = tmp_path / "pkg.whl"
    wheel.write_bytes(b"wheel")
    assert matches_lock(wheel, hashlib.sha256(b"wheel").hexdigest())
    assert not matches_lock(wheel, hashlib.sha256(b"other").hexdigest())
