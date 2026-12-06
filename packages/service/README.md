# stateway-service

The central stateway service. It serves the tool gateway as an MCP proxy and offers a decision
API, both behind verified caller identity. Run it with `stateway serve --config service.toml`,
or as the container image built from the repository's `Dockerfile`.

| Route | Auth | Purpose |
|---|---|---|
| `GET /health` | none | Liveness |
| `GET /ready` | none | Readiness: policy bundle loaded, audit log writable (its directory is writable and no failed write has stopped it), upstream MCP servers connected. Also reports, without gating on them, one boolean per shipping destination and one per upstream server whose tools were last checked successfully (`discovery`). Returns 503 when a check fails. Reports booleans only. |
| `POST /v1/decisions` | agent | Decide and record a call for an enforcement point that runs its own tools. Body: `tool`, `intent`, `inputs`, optional `run_id`, `call_id`, `tenant_id`. |
| `/mcp` | agent | Stateless MCP over Streamable HTTP. Lists only the caller's visible tools; every call is decided and recorded before it is forwarded. |
| `GET /v1/approvals` | approver | Pending escalations: decision ID, agent, tool, intent, reasons and declared policy inputs |
| `POST /v1/approvals/{decision_id}` | approver | Body `{"approved": true, "reason": "..."}`. Resolves a pending escalation once; returns 409 if it is no longer pending, and 403 `self_approval` if the approver is the user the agent acts for. |
| `GET /v1/audit/decisions` | viewer | Recent decision records from the local log, newest first. Query: `limit` (1 to 200, default 50) and `before`, a sequence number. The reply's `before` is where to continue for older records, or `null` when the local log has no more. |
| `GET /v1/audit/release` | viewer | What is loaded: the policy bundle's version and digest, the skills digest, the registered agents with their intents, the catalog's tools with whether each is approved or revoked, and the knowledge sources |
| `GET /v1/audit/runs` | viewer | Recent runs summarized from the trace log, newest first: agent, intent, model calls, tool calls, denials, tokens and how the run ended. Query: `limit` (1 to 200, default 50). 404 `traces_not_configured` without `trace_log`. |
| `GET /v1/audit/runs/{run_id}` | viewer | One run's trace events, in order |
| `GET /v1/dev/app` | local author | Under `stateway dev` only: the app's files and what `stateway check` reports |
| `GET`, `PUT /v1/dev/app/files/{path}` | local author | Under `stateway dev` only: read or replace the manifest, the registry or a skill. `PUT` takes `{"text": "..."}` and answers with the check's problems. |
| `GET /v1/dev/app/evals` | local author | Under `stateway dev` only: the app's eval cases, the cases `file` the manifest names, why the build can't run them if it can't, and the current or last eval job. |
| `POST /v1/dev/app/evals` | local author | Start an eval job: every case, `repeat` times (1 to 10), optionally for one `agent`. With `skill`, measure that skill instead: run the cases that name it with the skill and without it. One job at a time; `409 evals_running` otherwise. |
| `POST /v1/dev/app/evals/cancel` | local author | Stop the running eval job. |
| `POST /v1/dev/app/evals/cases` | local author | Append one case to the cases file. The body is the case's fields. Answers with the `path` and the check's problems. `409 no_evals_file` when the manifest names no file; `422` with `problems` when the case is invalid or its id is taken. |
| `POST /v1/dev/app/evals/evidence` | local author | Write the last job's evidence for `skill` to a file in the app directory. Answers with the `path` and whether the manifest names it (`in_manifest`). `409 no_evidence` when the last job didn't finish measuring that skill. |
| `POST /v1/dev/app/replay` | local author | Under `stateway dev` only: decide the newest 5,000 recorded requests again under the policy the registry on disk compiles to. Returns the counts and each decision whose outcome would change. Writes nothing. |
| `GET /v1/dev/app/tools` | local author | Under `stateway dev` only: what each server offers now, with each tool's description and its state against the manifest and the lock (`approved`, `changed`, `unapproved` or `available`), plus enabled tools a server doesn't offer |
| `POST /v1/dev/app/build` | local author | Under `stateway dev` only: build the files and reload the running service. Body `{"update_lock": false}`. A build that fails answers 422 with its problems and changes nothing. |
| `POST /v1/runs` | caller | Start a hosted run. Body: `agent`, `intent`, `input` and optional `history`. Returns `202` with the `run_id`. |
| `GET /v1/runs/{run_id}` | caller | The run's state and how many events it has |
| `GET /v1/runs/{run_id}/events` | caller | The run's events as server-sent events. Resume with `Last-Event-ID` or `?after=`. |
| `POST /v1/runs/{run_id}/cancel` | caller | Stop the run |
| `GET /workbench/...` | none | The workbench's static files; 404 unless `[workbench]` is configured |

