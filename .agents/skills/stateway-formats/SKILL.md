---
name: stateway-formats
description: Add or change a versioned stateway format, trace event or JSON Schema, including decision records, policy bundles, skill bundles, the gateway catalog and recordings.
---

# Versioned formats

Every versioned format is a Pydantic model registered in `schemas()` in
`tools/generate_schemas.py`, which writes the JSON Schema into the owning package's `docs/`.
A change touches three things together:

1. the schema: run `uv run python tools/generate_schemas.py`; `tests/test_repository.py` runs it
   with `--check` and fails on stale output;
2. the entry in the owning package's `docs/formats.md`;
3. the golden fixture where records are produced: `packages/policy/tests/fixtures/decisions.jsonl`
   and `packages/telemetry/tests/fixtures/trace.jsonl`.

Records already written must still parse and verify. Adding an optional field with a default is
compatible. Renaming, removing or retyping a field, or changing how a hash or digest is computed,
needs a new version string (`v2`) and a reader for the old one. Decision records are hash
chained and bundles, manifests and catalog entries are content addressed, so even a field order or
serialization change can break verification.

Records hold only declared policy inputs, never prompts, model output, tool arguments or tool
results. Trace events in `packages/telemetry/src/stateway_telemetry/events.py` forbid unknown
fields and accept only identifiers, versions, counts and durations. Don't add a free-text field;
bound identifiers with `max_length`. The verified user belongs in decision records but never in
traces. OTel span attributes in `attributes.py` follow the published GenAI conventions, which
`test_attribute_names_match_the_published_conventions` checks.

When adding a new format, register its model in `generate_schemas.py`, add a `formats.md` entry,
add a golden fixture if the format is produced at runtime, and list it in the Formats section of
`AGENTS.md`. Run `uv run pytest tests/test_repository.py` and the owning package's tests.
