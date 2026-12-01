# stateway-service

The central stateway service. It serves the tool gateway as an MCP proxy and offers a decision
API, both behind verified caller identity. Run it with `stateway serve --config service.toml`,
or as the container image built from the repository's `Dockerfile`.

| Route | Auth | Purpose |
|---|---|---|
| `GET /health` | none | Liveness |
| `GET /ready` | none | Readiness: policy bundle loaded, audit log directory writable, upstream MCP servers connected. Returns 503 with the failing check names. |
| `POST /v1/decisions` | required | Decide and record a call for an enforcement point that runs its own tools. Body: `tool`, `intent`, `inputs`, optional `run_id`, `call_id`, `tenant_id`. |
| `/mcp` | required | Stateless MCP over Streamable HTTP. Lists only the caller's visible tools; every call is decided and recorded before it is forwarded. |

## Identity

The agent is always the **verified caller**. A request body or header naming an agent is
never trusted, and `/v1/decisions` rejects a body containing `agent_id`.

1. A verifier turns the request into a subject:
   - `jwt` mode: a signed JWT from an identity-aware proxy in front of the service.
     Signature, `exp`, `aud` and `iss` are required, and only asymmetric algorithms are
     accepted. The token is read from `Authorization: Bearer` or from a configured header.
   - `static` mode: bearer tokens for local use. The service holds only their SHA-256 hashes,
     read from `STATEWAY_SERVICE_TOKEN_HASHES` as `sha256hex=subject` pairs.
2. `[identities]` maps subjects to registered agents. Unknown subjects get 401.

MCP callers also send:

| Header | Required | Meaning |
|---|---|---|
| `stateway-intent` | yes | The session intent bound by the calling harness. The model cannot set it. It is checked against the agent's declared intents. |
| `stateway-run-id` | no | Run ID recorded in decisions and traces |
| `stateway-turn` | no | Turn number recorded in traces (default 1) |
| `stateway-tenant` | no | Tenant ID (default `default`) |

## Configuration

```toml
policy_bundle = "policy-bundle.json"          # relative to this file
policy_bundle_digest = "sha256:..."           # the service refuses any other bundle
catalog = "tool-catalog.json"
decision_log = "/var/lib/stateway/decisions.jsonl"
trace_log = "/var/lib/stateway/trace.jsonl"      # optional
allowed_hosts = ["stateway.internal:*"]          # MCP DNS-rebinding protection
approval_timeout_seconds = 300

[servers]
docs = "https://docs-mcp.internal/mcp"

[allowlists]
docs-assistant = ["list_docs", "read_doc", "write_doc"]

[identities]
"docs-assistant@agents.example.com" = "docs-assistant"

[auth]
mode = "jwt"
jwks_url = "https://idp.example.com/certs"
audience = "stateway"
issuer = "https://idp.example.com"
header = "authorization"
subject_claim = "sub"
```

The container image runs as an unprivileged user, reads its configuration from
`/etc/stateway/service.toml`, writes to `/var/lib/stateway`, listens on port 8080, and probes
`/health`. Escalations use the deny-all approver until a durable approver is configured,
so actions that require approval are denied.
