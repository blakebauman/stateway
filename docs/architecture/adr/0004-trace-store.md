# ADR-0004: Replace the old session journal with separate trace, decision and content records

**Status:** proposed, 2026-11-30

## Context

The earlier doris JSONL journal stored complete messages and tool results, and it modelled
branching and forking. Uber records the skill and its version, never prompt text or file
contents [U-SK]. Its traces store content only when needed and restrict access by
sensitivity [U-SEC]. Replay needs the *policy inputs* of each decision, not the
conversation. The brief requires an append-only audit record for every policy decision, plus
versioned formats with JSON Schemas, `formats.md` entries and golden fixtures.

## Options

| Option | For | Against |
|---|---|---|
| Extend the old journal | Proven format discipline. | Content by default contradicts the requirement. Branching is irrelevant. One file would mix audit and debugging data with different retention. |
| OpenTelemetry only | Standard. Many backends. | OTel exporters are best-effort, which is wrong for audit. No hash chain. |
| **Three record types, each with its own retention and access** | Each record type fits its job. | Three schemas to maintain. |

## Decision

1. **`stateway.decision.v1`** is the audit record.
   - One JSONL line per decision or approval. Each line includes the previous line's SHA-256
     (`prev_hash`) and its own `hash`, so tampering is detectable with `verify()`.
   - The line is written and fsynced **before** the action runs (fail-closed).
   - Segments rotate and are shipped to an object store.
   - It records declared policy inputs only.
2. **`stateway.trace.v1`** is metadata for debugging and cost.
   - Run, turn and tool events carrying skill name and version, the bundle digest, usage,
     duration and decision IDs.
   - Exported through OpenTelemetry using the GenAI semantic conventions.
   - Best-effort (fail-open).
3. **Content store**: off by default, separate, operator-enabled. Phase 3 defines only the
   interface.

Replay reads the decision log alone.

## Why the others lost

- **Extending the journal:** its content-first model is wrong for audit.
- **OTel only:** it can't guarantee durability or integrity.

## Consequences

- Policy inputs are part of each tool's contract: a tool declares which argument fields
  feed policy. Anything undeclared never reaches the decision log.
- An optional flag adds a second sink that writes decision segments to another store as
  well. It is **off by default**.