## Identity

The agent is always the **verified caller**. A request body or header naming an agent is
never trusted, and `/v1/decisions` rejects a body containing `agent_id`.

1. A verifier turns the request into a subject:
   - `jwt` mode: a signed JWT from an identity-aware proxy in front of the service.
     Signature, `exp`, `aud` and `iss` are required, and only asymmetric algorithms are
     accepted. The token is read from `Authorization: Bearer` or from a configured header.
     Keys come from `jwks_url`, or from a JWK set file (`jwks_file`) for fixed keys such as
     the local development stack.
   - `static` mode: bearer tokens for local use. The service holds only their SHA-256 hashes,
     read from `STATEWAY_SERVICE_TOKEN_HASHES` as `sha256hex=subject` pairs. The tokens don't
     expire, so the service logs a warning at startup in this mode.
   - **Delegation:** a JWT with an RFC 8693 `act` claim means an agent is acting for a user.
     `act.sub` is the agent subject and the token's `sub` is the user. The user is passed to
     policy as `on_behalf_of` and recorded in the decision log. Nested `act` chains are
     rejected. A request body can never set the user (`/v1/decisions` returns 422), and
     delegated tokens are refused on approver routes.
2. `[identities]` maps subjects to registered agents. `[approvers]` maps subjects to the
   people allowed to decide escalations. A subject cannot be in both, so an agent can never
   approve its own escalation. Unknown subjects get 401. A known subject on the wrong kind of
   route gets 403.
3. `viewers` lists subjects that may read the audit routes under `/v1/audit`, and nothing
   else. A viewer can't be an agent, and a delegated token is never a viewer. Decision
   records name users and policy inputs, so grant this like access to the audit log. The
   routes read the service's local log; records already shipped and compacted away are in
   the shipping destination. The run routes read the last 4 MiB of `trace_log`, so an older
   run drops out of them, and a run that started before that window shows without its
   agent and intent. Traces hold no prompts or tool content, and neither do these routes.

   ```toml
   viewers = ["user:audit@example.com"]
   ```

## Approvals

When a decision is `escalate`, the call waits while a person decides through
`/v1/approvals`. The pending request is stored in SQLite (`approvals_db`), so it is visible
to every approver and auditable after the fact. The wait is bounded by
`approval_timeout_seconds`. When it times out, the request expires and the call is denied, so
a late approval cannot apply to it. Requests left pending when the service stops are expired
at startup. The approver's name and reason are written into the decision record. Without
`approvals_db`, every escalation is denied.

An approval needs a second person. When an agent acts for a user (a delegated token), that
user can't approve its request, even if they are also an approver: the service answers
`403 {"error": "self_approval"}`, and another approver must decide.

Approvers see the full call arguments while a request is pending. The arguments are removed
from `approvals_db` as soon as the request is approved, denied or expired, and decided rows
are deleted after `approval_retention_days` (30 by default; the decision stays in the decision
log). Unset it to keep decided rows.

`stateway approvals list`, `stateway approvals approve ID --reason ...` and
`stateway approvals deny ID --reason ...` call these routes as an approver. The token comes from
`STATEWAY_TOKEN`, so it never appears in a command line, and `--url` (or `STATEWAY_URL`)
names the service.

MCP callers also send:

