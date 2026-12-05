# ADR-0009: The service can host agent runs

**Status:** proposed, 2026-12-05

## Context

The agent loop runs only in the caller's process. Central mode decides and records tool calls
(`/mcp`, `/v1/decisions`), but it cannot run an agent, so every client has to embed the Python
harness. A chat surface, a browser or an application in another language has no way to ask
stateway to run an agent for a user.

Hosting the loop brings things into the service that it has never held:
- prompts, model output and tool results, which no record or trace may contain;
- model provider credentials;
- work that lasts minutes, and may wait on a human approval
  ([ADR-0007](0007-sync-versus-event-driven.md) rules out holding one request open for that);
- a new kind of caller, which is neither an agent nor an approver.

`stateway-service` doesn't depend on `stateway-harness` today, and the image doesn't ship it.

## Options

**Where the loop runs**

| Option | For | Against |
|---|---|---|
| **In the service process, off unless configured** | One deployment. Tool calls reach the `Enforcer` in process, so there is one decision and one record per call with no extra hop. | Content and model credentials enter the process that owns the decision log. Long runs share its limits. |
| A separate runner process that calls the service through `CentralService` | The log's process never sees content or model keys. Runs scale apart from decisions. | A second deployable, and the runner needs a credential for every agent it runs, so something must issue them. More than one small tenant needs today. |
| Clients keep embedding the harness | Nothing to build. | Leaves out every client that isn't Python. |

**How a caller gets results**

| Option | For | Against |
|---|---|---|
| **A run is a resource: start it, then read its events** | Survives a dropped connection. An approval can take minutes. | Events are buffered in memory. |
| One streaming response to the start request | Simplest client. | A disconnect loses the run's output, and an approval holds the request open. |

## Decision

1. **A new package, `stateway-runtime`, owns run lifecycle.** It depends on `stateway-harness`
   and holds the run manager, the event buffer and the model provider table.
   `stateway-service` depends on it and adds the routes. The package order becomes evals,
   service, runtime, harness, then the four leaf packages. Because the runtime is a library, a
   separate runner process stays possible without changing it.
2. **Hosted runs are off by default.** Without a `[runs]` section in `service.toml` the routes
   answer 404 and no model credential is read.
3. **Routes:**
   - `POST /v1/runs` starts a run and returns `202` with its `run_id`.
   - `GET /v1/runs/{run_id}/events` streams the run's events as server-sent events and resumes
     from `Last-Event-ID`.
   - `GET /v1/runs/{run_id}` returns its status.
   - `POST /v1/runs/{run_id}/cancel` stops it.
4. **Callers are a third kind of identity.** `[callers]` maps a verified subject to the agents
   it may run. A subject can't be both an agent and a caller. A request names the agent, and
   the service refuses any agent the caller isn't mapped to; inside the run, the agent ID
   comes from that mapping. Only the subject that started a run can read or cancel it.
5. **The user comes from the token.** A caller's own subject is the `on_behalf_of` user. With
   an RFC 8693 `act` claim, `act.sub` is the caller and the token subject is the user. The
   request body can't set it, and the intent's delegation rules apply unchanged.
6. **The service binds one intent when the run starts and holds it for the whole run.**
   - The caller may name a permitted intent, as the reference architecture already allows
     the calling application to do.
   - Otherwise the configured `Decider` chooses ([ADR-0006](0006-typed-decisions.md)): *bind*
     starts the run, *escalate* returns `409 intent_unconfirmed` with the candidates so the
     caller can confirm with the user, and *refuse* returns `403`.
   - With `auth.intent_claim` set, the token's intent wins and a different one is denied as
     `intent_mismatch`.
   - Because the service holds the binding, hosted runs don't need an intent claim, which
     resolves SR-35 for them. `/mcp` clients behind IAP still need their own answer.
7. **Tool calls take the same path as `/mcp`.** The service's tool-call handling moves into
   one function that both the MCP handler and the runtime's tool source call. The `Enforcer`
   decides once, the record is durable before the tool runs, and `max_calls_per_agent`
   applies.
8. **The caller holds the conversation.** A start request carries the new user message and
   may carry earlier user and assistant text turns. It can't carry tool messages or a system
   message. The service stores no conversation between runs.
9. **Content stays in memory.** Prompts, model output and tool results live in the run and
   its event buffer, which is dropped `event_retention_seconds` after the run ends. They are
   never written to disk, logged, or put in a trace or decision record. Events carry text and,
   for each tool call, the tool name and its decision. Tool arguments and results are sent
   only to callers configured with `tool_content = true`.
10. **Models are deployment configuration.** `[models]` maps the model ID pinned in an agent
    record to an endpoint and the name of the environment variable holding its key. An agent
    listed for a caller whose model isn't configured stops `stateway serve` with exit code 2.
11. **Limits deny.** `[runs]` sets the number of runs in flight, a cap per caller and a
    timeout per run. A start over a limit gets `429`; a run over its timeout ends with
    `end_reason: error`.
12. **Run events are a versioned format, `stateway.run.v1`**, with a schema and a `formats.md`
    entry in `stateway-runtime`. It is a wire format only and is never stored.

## Why the others lost

- **Separate runner:** the isolation is real, but it needs credential issuing that doesn't
  exist and a second service to operate. Revisit it when a deployment has to keep model keys
  out of the log's process.
- **Embedded only:** it blocks every surface that isn't a Python program.
- **One streaming response:** it fails the approval case that ADR-0007 already decided.

## Consequences

- A service restart ends the runs in flight. Their decisions are already recorded, their
  pending approvals expire at startup as they do today, and the caller starts again.
- `Agent.run` gains an optional message history and an event callback. Embedded use is
  unchanged.
- The image adds the harness and runtime wheels. Hosted runs open long-lived connections, so
  `max_concurrent_requests` needs a higher value where they are on.
- The service skill and the reference architecture's component catalog gain the runtime. The
  security model in `SECURITY.md` gains callers, in-memory content and model credentials.
- The `Decider` for hosted runs is the rule-based one, with rules from the app manifest
  ([ADR-0010](0010-app-manifest.md)). An agent without rules needs the caller to name the
  intent.
- Identities for surfaces behind IAP, which sends no `act` claim, are decided with the first
  channel.
