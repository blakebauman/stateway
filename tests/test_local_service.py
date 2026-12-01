"""The local central-mode provisioner writes a config the service accepts."""

import hashlib
import json
import os
import stat
import tomllib
from pathlib import Path

from stateway_gateway import ToolCatalog
from stateway_policy import load_bundle
from stateway_service import ServiceConfig

from tools.local_service import provision


def test_provisioned_config_pins_what_it_ships_and_keeps_tokens(tmp_path: Path) -> None:
    provision(tmp_path)
    config = tmp_path / "config"
    service = ServiceConfig.model_validate(
        tomllib.loads((config / "service.toml").read_text(encoding="utf-8"))
    )
    load_bundle(config / "policy-bundle.json", expected_digest=service.policy_bundle_digest)
    catalog_bytes = (config / "tool-catalog.json").read_bytes()
    assert service.catalog_digest == "sha256:" + hashlib.sha256(catalog_bytes).hexdigest()
    catalog = ToolCatalog.load(config / "tool-catalog.json")
    usable = {entry.name for entry in catalog.entries() if entry.usable}
    assert usable == {"list_docs", "read_doc", "write_doc"}, "delete_doc stays disabled"

    tokens = json.loads((tmp_path / "tokens.json").read_text(encoding="utf-8"))
    assert stat.S_IMODE(os.stat(tmp_path / "tokens.json").st_mode) == 0o600
    env = (tmp_path / "stateway.env").read_text(encoding="utf-8")
    assert all(token not in env for token in tokens.values()), "only hashes in the env file"
    for subject, token in tokens.items():
        assert f"{hashlib.sha256(token.encode()).hexdigest()}={subject}" in env

    provision(tmp_path)
    assert json.loads((tmp_path / "tokens.json").read_text(encoding="utf-8")) == tokens