| Header | Required | Meaning |
|---|---|---|
| `stateway-intent` | unless the token binds it | The session intent bound by the calling harness. The model cannot set it. It is checked against the agent's declared intents. With `intent_claim`, it may only repeat the token's intent. |
| `stateway-run-id` | no | Run ID recorded in decisions and traces |
| `stateway-turn` | no | Turn number recorded in traces (default 1) |
| `stateway-tenant` | no | Tenant ID (default `default`) |

## Tenancy: one deployment per tenant

A service instance serves exactly one tenant, `tenant_id` in its configuration. Isolation
comes from the infrastructure, which a security review can check directly: each tenant gets
its own container, policy bundle, tool catalog, decision log, approval database and storage
prefix.

- **Every record carries the tenant.** The configured tenant goes on every decision, trace
  event and approval. Shipped segments live under `<prefix>/<tenant_id>/<log_id>/`.
- **Requests cannot choose a tenant.** A `stateway-tenant` header that names another tenant
  gets 403, and `/v1/decisions` rejects a body containing `tenant_id` (422).
- **Tokens can be bound to a tenant.** With `[auth] tenant_claim = "tenant"`, a JWT is
  accepted only if that claim equals this deployment's tenant. A token issued for one tenant
  is then rejected by every other tenant's deployment, even when they share an identity
  provider.

## Binding the intent to the token

Without further configuration, the caller names its session intent on each request, in the
`stateway-intent` header or the `intent` field of `/v1/decisions`. The service checks it
against the agent's declared intents, but a compromised agent could still pick its most
permissive one on each call.

With `[auth] intent_claim = "stateway_intent"`, the intent comes from that claim in the
verified JWT instead. The identity provider or proxy that issues the token decides the
intent for the session, and the agent can't change it without a new token. A token without
the claim is rejected (401). A request that names a different intent is denied as
`intent_mismatch` and recorded. Repeating the token's intent, or omitting it, is fine.
`intent_claim` needs `mode = "jwt"`, because static tokens carry no claims. Use it in
production. Approver tokens don't need the claim.

```sh
docker run -d --name stateway-acme -p 8081:8080 \
  -v ./tenants/acme:/etc/stateway:ro -v acme-data:/var/lib/stateway stateway-service
docker run -d --name stateway-globex -p 8082:8080 \
  -v ./tenants/globex:/etc/stateway:ro -v globex-data:/var/lib/stateway stateway-service
```

## Shipping the decision log

Only one process may write a decision log. The service takes an exclusive lock on
`<decision_log>.lock` at startup and exits with an error if another process holds it, so
never point two instances at the same file. When the log is on a shared volume, the volume
must support `flock` locks.

The local decision log is fsynced before every action; shipping copies it to object storage
afterwards (`[shipping]`). Segments are exact copies of local records named by sequence
range, so `stateway_policy.verify_segments()` can verify the chain from storage alone.

- **Fail-open.** An unavailable store never blocks decisions. `/ready` reports, for each
  destination, whether its last shipment succeeded, but that doesn't change readiness. An
  attempt that leaves records written before it unshipped counts as failed, so a destination
  that stops making progress is reported, not only one whose store returns errors.
- **Shutdown.** The final records are shipped when the service stops.
- **Destinations.** `s3://bucket/prefix` works with any S3-compatible API; set
  `endpoint_url` for services other than AWS. `file:///path` writes to a mounted volume.
- **Write-once.** The service never overwrites a segment. S3 uploads are conditional
  (`If-None-Match: *`), so the store itself refuses to replace an existing key. If a key
  already holds different bytes, shipping stops with an error and `/ready` reports the
  destination as failing. Use a store that supports conditional writes; one that ignores the
  condition would overwrite.
- **Retention.** The service's own writes can't replace segments, but anyone else with write
  access to the bucket still can. In production, enable a write-once retention lock on the
  bucket, such as S3 Object Lock in compliance mode, and give the service only permission to
  create objects.
- **Credentials.** They come from the standard AWS environment variables, shared
  configuration or an instance role, never from this file.
