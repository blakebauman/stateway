# stateway roadmap

- [x] Phase 0: project skeleton with lint, type, test, release and CI checks.
- [x] Phase 1: audit of the source article on agent governance.
- [x] Phase 2: reference architecture, component catalog and ADRs (proposed; see docs/architecture).
- [x] Phase 3: packages `stateway-harness`, `stateway-skills`, `stateway-gateway`, `stateway-policy`,
  `stateway-evals` and `stateway-telemetry`, plus an offline end-to-end example.

## Central mode and hardening

- [x] Central mode: one container image serving the gateway proxy (MCP over Streamable HTTP)
  and a decision API, with `/health` and `/ready`, behind verified caller identity
  (ADR-0002, ADR-0008).
- [x] Durable approvals: a SQLite-backed queue and approver API in central mode, with
  separate approver identities, and `stateway approvals list|approve|deny`.
- [x] Decision-log shipping: segments to S3-compatible or file storage, verifiable from
  storage alone, with an opt-in replica (`STATEWAY_DECISION_LOG_REPLICA`). Segments are
  write-once, and `stateway verify-log` and `stateway verify-segments` check them.
- [x] Local log retention: compact shipped records behind an atomic anchor line, so the
  local file stays bounded and still verifies. Compaction doesn't block appends, and each log
  has one writer.
- [x] Typed `Decider` for choosing the session intent, with confidence bands (ADR-0006).
- [x] Skill bundle signing: Ed25519 signatures over bundle digests, trusted keys with
  rotation, a signing CLI, and the signing key ID in traces.
- [x] On-behalf-of identity: RFC 8693 `act` delegation in central mode, `Session.on_behalf_of`
  in process, `Delegation` policy rules, and the user in decision records but not traces.
- [x] Tenant isolation: one deployment per tenant, enforced tenant on every request and
  record, tenant-scoped storage prefixes, and optional tenant-bound tokens.
- [x] Session intent bound to the caller's token (`auth.intent_claim`).
- [x] Kill switch: `[revoked]` agents and tools, and a `SIGHUP` reload of revocations, the
  policy bundle, the tool catalog and the skills bundle.
- [x] Request-size and concurrency limits on every route.
- [x] Production readiness audit: all sixteen findings closed
  (`docs/audits/production-readiness.md`).
- [x] Supply chain: Dependabot, a dependency advisory audit, and build-provenance checks for
  the `cedarpy` wheels (ADR-0001).

## Using it

- [x] Local central mode: `make serve` runs the service and the example docs server in
  Docker, with JWT tokens from `make token`.
- [x] Harness client for central mode (`CentralService`): the service decides and records each
  call, and the harness reports its decision.
- [x] Skills served by the central service through `load_skill`, decided by policy.
- [x] Live runs with a real model (`make agent`), and live skill evaluation (`make eval`).

## Hosted runs and apps

- [x] Decisions: the service can host agent runs (ADR-0009), and an app is a manifest built
  into a pinned release (ADR-0010). Both proposed.
- [x] `stateway-runtime`: run lifecycle, limits and the `stateway.run.v1` event stream. The
  harness loop takes a message history and reports events as it runs.
- [x] Run routes in the service (`/v1/runs`), with callers, models and limits in `service.toml`.
- [x] Choosing a hosted run's intent with the app's intent rules when the caller names none.
- [x] The app manifest (`stateway.toml`), the tool lock (`stateway.lock`), `stateway check`
  and `stateway build`, and `release` in `service.toml`.
- [x] `stateway init` and `stateway dev`.
- [x] Build the local Docker stack (`make serve`) from the example's manifest and its
  committed tool lock.

## Next

- [ ] A workbench (ADR-0011, proposed): try an agent under an intent and see each decision,
  edit the app, manage the tool catalog, run evals and replay.
  - [x] The playground page in `web/workbench`.
  - [x] Serve it from the service at `/workbench`, and ship it in the image.
  - [x] Run the web checks in CI, in the image build.
  - [x] Approvals, the decisions view and the loaded release, with the `viewer` role.
  - [x] Runs summarized from the trace log, for viewers.
  - [x] Authoring under `stateway dev`: edit the app's files, check, build and reload.
  - [x] The tool catalog under `stateway dev`: see what each server offers and what changed,
    and approve it.
  - [x] Replay under `stateway dev`: which recorded decisions the saved files would change.
  - [x] Evals under `stateway dev`: run the app's cases file and see which cases pass.
  - [x] Skill ablation and promotion evidence from the workbench.
- [ ] Improve an app from how it runs.
  - [x] Measure a skill with and without it, and save the result as promotion evidence.
  - [x] Save a playground run as an eval case.
- [ ] A first chat channel, in Slack, with approvals in the channel (ADR-0012, proposed).
  - [x] Callers that relay for other people: the stated user for runs and approvals.
  - [x] The channel process (`stateway slack`): mentions, threads and answers with their
    decisions.
  - [x] Choosing an intent in the thread.
  - [ ] Approvals in the thread.
- [ ] Governed knowledge sources, retrieved through the enforcement point (ADR-0013,
  proposed).
  - [x] The result format and a first source: keyword search over a folder of files
    (`stateway knowledge serve`).
  - [x] `passes_user` on a server and the `[knowledge]` table in the manifest.
  - [x] A handbook example app, and knowledge sources on the workbench's Release page.
- [ ] Ship decision-log segments to a real R2 bucket with a bucket lock, and verify them.
- [ ] First cloud deployment: one tenant on Compute Engine or GKE Autopilot behind IAP
  (ADR-0008).
- [x] A trace viewer for the local stack: the workbench's Runs and Decisions pages.
- [ ] A model-backed `Decider`, once eval evidence shows it beats the rules.
- [ ] A database-backed decision log, when scale calls for Cloud Run or Cloudflare Containers
  (ADR-0008).
