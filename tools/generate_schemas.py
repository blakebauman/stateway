"""Write the JSON Schema for every versioned stateway format, or check them with --check.

Usage: uv run python tools/generate_schemas.py [--check]
"""

import json
import sys
from pathlib import Path

from pydantic import BaseModel
from stateway_evals import EvalCases
from stateway_gateway import CatalogFile
from stateway_harness import Recording
from stateway_knowledge import SearchResults
from stateway_policy import DecisionAnchor, DecisionRecord, PolicyBundle, RegistrySnapshot
from stateway_runtime import run_event_adapter
from stateway_service import AppManifest, Release, ToolLock
from stateway_skills import BundleManifest, BundleSignature
from stateway_telemetry import trace_event_adapter

ROOT = Path(__file__).resolve().parents[1]


def _model(model: type[BaseModel], title: str) -> dict[str, object]:
    return {"title": title, **model.model_json_schema(by_alias=True)}


def schemas() -> dict[Path, dict[str, object]]:
    return {
        ROOT / "packages/telemetry/docs/trace.schema.json": {
            "title": "stateway.trace.v1",
            **trace_event_adapter.json_schema(by_alias=True),
        },
        ROOT / "packages/policy/docs/decision.schema.json": _model(
            DecisionRecord, "stateway.decision.v1"
        ),
        ROOT / "packages/policy/docs/decision-anchor.schema.json": _model(
            DecisionAnchor, "stateway.decision.anchor.v1"
        ),
        ROOT / "packages/policy/docs/policy-bundle.schema.json": _model(
            PolicyBundle, "stateway.policy.bundle.v1"
        ),
        ROOT / "packages/policy/docs/registry.schema.json": _model(
            RegistrySnapshot, "stateway policy registry snapshot"
        ),
        ROOT / "packages/skills/docs/bundle-manifest.schema.json": _model(
            BundleManifest, "stateway.skills.bundle.v1"
        ),
        ROOT / "packages/skills/docs/bundle-signature.schema.json": _model(
            BundleSignature, "stateway.skills.signature.v1"
        ),
        ROOT / "packages/gateway/docs/catalog.schema.json": _model(
            CatalogFile, "stateway.gateway.catalog.v1"
        ),
        ROOT / "packages/harness/docs/recording.schema.json": _model(
            Recording, "stateway.recording.v1"
        ),
        ROOT / "packages/service/docs/app.schema.json": _model(AppManifest, "stateway.app.v1"),
        ROOT / "packages/service/docs/lock.schema.json": _model(ToolLock, "stateway.lock.v1"),
        ROOT / "packages/service/docs/release.schema.json": _model(Release, "stateway.release.v1"),
        ROOT / "packages/evals/docs/evals.schema.json": _model(EvalCases, "stateway.evals.v1"),
        ROOT / "packages/knowledge/docs/knowledge.schema.json": _model(
            SearchResults, "stateway.knowledge.v1"
        ),
        ROOT / "packages/runtime/docs/run-event.schema.json": {
            "title": "stateway.run.v1",
            **run_event_adapter.json_schema(by_alias=True),
        },
    }


def render(schema: dict[str, object]) -> str:
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


def main(argv: list[str]) -> int:
    check = "--check" in argv
    stale: list[str] = []
    for path, schema in schemas().items():
        text = render(schema)
        if check:
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                stale.append(str(path.relative_to(ROOT)))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    if stale:
        print("Out-of-date schemas (run tools/generate_schemas.py):", *stale, sep="\n  ")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
