---
name: stateway-service
description: Change stateway central mode, including stateway serve, service configuration, caller identity, tenant isolation, storage, routes and the container image.
---

# Central service

`load_config` and `dependencies` in `packages/service/src/stateway_service/config.py` build
everything from `service.toml`. They load the policy bundle by its pinned digest, refuse
identities that map to unregistered agents, refuse a subject that is both an agent and an
approver, and require `approvals_db` when approvers are configured. Configuration errors stop
`stateway serve` with exit code 2. Keep new settings in `ServiceConfig` with `extra="forbid"`, and
take credentials from the environment, never from the file.

Identity is checked by the `_Identity` middleware in `app.py` on every route except `/health` and
`/ready`. The agent ID always comes from a verified subject mapped by `IdentityMap`, never from a
header or body. Approvers may only use `/v1/approvals`, and agents may not. `JwtVerifier` in
`identity.py` requires `exp`, `iss`, `aud` and the subject claim, treats an `act` claim as
delegation (`act.sub` is the agent, the token subject is the user), and refuses nested `act`
chains. A delegated token can never act as an approver. With `auth.intent_claim`, the
verifier also requires that claim and `_intent` in `app.py` makes it the session intent; a
request naming another intent is denied as `intent_mismatch` through `hidden`, so it is still
recorded.

Each deployment serves exactly one tenant. `tenant_id` is fixed in configuration, a
`stateway-tenant` header that disagrees gets `403 wrong_tenant`, `auth.tenant_claim` can bind
tokens to the tenant, and shipped segments go under `<prefix>/<tenant_id>`. Requests can never
choose a tenant.

`_BodyLimit` in `app.py` is the outermost middleware and caps every request body, `/mcp`
included, at `max_request_bytes`. It signals an oversized streamed body with a
`BaseException`, so handlers that catch `Exception` (the MCP transport does) can't turn it
into a 500. `stateway serve` passes `max_concurrent_requests` to uvicorn as
`limit_concurrency`.

`SIGHUP` reloads the policy state: `_reloader` in `config.py` re-reads the config file and
builds a `PolicyState` (bundle checked against its pinned digest, catalog, `[revoked]`, the
`[skills]` bundle checked against its digest or keys, `[allowlists]`, `[identities]` and
`[approvers]`, with the agent/approver separation checked again), and `_reload` in `app.py`
re-discovers upstream tools against the new catalog before swapping them all in. A tool call
reads the served skills bundle once, so a reload never changes it mid-call. Any failure keeps the current state. Add a setting to `_RELOADED` only if swapping it
at runtime is safe.

`stateway verify-log` and `stateway verify-segments` in `cli.py` only read and take no lock.
They reuse `shipping_destinations` from `config.py`, which also builds the shippers, so a
verified destination is always the one the service ships to. Exit codes are part of the
contract: 0 verified, 1 a check failed, 2 unusable arguments or config.

With `[skills]`, `dependencies` loads the bundle through `SkillBundle.load` (pinned digest
and/or trusted keys) and `app.py` serves `load_skill` itself: listed only for agents with
assigned skills, decided by the `agent:<id>/skills` policy like any call, and refused if
`SkillBundle.body` finds a changed file. Keep skill loads on the decision path.

`/ready` checks the bundle, a writable decision-log directory and a healthy log
(`DecisionLog.healthy`), and connected upstreams. It reports shipping status and per-server
discovery status without gating on them, because shipping fails open and an unverified
server's tools are already hidden.

`build_app` limits each agent to `max_calls_per_agent` calls in flight (`call_slot`); a call
over the limit is denied through `hidden` as `too_many_calls`, so it is still recorded.
`decide_approval` refuses (`403 self_approval`) when the approver's verified subject or name
is the request's `on_behalf_of` user. Decided approval rows lose their arguments and are
purged after `approval_retention_days`. `JwtVerifier` caches the JWK set itself (create the
`PyJWKClient` with `cache_jwk_set=False`), reads it without a lock while fresh, and serves the
last set for at most `jwks_max_stale_seconds` while the endpoint fails. On shutdown the lifespan flushes
every shipper and compacts shipped records. The optional replica is off unless
`STATEWAY_DECISION_LOG_REPLICA` is set, and needs a `[shipping]` section. `store_from_url` in
`storage.py` chooses file or S3-compatible storage.

The `Dockerfile` builds wheels for telemetry, policy, gateway and service, installs locked
requirements with `--require-hashes`, and runs as the unprivileged `stateway` user; CI checks
the user. Keep base images pinned by digest.

Run `uv run pytest packages/service/tests/test_service.py` and build the image with
`make image-check` when the Dockerfile or service dependencies change.
See [ADR-0008](../../../docs/architecture/adr/0008-deployment-target.md).