- **Several service instances.** Give each its own `log_id`.

**Local retention.** Once every destination, including the replica, has shipped a record,
the service compacts the local log down to `retain_local_records` shipped records (default
10,000; `0` keeps only unshipped records). It runs every `interval_seconds` and on shutdown.
The trimmed file starts with an anchor line, so it still verifies, and the full history
lives in the shipped segments.

**Replica (off by default).** Set `STATEWAY_DECISION_LOG_REPLICA` to a second destination
URL, plus `STATEWAY_DECISION_LOG_REPLICA_ENDPOINT` and `STATEWAY_DECISION_LOG_REPLICA_REGION`
if it needs them. The replica ships independently with its own checkpoint, so one failing
store never holds back the other.

## Verifying the decision log

Both commands print a JSON report and exit 0 when everything verifies, 1 when a check fails
and 2 when the arguments or configuration can't be used. They only read and take no lock, so
they can run while the service is writing. A last line still being written is ignored.

`stateway verify-log --config service.toml` checks the local log's hash chain. For each
shipping destination (the primary, and the replica when `STATEWAY_DECISION_LOG_REPLICA` is
set) it also verifies the shipped chain and checks the local log against it. That catches a
rewritten local file, a forged compaction anchor and a truncated tail, which the local chain
alone can't detect. A shipped copy that lags the local log is expected and passes.

```json
{"local": {"ok": true, "records": 1042}, "primary": {"ok": true, "records": 1042}}
```

`stateway verify-segments s3://audit-bucket/stateway --tenant acme --log-id stateway-1`
verifies a shipped copy from storage alone, for an auditor who has neither the config nor the
local log. Pass `--endpoint-url` and `--region` for S3-compatible storage other than AWS.
Storage credentials come from the environment, as for the service.

## Decisions returned with MCP results

Every `/mcp` tool result carries the decision that governed it under `_meta.stateway_decision`:
`decision_id`, `outcome`, `final_outcome`, `reason_code`, `policy_ids` and `message`. A client
such as the harness's `CentralService` can report the service's decision without deciding
again.

## Request limits

Every route, `/mcp` included, refuses a request body over `max_request_bytes` (64 KiB by
default) with `413 {"error": "body_too_large"}`. A declared `Content-Length` over the limit
is refused before the body is read, and a streamed body is refused as soon as it passes the
limit. `stateway serve` accepts at most `max_concurrent_requests` connections and requests at
once (100 by default) and answers `503` beyond that. A call waiting for approval holds its
slot until it is decided, so raise the limit if many approvals can be pending at once.

One agent may have at most `max_calls_per_agent` tool calls and decisions in flight (20 by
default), so a single agent can't take every slot. Calls beyond that are denied with
`too_many_calls` and recorded. Each upstream tool call is bounded by `tool_timeout_seconds`
(120 by default); a slower call returns an error result. Rate limits per request belong in
the proxy in front of the service.

## Upstream tool checks

The service checks each upstream server's tools against the catalog at startup, every
`discovery_interval_seconds` and on `SIGHUP`. A tool whose description or schema changed is
hidden until its owner approves it. If a server's tools can't be checked at all, for example
because `tools/list` fails, every tool from that server is hidden and denied as
`server_unverified` until a later check succeeds, so a change can't go unnoticed while checks
fail. A single tool the catalog can't represent, such as one with an invalid name, is left
out on its own and doesn't stop the server's other tools being checked.

## Skills

With a `[skills]` section, the service serves a skill bundle. An agent that has skills assigned
in the registry sees a `load_skill` tool whose description lists its skills' names and
summaries. Loading a skill is decided like any other call, so only assigned skills load and
every load is recorded with the skill name. The bundle must be trusted by its pinned
`bundle_digest`, a signature from one of `trusted_keys`, or both, or the service doesn't start.
To publish a new bundle, point `[skills]` at it and send `SIGHUP`.
Each skill body is checked against the bundle again when it's served; a changed file is
refused, and its path goes only to the log. Changing the bundle needs a restart.

