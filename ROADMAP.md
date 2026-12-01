# stateway roadmap

- [x] Phase 0: project skeleton with lint, type, test, release and CI checks.
- [x] Phase 1: audit of the source article on agent governance.
- [x] Phase 2: reference architecture, component catalog and ADRs (proposed; see docs/architecture).
- [x] Phase 3: packages `stateway-harness`, `stateway-skills`, `stateway-gateway`, `stateway-policy`,
  `stateway-evals` and `stateway-telemetry`, plus an offline end-to-end example.

## Next

- [x] Central mode: one container image serving the gateway proxy (MCP over Streamable HTTP)
  and a decision API, with `/health` and `/ready`, behind verified caller identity
  (ADR-0002, ADR-0008).
- [x] Durable approvals: a SQLite-backed queue and approver API in central mode, with
  separate approver identities. A workflow-engine adapter (ADR-0008) can implement the same
  `Approver` protocol later.
- [x] Decision-log shipping: segments to S3-compatible or file storage, verifiable from
  storage alone, with an opt-in replica (`STATEWAY_DECISION_LOG_REPLICA`).
- [x] Local log retention: compact shipped records behind an atomic anchor line, so the
  local file stays bounded and still verifies.
- [x] Typed `Decider` for choosing the session intent, with confidence bands (ADR-0006).
  A model-backed decider waits for eval evidence that it beats the rules.
- [x] Skill bundle signing: Ed25519 signatures over bundle digests, trusted keys with
  rotation, a signing CLI, and the signing key ID in traces.
- [x] On-behalf-of identity: RFC 8693 `act` delegation in central mode, `Session.on_behalf_of`
  in process, `Delegation` policy rules, and the user in decision records but not traces.
- [x] Tenant isolation: one deployment per tenant, enforced tenant on every request and
  record, tenant-scoped storage prefixes, and optional tenant-bound tokens.
- [x] Confirm the maintainer and source repository of the `cedarpy` binding (ADR-0001), and
  verify the build provenance of every locked wheel in CI.
