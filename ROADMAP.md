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
- Deployment adapters: a durable approver backed by a workflow engine, an object-store
  shipper for decision-log segments, and an optional second sink for decision logs.
- [x] Typed `Decider` for choosing the session intent, with confidence bands (ADR-0006).
  A model-backed decider waits for eval evidence that it beats the rules.
- Skill bundle signing; on-behalf-of identity propagation; tenant isolation beyond
  per-record tenant IDs.
- Confirm the maintainer and source repository of the `cedarpy` binding (ADR-0001).