## Apps and releases

An app is a `stateway.toml` manifest next to its policy registry and skills. The manifest
names the registry, each skill's promotion, the upstream servers and the tools to enable from
each, and the intent rules. See [docs/formats.md](docs/formats.md) and the
[example](../../examples/governed_docs/stateway.toml).

```sh
stateway init my-app                             # a starting manifest, registry and skill
stateway check                                   # validate the app; no network
stateway build --out release --update-lock       # first build: write stateway.lock for review
stateway build --out release                     # later builds must match the lock
```

- **`stateway check`** validates the manifest, the registry, the skills and their promotions,
  and that `stateway.lock` covers exactly the enabled tools. It exits 1 and lists every
  problem it finds.
- **`stateway build`** connects to each upstream server, at the address in `--server NAME=URL`
  or the manifest's `[dev.servers]`, and compares each enabled tool's description with
  `stateway.lock`. A missing tool or a changed description fails the build. Review the change,
  run the build with `--update-lock`, and commit the new lock: that review is the approval.
- **The release directory** holds the policy bundle, the tool catalog with only the listed
  tools enabled, the skills bundle and `release.json`. The command prints the
  `release_digest`. The build doesn't sign the skills bundle; sign it afterwards if the
  deployment requires a signature.

A deployment then needs only the release and its digest:

```toml
release = "/etc/stateway/release"
release_digest = "sha256:..."
```

`release` supplies `policy_bundle`, `catalog`, the skills bundle and `[allowlists]`, so those
can't also be set; a `[skills]` table may still add `trusted_keys`. The service refuses a
release whose `release.json` doesn't hash to `release_digest`, and each artifact is checked
against the digest the index gives it. To publish a new release, point `release` and
`release_digest` at it and send `SIGHUP`.

### Running an app locally

`stateway dev` builds the app and serves it on `http://127.0.0.1:8080` with hosted runs on.
It is for development only. It needs a committed `stateway.lock`, an address in
`[dev.servers]` for every server, and a `[dev.models.<model-id>]` entry for every agent's
model. Its state lives in `.stateway/dev`, which shouldn't be committed: the release, the
generated `service.toml`, the decision log, and two static tokens with mode 0600.

- The token in `.stateway/dev/token` is the caller `dev`. It may run every agent, receives
  tool arguments and results in run events, and is a viewer.
- The token in `.stateway/dev/approver-token` is the approver `dev-approver`, for
  `stateway approvals`.
- When the workbench is available, the command prints two links: one to the workbench as
  `dev`, and one to its approvals page as `dev-approver`. They are separate because the
  person a run acts for can't approve its calls. The installed image
  carries the workbench; from a checkout, build it with `make web-check` and pass
  `--workbench web/workbench/build/client`.

### Editing the app while it runs

Under `stateway dev`, the caller `dev` may also edit the app through `/v1/dev/app`, which the
workbench's App page uses. These routes are not part of `stateway serve`: a deployment has no
route that edits an app.

- **What can be edited.** The manifest, the registry, and each `SKILL.md` under the skills
  directory, including a new skill folder. Nothing else, nothing outside the app directory,
  and no symbolic links. Edits change the files on disk; review and commit them yourself.
- **The tool lock.** It can be read but not typed. A build with `update_lock` rewrites it
  from what the servers offer now, which approves those tool descriptions, so read the
  diff before committing it.
- **Tools.** `/v1/dev/app/tools` asks each server in `[dev.servers]` what it offers and
  compares it with the manifest and the lock. It only reads. A tool marked `changed` has a
  different description, input schema, server or owner from the one the lock approves.
- **Evals.** `/v1/dev/app/evals` runs the cases in the file the manifest names with `evals`
  against the build in force, with the models under `[dev.models]`.
  - A call the policy allows runs against your dev servers for real. A call that needs
    approval is denied, because nothing can approve it.
  - Eval decisions go to a log of their own that is deleted when the job ends, and eval runs
    aren't traced, so neither appears under Decisions or Runs.
  - One run may take five minutes; after that its case fails and the job goes on.
  - The result is held in memory: per case, how many runs passed and the grader's reasons.
