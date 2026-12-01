"""Ed25519 signatures on skill bundles and the signing CLI."""

import json
import os
import stat
from pathlib import Path

import jsonschema
import pytest
from stateway_skills import (
    SIGNATURE_FILE,
    SkillBundle,
    SkillError,
    build_bundle,
    generate_keypair,
    load_skill,
    promote,
    sign_bundle_digest,
)
from stateway_skills.__main__ import main

SCHEMA = json.loads((Path(__file__).parents[1] / "docs/bundle-signature.schema.json").read_text())
SKILL = """---
name: answer
description: Answer from docs.
---
1. Read the doc.

## Errors

Say what failed.
"""


def built(tmp_path: Path) -> tuple[Path, str]:
    folder = tmp_path / "src" / "answer"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(SKILL)
    skill = load_skill(folder)
    root = tmp_path / "bundle"
    digest = build_bundle([(skill, promote(skill, "domain", approved_by=("lead",)))], root)
    return root, digest


def test_signed_bundle_loads_with_a_trusted_key_and_survives_rotation(tmp_path: Path) -> None:
    root, digest = built(tmp_path)
    old_private, old_public = generate_keypair()
    _, new_public = generate_keypair()
    signature = sign_bundle_digest(root, digest, old_private, "skills-2026")
    jsonschema.validate(json.loads((root / SIGNATURE_FILE).read_text()), SCHEMA)
    trusted = {"skills-2026": old_public, "skills-2027": new_public}
    bundle = SkillBundle.load(root, trusted_keys=trusted)
    assert bundle.digest == digest and bundle.signature == signature
    assert SkillBundle.load(root, expected_digest=digest, trusted_keys=trusted).signature


def test_untrusted_forged_or_retargeted_signatures_are_refused(tmp_path: Path) -> None:
    root, digest = built(tmp_path)
    private, public = generate_keypair()
    forger, _ = generate_keypair()
    with pytest.raises(SkillError, match="not signed"):
        SkillBundle.load(root, trusted_keys={"k": public})
    sign_bundle_digest(root, digest, private, "k")
    with pytest.raises(SkillError, match="untrusted key"):
        SkillBundle.load(root, trusted_keys={"other": public})
    sign_bundle_digest(root, digest, forger, "k")
    with pytest.raises(SkillError, match="invalid"):
        SkillBundle.load(root, trusted_keys={"k": public})
    sign_bundle_digest(root, digest, private, "k")
    data = json.loads((root / SIGNATURE_FILE).read_text())
    (root / SIGNATURE_FILE).write_text(json.dumps(data | {"digest": "sha256:" + "0" * 64}))
    with pytest.raises(SkillError, match="different digest"):
        SkillBundle.load(root, trusted_keys={"k": public})
    (root / SIGNATURE_FILE).write_text(json.dumps(data | {"signature": "not base64!"}))
    with pytest.raises(SkillError, match="malformed"):
        SkillBundle.load(root, trusted_keys={"k": public})


def test_tampered_manifest_breaks_the_signature(tmp_path: Path) -> None:
    root, digest = built(tmp_path)
    private, public = generate_keypair()
    sign_bundle_digest(root, digest, private, "k")
    manifest = root / "bundle-manifest.json"
    manifest.write_text(manifest.read_text().replace('"domain"', '"always_on"'))
    with pytest.raises(SkillError, match="different digest"):
        SkillBundle.load(root, trusted_keys={"k": public})


def test_loading_requires_a_pin_or_a_trusted_key(tmp_path: Path) -> None:
    root, _ = built(tmp_path)
    with pytest.raises(SkillError, match="Pin a bundle digest"):
        SkillBundle.load(root)


def test_cli_keygen_sign_verify(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root, digest = built(tmp_path)
    monkeypatch.setenv("STATEWAY_SIGNING_KEY_PASSPHRASE", "correct horse")
    private, public = tmp_path / "signing.pem", tmp_path / "signing.pub.pem"
    assert main(["keygen", "--private", str(private), "--public", str(public)]) == 0
    assert stat.S_IMODE(os.stat(private).st_mode) == 0o600
    assert b"ENCRYPTED" in private.read_bytes()
    assert main(["sign", str(root), "--key", str(private), "--key-id", "skills-2026"]) == 0
    trust = f"skills-2026={public}"
    assert main(["verify", str(root), "--trust", trust, "--digest", digest]) == 0
    assert main(["verify", str(root), "--trust", f"other={public}"]) == 1
    monkeypatch.setenv("STATEWAY_SIGNING_KEY_PASSPHRASE", "wrong")
    assert main(["sign", str(root), "--key", str(private), "--key-id", "skills-2026"]) == 1
