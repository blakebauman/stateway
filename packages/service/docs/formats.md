# Formats: `stateway.app.v1`, `stateway.lock.v1`, `stateway.release.v1`

Schemas: [app.schema.json](app.schema.json), [lock.schema.json](lock.schema.json),
[release.schema.json](release.schema.json). Example:
[examples/governed_docs/stateway.toml](../../../examples/governed_docs/stateway.toml) and its
[stateway.lock](../../../examples/governed_docs/stateway.lock).

## `stateway.app.v1`: the app manifest (`stateway.toml`)

TOML, kept in Git with the app. Unknown keys are refused.

| Key | Meaning |
|---|---|
| `format`, `name`, `version` | `stateway.app.v1`, the app's name and its version |
| `registry` | Path to the policy registry, relative to the manifest (default `registry.toml`) |
| `skills_dir` | The directory holding one folder per skill |
| `evals` | Optional path to the app's eval cases ([`stateway.evals.v1`](../../evals/docs/formats.md)) |
| `[skills.<name>]` | How a skill enters the bundle: `tier`, `approved_by`, `promoted_at`, and an `evidence` file for tiers above `domain` |
| `[servers.<name>]` | An upstream MCP server: its `owner` and the `tools` to enable from it. Other tools it offers stay disabled. `passes_user = true` tells the server the verified user each call is for, in the call's MCP `_meta` under `stateway/on-behalf-of`. |
| `[knowledge.<name>]` | A knowledge source: the enabled `tool` that searches it. Its replies must be [`stateway.knowledge.v1`](../../knowledge/docs/formats.md) and reach the agent as cited passages. |
| `[[intent_rules]]` | For one `agent`, the `rules` (intent and patterns) for choosing a session intent |
| `[dev]` | Local `servers` addresses, `models` endpoints and `port`. Never used by a deployment. |

Outside `[dev]`, a manifest holds no address and no secret. Every registry tool must be
listed under exactly one server, and every skill an agent uses needs a `[skills]` entry.

## `stateway.lock.v1`: the tool lock (`stateway.lock`)

JSON, next to the manifest and kept in Git. For each enabled tool it records the `server`,
the `owner` and the `digest` of the tool's name, description and input schema as approved.
`stateway build --update-lock` rewrites it from what the servers offer now; reviewing that
change is the approval. A build fails when a tool's description no longer matches.

## `stateway.release.v1`: the release index (`release.json`)

JSON, written by `stateway build` into the release directory. It names the app and version
and lists each artifact's file name and digest: `policy_bundle` (the bundle's content digest),
`catalog` (SHA-256 of the file) and `skills` (the bundle manifest's digest), plus each agent's
`allowlists` and the `intent_rules`. `service.toml` pins the whole release with
`release_digest`, the SHA-256 of this file. The same sources and the same upstream
descriptions produce the same digest.

Compatibility: new optional keys keep `v1`. Removing or retyping a key, or changing how a
digest is computed, requires `v2`.