- **Cases from runs.** In the playground, "Save as eval case" keeps the last run as a case:
  the message you sent, the run's agent and intent, and the tools that ran and were denied
  as a starting point for what the agent should do.
  - The case is appended to the cases file; what is already there is left as written.
  - A case holds one message and no history, so a run that followed earlier messages may
    go differently as a case.
  - This writes the message to a file in the app directory, on your request. The service
    keeps no other copy.
- **Measuring a skill.** A job started with `skill` runs the cases that name that skill
  twice: with the skill, and with the skill taken away from the agent. It ends with the
  comparison and the evidence a promotion above `domain` needs.
  - The evidence is bound to the digest of the skill in the build in force. Edit the skill
    and the evidence no longer matches; build, then measure again.
  - The job reports why the evidence is below the bar for the `core` tier, if it is: at
    least 3 cases, a pass rate of 0.8 and an ablation win rate of 0.5.
  - A skill in the `always_on` tier is shown to every agent, so it can't be taken away and
    the two runs don't differ.
  - Evidence becomes a file only when you save it. It is written where the skill's
    `[skills.<name>]` table names it with `evidence`, or to `evidence/<name>.json`. A build
    reads it only when the manifest names it.
- **Replay.** `/v1/dev/app/replay` compiles the registry as saved, without building, and
  decides the local log's recorded requests under it. It needs only the policy inputs the
  log holds. The policy in force and the log are untouched.
- **Build and reload.** A build writes a new release under `.stateway/dev` and reloads the
  service the way `SIGHUP` does. If the build fails, the release being served stays. A
  change to `[dev.servers]`, `[dev.models]` or the port needs `stateway dev` restarted, and
  the reply lists those settings in `restart_for`.
- **Who.** Only the local token `dev`, and only from this machine's loopback address.

## Workbench

With a `[workbench]` section, the service serves the workbench at `/workbench/`. It needs
`[runs]`, since its playground starts hosted runs. Each page uses the routes of one role
and says so when the person's access doesn't include it:

| Page | Role | What it does |
|---|---|---|
| Playground | caller | Try an agent under an intent and see the policy decision for each tool call. Under `stateway dev`, save the last run as an eval case |
| Approvals | approver | See the calls waiting for a person, and approve or deny each with a reason |
| Decisions | viewer | Recent decision records, with the policies, inputs and approval behind each |
| Runs | viewer | Recent runs from the trace log, with each run's model calls, tool calls and decisions in order |
| Release | viewer | The loaded policy bundle, agents, intents and tools |
| App | under `stateway dev` only | Edit the manifest, the registry and the skills, see the check's problems, and build and reload |
| Evals | under `stateway dev` only | Run the app's eval cases with a real model and see which pass. Measure a skill with and without it, and save the result as promotion evidence |
| Replay | under `stateway dev` only | See which recorded decisions the saved files would change, before building |
| Tools | under `stateway dev` only | See what each server offers and which descriptions changed since they were approved, then approve them and build |

```toml
[workbench]
# assets = "/path/to/built/workbench"   # default: the one the image carries
```

- **Identity.** The page's files are served without a caller identity, because a browser
  can't attach one to a page load and the files hold nothing about the deployment. Every
  call the page makes goes through the same identity check as any other client. Behind an
  identity-aware proxy the proxy authenticates the browser and signs each request. Under
  `stateway dev` the printed link carries the local token in its fragment, which the page
  keeps in memory and removes from the address bar.
- **Content.** The conversation, the decisions and the pending approvals live in the page's
  memory and are gone on reload. Nothing is
  written to browser storage except the light or dark theme choice.
- **Browser rules.** The page is sent with a content security policy that allows scripts,
  fonts and requests from the service's own origin only, allows the page's inline bootstrap
  scripts by hash, and forbids framing.

## Hosted runs

With a `[runs]` section, the service can run an agent for a caller, so a client doesn't need
the Python harness. Without the section the run routes answer `404` and no model credential
is read.

