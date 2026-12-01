"""Ed25519 signatures over skill bundle digests (``stateway.skills.signature.v1``).

The digest pins *what* a bundle contains; a signature from a trusted key shows *who*
published it. The signature covers a domain-separation prefix and the digest, so it cannot
be replayed as a signature over anything else. Signing writes ``bundle-signature.json``
next to the manifest and leaves the bundle digest unchanged.
"""

import base64
import binascii
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Final, Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .skill import SkillError

__all__ = [
    "SIGNATURE_FILE",
    "SIGNATURE_SCHEMA",
    "BundleSignature",
    "generate_keypair",
    "load_private_key",
    "load_public_key",
    "sign_bundle_digest",
    "verify_bundle_signature",
]

SIGNATURE_SCHEMA: Final = "stateway.skills.signature.v1"
SIGNATURE_FILE: Final = "bundle-signature.json"
_DOMAIN = b"stateway.skills.signature.v1\n"


class BundleSignature(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)

    schema_: Literal["stateway.skills.signature.v1"] = Field(
        default=SIGNATURE_SCHEMA, alias="schema"
    )
    digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    key_id: str = Field(pattern=r"^[A-Za-z0-9._:-]{1,128}$")
    algorithm: Literal["ed25519"] = "ed25519"
    signature: str
    signed_at: datetime


def _message(digest: str) -> bytes:
    return _DOMAIN + digest.encode()


def sign_bundle_digest(
    root: Path, digest: str, key: Ed25519PrivateKey, key_id: str
) -> BundleSignature:
    """Sign a built bundle's digest and write the signature file into ``root``."""
    signature = BundleSignature(
        digest=digest,
        key_id=key_id,
        signature=base64.b64encode(key.sign(_message(digest))).decode(),
        signed_at=datetime.now(UTC),
    )
    (root / SIGNATURE_FILE).write_text(
        signature.model_dump_json(by_alias=True, indent=2) + "\n", encoding="utf-8"
    )
    return signature


def verify_bundle_signature(
    root: Path, digest: str, trusted_keys: Mapping[str, Ed25519PublicKey]
) -> BundleSignature:
    """Require a signature over ``digest`` from one of ``trusted_keys``."""
    path = root / SIGNATURE_FILE
    if not path.is_file() or path.is_symlink():
        raise SkillError("Skill bundle is not signed")
    try:
        signature = BundleSignature.model_validate_json(path.read_text(encoding="utf-8"))
        raw = base64.b64decode(signature.signature, validate=True)
    except ValidationError, binascii.Error, ValueError:
        raise SkillError("Skill bundle signature file is malformed") from None
    if signature.digest != digest:
        raise SkillError("Skill bundle signature covers a different digest")
    key = trusted_keys.get(signature.key_id)
    if key is None:
        raise SkillError(f"Skill bundle is signed by untrusted key {signature.key_id!r}")
    try:
        key.verify(raw, _message(digest))
    except InvalidSignature:
        raise SkillError("Skill bundle signature is invalid") from None
    return signature


def generate_keypair() -> tuple[Ed25519PrivateKey, Ed25519PublicKey]:
    key = Ed25519PrivateKey.generate()
    return key, key.public_key()


def load_private_key(path: Path, *, password: bytes | None = None) -> Ed25519PrivateKey:
    key = serialization.load_pem_private_key(path.read_bytes(), password=password)
    if not isinstance(key, Ed25519PrivateKey):
        raise SkillError("Signing keys must be Ed25519")
    return key


def load_public_key(path: Path) -> Ed25519PublicKey:
    key = serialization.load_pem_public_key(path.read_bytes())
    if not isinstance(key, Ed25519PublicKey):
        raise SkillError("Trusted keys must be Ed25519")
    return key
