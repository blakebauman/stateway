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
header or body. Approvers may only use `/v1/approvals`, and agents may not. Viewers (`viewers`
in the config, never also agents, never a delegated token) may only use the read-only
`/v1/audit` routes, which read the local decision log with `recent_decisions` and must never
write or take the log's lock. The run routes there read the end of `trace_log` with
`recent_events`; they return trace events only, which hold no content. `JwtVerifier` in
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

`ToolCalls` in `calls.py` is the one path a tool call takes inside the service: visibility,
argument validation, declared policy inputs, one `Enforcer.enforce`, the tool or skill, then
the trace event. The `/mcp` handler builds a `CallContext` from the verified request and calls
it; anything else that runs a tool for an agent must call it too, never the gateway directly.

Apps (ADR-0010): `manifest.py` holds the `stateway.toml`, `stateway.lock` and `release.json`
models, and `release.py` holds `check_app` (no network) and `build_release`. A build fails if
an enabled tool is missing or its description differs from the lock, and it must stay
reproducible: nothing time- or machine-dependent may enter an artifact. `_expand_release` in
`config.py` turns `release` and `release_digest` into the bundle, catalog, skills and
allowlist settings before validation, so a reload picks up a new release like any other
change. Format changes follow [stateway-formats](../stateway-formats/SKILL.md). Run
`packages/service/tests/test_release.py` and
`tests/test_example.py::test_the_example_app_builds_against_its_committed_tool_lock`; if the
example docs server's tool descriptions change, rebuild `examples/governed_docs/stateway.lock`
with `--update-lock`.

`dev.py` holds `stateway init` and `stateway dev`. `prepare_dev` rebuilds only the `release`
folder under its state directory and keeps the tokens and data; the generated `service.toml`
uses static tokens, so nothing in it may be reused for a deployment.

`authoring.py` holds the `/v1/dev/app` routes' logic: reading and writing the app's files,
the check, and a rebuild. Only `_dev` in `cli.py` constructs `Authoring`; never add it to
`ServiceConfig` or `dependencies`, because a deployment must have no route that edits an app.
It writes only the manifest, the registry and `SKILL.md` files inside the app directory,
refuses links and paths that leave it, and never writes the tool lock directly.
`Evaluations` in `evaluation.py` runs the app's eval cases as one in-memory job. Keep its
decisions in the job's own temporary log with `DenyAllApprover`, and its runs untraced, so an
eval never joins the audit trail or reaches an approver.
`Authoring.replay` compiles the registry on disk and replays the local log against it; it
must stay read-only and never touch `deps.enforcer.pdp`.
`offered_tools` in `release.py` compares what the servers offer with the manifest and the
lock for the Tools page; it reads only, and approval stays a build with `update_lock`.
`rebuild_dev` in `dev.py` builds into a staging directory first, so a failed build leaves the
served release alone.

`workbench.py` serves the built workbench under `/workbench` (ADR-0011). Its files are the only
routes besides `/health` and `/ready` that need no identity, and only for `GET`. Keep it to
static files: anything that reads deployment state belongs behind `_Identity`. The content
security policy is computed from the page's inline scripts at startup, so a rebuilt page needs
a restart. The image build copies the built files to `stateway_service/workbench_assets`.

A caller with `relays_users` is a channel (ADR-0012): `_Identity` takes the run's user and the
approver from its `stateway-on-behalf-of` header. Keep that header refused for every other
caller, required on every request from a relaying one, and never combined with an `act` token.

Hosted runs (`runs.py`, ADR-0009) are off unless `[runs]` is configured. A run caller is a
third kind of principal: a verified subject in `[callers]`, never also an agent, allowed only
on `/v1/runs`. `start_run` in `app.py` takes the agent from the caller's grant, the user from
the verified token (`_RunCaller.user`), and binds one intent for the run. `build_agent` gives
the harness `Agent` a tool source and guard that both defer to `ToolCalls` with
`trace=False`, because the agent traces the call itself; never give a hosted run another tool
source. Run content lives only in `stateway_runtime.RunManager`; don't log it or add it to a
trace or record. `_policy_state` refuses a caller whose agent is unregistered or whose model
has no `[models]` entry, at startup and on reload. Run the hosted-run tests in
`packages/service/tests/test_service.py` and `packages/runtime/tests`.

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

`ToolCalls` limits each agent to `max_calls_per_agent` calls in flight (`slot`); a call
over the limit is denied through `hidden` as `too_many_calls`, so it is still recorded.
`decide_approval` refuses (`403 self_approval`) when the approver's verified subject or name
is the request's `on_behalf_of` user. Decided approval rows lose their arguments and are
purged after `approval_retention_days`. `JwtVerifier` caches the JWK set itself (create the
`PyJWKClient` with `cache_jwk_set=False`), reads it without a lock while fresh, and serves the
last set for at most `jwks_max_stale_seconds` while the endpoint fails. On shutdown the lifespan flushes
every shipper and compacts shipped records. The optional replica is off unless
`STATEWAY_DECISION_LOG_REPLICA` is set, and needs a `[shipping]` section. `store_from_url` in
`storage.py` chooses file or S3-compatible storage.

The `Dockerfile` builds wheels for telemetry, policy, skills, gateway, harness, runtime and
service, installs locked
requirements with `--require-hashes`, and runs as the unprivileged `stateway` user; CI checks
the user. Keep base images pinned by digest.

Run `uv run pytest packages/service/tests/test_service.py` and build the image with
`make image-check` when the Dockerfile or service dependencies change.
See [ADR-0008](../../../docs/architecture/adr/0008-deployment-target.md).
