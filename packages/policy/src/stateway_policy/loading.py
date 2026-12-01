"""Load registry snapshots from TOML and policy bundles from JSON."""

import tomllib
from pathlib import Path

from .cedar import PolicyBundle
from .registry import RegistrySnapshot

__all__ = ["load_bundle", "load_registry", "save_bundle"]


def load_registry(path: Path) -> RegistrySnapshot:
    """Read a registry snapshot. Validation errors name the offending field."""
    with path.open("rb") as stream:
        return RegistrySnapshot.model_validate(tomllib.load(stream))


def save_bundle(bundle: PolicyBundle, path: Path) -> None:
    path.write_text(bundle.model_dump_json(by_alias=True, indent=2) + "\n", encoding="utf-8")


def load_bundle(path: Path, *, expected_digest: str | None = None) -> PolicyBundle:
    """Load a bundle, refusing it when the pinned digest does not match."""
    bundle = PolicyBundle.model_validate_json(path.read_text(encoding="utf-8"))
    if expected_digest is not None and bundle.digest != expected_digest:
        raise ValueError("Policy bundle digest does not match the pinned digest")
    return bundle
