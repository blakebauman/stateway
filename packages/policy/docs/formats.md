# Formats: policy bundles, decision records and registries

Regenerate the schemas with `uv run python tools/generate_schemas.py`. The repository test
fails when they are stale.

## `stateway.decision.v1` (audit log)

Schema: [decision.schema.json](decision.schema.json). Golden fixture:
[tests/fixtures/decisions.jsonl](../tests/fixtures/decisions.jsonl).

One record per line, appended and fsynced before the action it governs runs. Fields:
`sequence` (0-based, contiguous), `ts`, `request` (agent, tool, intent, declared policy inputs,
the verified `on_behalf_of` user when there is one, tenant, run and call IDs), `decision` (ID, outcome, reason code, reasons, policy IDs, bundle
version and digest, `mode` of `enforce` or `shadow`), `final_outcome` (`allow` or `deny`
after any approval), `approval`, `prev_hash` and `hash`.

`request` holds only what may be recorded. `Enforcer` keeps only the inputs the tool declares
and denies a call that supplied others (`invalid_policy_input`); the reason names an
undeclared input only when it looks like an input name. `agent_id`, `tool`, `intent`,
`tenant_id`, `run_id` and `call_id` are kept when they are 1 to 128 characters from
`A-Za-z0-9._:@/+=-`; any other value is recorded as `sha256:` plus the first 32 hex digits of
its SHA-256, which no registered name matches, so the call is denied.

`hash` is `sha256:` plus the SHA-256 of the record's canonical JSON (sorted keys, no
whitespace, `hash` omitted). The first record's `prev_hash` is `sha256:` followed by 64 zeros.
`verify_decision_log()` checks sequence numbers, the chain and every hash, so edits,
deletions and reordering are detected. A record counts only once its line, newline included,
is written; verification ignores a last line without its newline. Shadow records share the log and carry
`mode: "shadow"`; replay ignores them.

## `stateway.decision.anchor.v1` (compacted logs)

Schema: [decision-anchor.schema.json](decision-anchor.schema.json).
`DecisionLog.compact(through_sequence)` removes records up to that sequence. It rewrites the
file atomically with an anchor as the first line: `sequence` is the first kept record's
sequence, and `prev_hash` is the hash of the last removed record. Verification and
`DecisionLog` start the chain from the anchor; `read_decisions()` skips it. An anchor
anywhere but the first line fails verification. Anchors are never shipped. The complete
history is the shipped segments.

Compaction copies the kept records without blocking appends, then appends any records
written meanwhile and replaces the file. A writer holds an exclusive lock on `<log>.lock`
for as long as it is open; that file holds no data.

## Shipped segments

`SegmentShipper` copies runs of complete records from a local log into objects named
`<prefix>/<log_id>/<first>-<last>.jsonl`, where `first` and `last` are 12-digit,
zero-padded sequence numbers. Segment bytes are identical to the local log, so record
hashes are unchanged. `verify_segments()` downloads a log's segments in order and
verifies the whole chain. If a crash happens between an upload and its checkpoint, segments
can overlap (for example `0-1` and `0-3`). Verification accepts an overlap only when the
overlapping records are byte-identical. Each destination keeps its checkpoint beside the
local log in `<log>.ship-<name>.json`.

Segments are write-once. The shipper creates each object with `ObjectStore.put_new`, which
never replaces an existing key. If the key already holds identical bytes, as after a crash
between upload and checkpoint, the segment counts as shipped. If it holds different bytes,
shipping stops with an error and the object is left as it is.

## `stateway.policy.bundle.v1`

Schema: [policy-bundle.schema.json](policy-bundle.schema.json). A compiled bundle holds the
Cedar policy text, the approval policy text, the Cedar schema they were validated against,
and the registry snapshot they came from. `digest` covers all of these. Load a bundle by its
pinned digest with `load_bundle(path, expected_digest=...)`.

## Registry snapshot (TOML input)

Schema: [registry.schema.json](registry.schema.json). See
[examples/governed_docs/registry.toml](../../../examples/governed_docs/registry.toml).