```toml
[runs]
max_runs = 20              # runs in flight
max_runs_per_caller = 5    # for one caller acting for one user
run_timeout_seconds = 600  # approvals included

[callers."user:dana@example.com"]
agents = ["docs-assistant"]
tool_content = false       # true also sends tool arguments and results in events
relays_users = false       # true for a channel that states the user of each request

[models."stateway-example-model"]   # the model ID pinned in the agent record
base_url = "https://models.example/v1"
api_key_env = "MODEL_API_KEY"       # the name of the variable, never the key
```

- **Callers.** A caller is a verified subject listed in `[callers]`, with the agents it may
  run. A subject can't be both an agent and a caller. Callers use only the run routes.
  `[callers]` reloads on `SIGHUP`.
- **The user.** A run acts for the caller's verified subject. If the caller's token carries
  an RFC 8693 `act` claim, the run acts for the token's subject and `act.sub` is the caller.
  The body can't name a user. The user is recorded in each decision as `on_behalf_of`, and
  the intent's delegation rules apply.
- **Channels.** A caller with `relays_users = true` relays for other people, as a chat
  channel does ([ADR-0012](../../docs/architecture/adr/0012-chat-channel.md)).
  - It sends the person in a `stateway-on-behalf-of` header on every request: up to 256
    printable characters with no spaces, such as an email address. A request without it
    gets `400 relayed_user_required`.
  - A run it starts acts for that person, and only requests naming the same person can
    read or cancel it.
  - On the approval routes the stated person is the approver. They must be listed in
    `[approvers]`, and they can't decide a call made for themselves.
  - The service takes the caller's word for who the person is. Guard its credential like
    an identity provider's signing key.
  - Any other caller that sends the header, and a relaying caller whose token already
    names a user, gets `403 relay_not_allowed`.
  `stateway slack` runs the Slack channel as such a caller; it needs the `slack` extra
  (`stateway-service[slack]`), which the service image leaves out. See
  [stateway-channels](../channels/README.md).
- **Intent.** The body names one of the agent's intents, and the service holds it for the
  whole run. With `[auth] intent_claim`, a caller's token may bind the intent; a body naming
  another gets `403 intent_mismatch`. When the body names none and the agent has intent
  rules (from the release, or `[intent_rules]`), the rules choose from the request text. A
  confident choice starts the run. An uncertain one returns `409 intent_unconfirmed` with the
  candidates, so the caller can confirm with the user and start again naming the intent. No
  fitting intent returns `403 intent_refused`. The request text is not recorded.
- **Tool calls.** They take the same path as `/mcp`: decided once and recorded before the
  tool runs, counted against `max_calls_per_agent`, and escalated to the approval queue when
  policy says so. A run waits on its approval like any other call.
- **Conversation.** The caller holds it. `history` takes earlier `user` and `assistant` text
  turns, oldest first; tool and system messages are refused. The service keeps nothing
  between runs.
- **Events.** `GET /v1/runs/{run_id}/events` streams `stateway.run.v1` events (see
  [stateway-runtime](../runtime/docs/formats.md)). Only the caller that started a run, acting
  for the same user, can read or cancel it; anyone else gets `404`.
- **Content.** Prompts, model output and tool results are held in memory for the run and for
  `event_retention_seconds` after it ends. They are never written to disk, the trace or the
  decision log. A restart ends the runs in flight; their decisions are already recorded.
- **Models.** Each agent a caller may run needs a `[models]` entry for its pinned model ID,
  or the service doesn't start. The endpoint must speak the OpenAI-compatible chat
  completions API and use `https://`, unless `allow_plain_http = true` is set for a model
  server on the same host or private network.
- **Limits.** A start over `max_runs` or `max_runs_per_caller` gets `429`. Each open event
  stream holds a connection, so keep `max_concurrent_requests` above `max_runs`.

## Revoking agents and tools

