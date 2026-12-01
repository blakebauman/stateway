"""Provision a local central-mode deployment of the governed docs example.

Writes ``build/local/``: the compiled policy bundle, the tool catalog, the signed skills bundle,
``service.toml`` and the public keys under ``config/`` (mounted read-only at
``/etc/stateway``). The private keys stay on the host with mode 0600: an ES256 token signing
key in ``signing-key.pem`` and an Ed25519 skills signing key in ``skills-signing-key.pem``.
The service runs in ``jwt`` mode with the intent bound to the token; mint tokens with
``tools/local_token.py`` (``make token``). Existing keys are kept, so reprovisioning doesn't
invalidate tokens.

Usage: uv run python -m tools.local_service   (or `make serve`, which also starts the stack)
"""

import asyncio
import hashlib
import json
import os
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from stateway_gateway import McpClientConnection, ToolCatalog
from stateway_policy import (
    RegistrySnapshot,
    ToolPolicySpec,
    compile_bundle,
    load_registry,
    save_bundle,
)
from stateway_skills import (
    build_bundle,
    generate_keypair,
    lint_skill,
    load_private_key,
    load_skill,
    promote,
    sign_bundle_digest,
)

from examples.governed_docs.docs_server import SAMPLE_DOCUMENTS, build_docs_server

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "governed_docs"
OUT = ROOT / "build" / "local"
AGENT = "docs-assistant"
AGENT_SUBJECT = "local:agent"
APPROVER_SUBJECT = "local:approver"
ISSUER = "stateway-local"
AUDIENCE = "stateway-local"
KEY_ID = "local-1"
INTENT_CLAIM = "stateway_intent"
SKILLS_KEY_ID = "local-skills"


def _digest(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


async def _catalog(tools: Sequence[ToolPolicySpec], path: Path) -> None:
    """Discover the docs server's tools the way the gateway will see them over HTTP, then
    enable the ones the registry declares. Everything else, such as delete_doc, stays off."""
    async with McpClientConnection(build_docs_server(dict(SAMPLE_DOCUMENTS))) as connection:
        catalog = ToolCatalog()
        catalog.discover("docs", await connection.list_tools())
    for tool in tools:
        catalog.enable(tool.name, owner="docs-team", policy_inputs=dict(tool.inputs))
    catalog.save(path)


def signing_key(out: Path) -> ec.EllipticCurvePrivateKey:
    """The local issuer's private key, created on first use with mode 0600."""
    path = out / "signing-key.pem"
    if path.exists():
        key = serialization.load_pem_private_key(path.read_bytes(), password=None)
        if not isinstance(key, ec.EllipticCurvePrivateKey):
            raise ValueError(f"{path} is not an EC private key")
        return key
    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    _write_private(path, pem)
    return key


def _write_private(path: Path, pem: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(pem)


def _skills_key(out: Path) -> Ed25519PrivateKey:
    """The local skills publisher's key, created on first use with mode 0600."""
    path = out / "skills-signing-key.pem"
    if path.exists():
        return load_private_key(path)
    key, _ = generate_keypair()
    pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    _write_private(path, pem)
    return key


def _skills_bundle(registry: RegistrySnapshot, out: Path, config: Path) -> str:
    """Promote the example's skills, bundle them and sign the bundle. Returns its digest."""
    record = registry.agent(AGENT)
    if record is None:
        raise RuntimeError(f"The example registry has no {AGENT}")
    entries = []
    for name in record.skills:
        skill = load_skill(EXAMPLE / "skills" / name)
        if any(issue.severity == "error" for issue in lint_skill(skill)):
            raise RuntimeError(f"Skill {name} fails lint")
        entries.append((skill, promote(skill, "domain", approved_by=("docs-lead",))))
    root = config / "skills-bundle"
    shutil.rmtree(root, ignore_errors=True)
    digest = build_bundle(entries, root)
    key = _skills_key(out)
    sign_bundle_digest(root, digest, key, SKILLS_KEY_ID)
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    (config / "skills-signing.pub.pem").write_bytes(public)
    return digest


def _jwks(key: ec.EllipticCurvePrivateKey) -> str:
    public = json.loads(jwt.algorithms.ECAlgorithm.to_jwk(key.public_key()))
    return json.dumps({"keys": [public | {"kid": KEY_ID, "alg": "ES256", "use": "sig"}]}, indent=2)


def _service_toml(bundle_digest: str, catalog_digest: str, skills_digest: str) -> str:
    return f"""# Generated by tools/local_service.py for local use. Paths are inside the container.
tenant_id = "local"
policy_bundle = "/etc/stateway/policy-bundle.json"
policy_bundle_digest = "{bundle_digest}"
catalog = "/etc/stateway/tool-catalog.json"
catalog_digest = "{catalog_digest}"
decision_log = "/var/lib/stateway/decisions.jsonl"
trace_log = "/var/lib/stateway/trace.jsonl"
approvals_db = "/var/lib/stateway/approvals.db"
approval_timeout_seconds = 120

[servers]
docs = "http://docs:8081/mcp"

[allowlists]
{AGENT} = ["list_docs", "read_doc", "write_doc"]

[identities]
"{AGENT_SUBJECT}" = "{AGENT}"

[approvers]
"{APPROVER_SUBJECT}" = "Local approver"

[shipping]
destination = "file:///var/lib/stateway/segments"
log_id = "local"
interval_seconds = 10

[revoked]
agents = []
tools = []

[skills]
bundle = "/etc/stateway/skills-bundle"
bundle_digest = "{skills_digest}"
trusted_keys = {{ {SKILLS_KEY_ID} = "/etc/stateway/skills-signing.pub.pem" }}

[auth]
mode = "jwt"
jwks_file = "/etc/stateway/jwks.json"
issuer = "{ISSUER}"
audience = "{AUDIENCE}"
intent_claim = "{INTENT_CLAIM}"
"""


def provision(out: Path) -> None:
    """Write the bundles, catalog, config and public keys under ``out``, and create the
    private signing keys there on first use."""
    config = out / "config"
    config.mkdir(parents=True, exist_ok=True)
    registry = load_registry(EXAMPLE / "registry.toml")
    bundle, catalog = config / "policy-bundle.json", config / "tool-catalog.json"
    asyncio.run(_catalog(registry.tools, catalog))
    compiled = compile_bundle(registry)
    save_bundle(compiled, bundle)
    (config / "jwks.json").write_text(_jwks(signing_key(out)), encoding="utf-8")
    skills_digest = _skills_bundle(registry, out, config)
    # The policy and skills bundles are pinned by their content digests; the catalog by its
    # file's SHA-256. The skills bundle is also signed.
    toml = _service_toml(compiled.digest, _digest(catalog), skills_digest)
    (config / "service.toml").write_text(toml, encoding="utf-8")


def main() -> int:
    provision(OUT)
    print("Provisioned build/local/. Mint tokens with `make token ARGS=...`.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
