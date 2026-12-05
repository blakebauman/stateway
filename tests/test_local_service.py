"""The local central-mode provisioner writes a config the service accepts, and its tokens
verify with the published keys."""

import asyncio
import hashlib
import os
import stat
from pathlib import Path

import pytest
from stateway_gateway import ToolCatalog
from stateway_policy import load_bundle
from stateway_service import Caller, load_config
from stateway_service.config import _verifier

from tools.local_service import AGENT_SUBJECT, APPROVER_SUBJECT, provision
from tools.local_token import mint


def _local_config(tmp_path: Path) -> Path:
    """The generated service.toml with its container paths pointed at ``tmp_path``."""
    config = tmp_path / "config"
    text = (config / "service.toml").read_text(encoding="utf-8")
    local = config / "service.local.toml"
    local.write_text(text.replace("/etc/stateway/", f"{config}/"), encoding="utf-8")
    return local


def test_provisioned_config_pins_what_it_ships(tmp_path: Path) -> None:
    provision(tmp_path)
    service = load_config(_local_config(tmp_path))
    config = tmp_path / "config"
    load_bundle(
        config / "release" / "policy-bundle.json", expected_digest=service.policy_bundle_digest
    )
    catalog_bytes = (config / "release" / "tool-catalog.json").read_bytes()
    assert service.catalog_digest == "sha256:" + hashlib.sha256(catalog_bytes).hexdigest()
    catalog = ToolCatalog.load(config / "release" / "tool-catalog.json")
    usable = {entry.name for entry in catalog.entries() if entry.usable}
    assert usable == {"list_docs", "read_doc", "write_doc"}, "delete_doc stays disabled"
    key = tmp_path / "signing-key.pem"
    assert stat.S_IMODE(os.stat(key).st_mode) == 0o600
    assert "PRIVATE" not in (config / "jwks.json").read_text(encoding="utf-8")
    before = key.read_bytes()
    provision(tmp_path)
    assert key.read_bytes() == before, "reprovisioning keeps the signing key"


@pytest.mark.asyncio
async def test_minted_tokens_verify_with_the_published_keys(tmp_path: Path) -> None:
    await asyncio.to_thread(provision, tmp_path)
    verifier = _verifier(load_config(_local_config(tmp_path)).auth, {}, "local")

    async def caller(token: str) -> Caller:
        verified = await verifier.verify({"authorization": f"Bearer {token}"})
        assert verified is not None
        return verified

    agent = await caller(mint(tmp_path, intent="answer_question"))
    delegated = await caller(mint(tmp_path, intent="update_docs", user="dana@example.com"))
    approver = await caller(mint(tmp_path, approver=True))
    assert (agent.subject, agent.intent, agent.on_behalf_of) == (
        AGENT_SUBJECT,
        "answer_question",
        None,
    )
    assert (delegated.subject, delegated.on_behalf_of) == (AGENT_SUBJECT, "dana@example.com")
    assert (approver.subject, approver.intent) == (APPROVER_SUBJECT, None)
    with pytest.raises(ValueError, match="needs --intent"):
        mint(tmp_path)