The `[revoked]` section is the kill switch. A listed agent or tool is denied with
`revoked_agent` or `revoked_tool` before policy is evaluated, and the denial is recorded like
any other. A call already waiting for approval is denied when the approval arrives if its
agent or tool was revoked meanwhile.

Apply a change without a restart by sending `SIGHUP` to the service, for example
`docker kill --signal HUP <container>` or `kill -HUP <pid>`. The service re-reads its config
file and applies these together: `[revoked]`, the policy bundle (checked against
`policy_bundle_digest`), the tool catalog (checked against `catalog_digest`), the
`[skills]` bundle (checked against its digest or trusted keys), `[allowlists]`,
`[identities]`, `[approvers]` and `viewers`. Removing an approver, a viewer or an agent
identity this way takes
effect on the next request. The new catalog is checked against the upstream servers before
it is used. If anything fails to load
or verify, nothing changes and the current policy stays in force. `/ready` reports the last
result as `policy_reload` (`true`, `false`, or `null` before the first reload). Other settings
need a restart, and the service logs which changed settings it ignored.


```toml
tenant_id = "acme"                            # the one tenant this deployment serves
policy_bundle = "policy-bundle.json"          # relative to this file
policy_bundle_digest = "sha256:..."           # the service refuses any other bundle
catalog = "tool-catalog.json"
catalog_digest = "sha256:..."                 # optional: refuse an edited catalog
discovery_interval_seconds = 300              # re-check upstream tools against the catalog
decision_log = "/var/lib/stateway/decisions.jsonl"
trace_log = "/var/lib/stateway/trace.jsonl"      # optional
trace_log_max_bytes = 104857600               # rotate to trace.jsonl.1 past this size
allowed_hosts = ["stateway.internal:*"]          # MCP DNS-rebinding protection
approval_timeout_seconds = 300
max_request_bytes = 65536                     # largest body on any route, /mcp included
max_concurrent_requests = 100                 # more at once get 503; waiting approvals count
max_calls_per_agent = 20                      # one agent's calls in flight; more are denied
tool_timeout_seconds = 120                    # longest upstream tool call
approvals_db = "/var/lib/stateway/approvals.db"
approval_retention_days = 30                  # delete decided approvals after this

[servers]
docs = "https://docs-mcp.internal/mcp"

[allowlists]
docs-assistant = ["list_docs", "read_doc", "write_doc"]

[identities]
"docs-assistant@agents.example.com" = "docs-assistant"

[approvers]
"lead@example.com" = "Docs lead"

[skills]                                     # optional: serve load_skill
bundle = "skills-bundle"
bundle_digest = "sha256:..."                  # pin, or trust a signature, or both
trusted_keys = { skills-2026 = "skills-signing.pub.pem" }

[revoked]                                    # kill switch; SIGHUP applies changes
agents = []
tools = []

[shipping]
destination = "s3://audit-bucket/stateway"
endpoint_url = "https://storage.example.com"  # omit for AWS S3
region = "auto"
log_id = "stateway-1"
interval_seconds = 30
retain_local_records = 10000

[auth]
mode = "jwt"
jwks_url = "https://idp.example.com/certs"
audience = "stateway"
issuer = "https://idp.example.com"
header = "authorization"
subject_claim = "sub"
tenant_claim = "tenant"                       # optional: bind tokens to tenant_id
intent_claim = "stateway_intent"              # optional: the token decides the intent
jwks_max_stale_seconds = 600                  # keep the last keys this long if jwks_url fails
```

The service fetches the JWK set from `jwks_url` every 300 seconds. If a fetch fails, the last
set keeps verifying for up to `jwks_max_stale_seconds` more, so a short outage of the key
endpoint doesn't lock every caller out. While the endpoint is reachable, a removed key stops
verifying at the next fetch. Set it to `0` to reject every token as soon as a fetch fails.

`stateway approvals --url` accepts plain `http://` only for this host; use `https://` for a
remote service, so the approver token isn't sent in clear text.

The container image runs as an unprivileged user, reads its configuration from
`/etc/stateway/service.toml`, writes to `/var/lib/stateway`, listens on port 8080, and probes
`/health`.
