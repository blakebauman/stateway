"""``python -m stateway_skills``: generate keys, sign and verify skill bundles.

    python -m stateway_skills keygen --private signing.pem --public signing.pub.pem
    python -m stateway_skills sign BUNDLE_DIR --key signing.pem --key-id skills-2026
    python -m stateway_skills verify BUNDLE_DIR --trust skills-2026=signing.pub.pem

Private keys are written with mode 0600 and can be encrypted with the passphrase in
``STATEWAY_SIGNING_KEY_PASSPHRASE``.
"""

import argparse
import os
import sys
from pathlib import Path

from cryptography.hazmat.primitives import serialization

from .bundle import SkillBundle, read_manifest_digest
from .signing import (
    generate_keypair,
    load_private_key,
    load_public_key,
    sign_bundle_digest,
)
from .skill import SkillError


def _passphrase() -> bytes | None:
    value = os.environ.get("STATEWAY_SIGNING_KEY_PASSPHRASE")
    return value.encode() if value else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m stateway_skills")
    commands = parser.add_subparsers(dest="command", required=True)
    keygen = commands.add_parser("keygen", help="Create an Ed25519 signing key pair")
    keygen.add_argument("--private", type=Path, required=True)
    keygen.add_argument("--public", type=Path, required=True)
    sign = commands.add_parser("sign", help="Sign a built bundle")
    sign.add_argument("bundle", type=Path)
    sign.add_argument("--key", type=Path, required=True)
    sign.add_argument("--key-id", required=True)
    verify = commands.add_parser("verify", help="Verify a bundle's files and signature")
    verify.add_argument("bundle", type=Path)
    verify.add_argument("--trust", action="append", required=True, metavar="KEY_ID=PATH")
    verify.add_argument("--digest", help="Also require this pinned digest")
    args = parser.parse_args(argv)
    try:
        if args.command == "keygen":
            private, public = generate_keypair()
            passphrase = _passphrase()
            encryption: serialization.KeySerializationEncryption = (
                serialization.BestAvailableEncryption(passphrase)
                if passphrase
                else serialization.NoEncryption()
            )
            pem = private.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, encryption
            )
            descriptor = os.open(args.private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(pem)
            args.public.write_bytes(
                public.public_bytes(
                    serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
                )
            )
            print(f"Wrote {args.private} (private, 0600) and {args.public}")
        elif args.command == "sign":
            digest = read_manifest_digest(args.bundle)
            key = load_private_key(args.key, password=_passphrase())
            signature = sign_bundle_digest(args.bundle, digest, key, args.key_id)
            print(f"Signed {signature.digest} with {signature.key_id}")
        else:
            trusted = {}
            for item in args.trust:
                key_id, _, path = item.partition("=")
                if not key_id or not path:
                    parser.error("--trust takes KEY_ID=PATH")
                trusted[key_id] = load_public_key(Path(path))
            bundle = SkillBundle.load(
                args.bundle, expected_digest=args.digest, trusted_keys=trusted
            )
            print(f"Verified {bundle.digest} ({len(bundle.manifest.skills)} skills)")
    except (SkillError, OSError, ValueError) as error:
        print(f"stateway_skills: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
