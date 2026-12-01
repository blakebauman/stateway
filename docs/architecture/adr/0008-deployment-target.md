# ADR-0008: Library first; a container service for central mode

**Status:** proposed, 2026-11-30

## Context

The decision point, guard hooks and gateway must run inside a single agent process (the
offline example, embedded SDK use) and also as a central service for many agents. Runtime
constraints:
- the code targets Python 3.14;
- it needs native wheels: `cedarpy`, and `rpds-py` through `jsonschema`;
- it needs local fsync for the decision log ([ADR-0007](0007-sync-versus-event-driven.md)).

## Options for central mode

| Option | For | Against |
|---|---|---|
| **OCI container image** (`stateway serve`: MCP over Streamable HTTP, `/health`, `/ready`) on any container platform | Portable. Supports native wheels and local disk. | The operator runs a service. |
| Python on a serverless isolate runtime (for example Python Workers) | No servers. Fast cold starts. | As of the 2026-09 docs, Python Workers support only pure-Python and PyEmscripten packages, so `cedarpy` and `rpds-py` are excluded. No local fsync. |
| Run only inside each agent process | Simplest. | No shared catalog or allowlist service for clients that aren't written in Python. |

## Decision

1. **Library first.** The harness embeds the PEP, the decision point and the gateway.
2. **Central mode is one container image.** That image runs the gateway proxy and a decision
   API.
3. **The reference deployment uses Cloudflare**, with each managed piece mapped to its
   equivalents:

| Need | Reference deployment | Equivalents |
|---|---|---|
| Run the service | Containers (generally available since 2026-04-13), behind a Worker that routes requests and serves `/health` and `/ready` | ECS/Fargate, Cloud Run, Kubernetes |
| Bundles, decision segments | R2 | S3, GCS |
| Durable escalation | Workflows `waitForEvent`; on timeout it throws, and stateway treats that as deny | Step Functions callbacks, GCP Workflows callbacks |
| User authentication and data-loss prevention in front of MCP | Access with MCP server portals (open beta) | An identity-aware proxy plus a DLP gateway |
| Decision analytics | Basin Pipelines (generally available), writing to Iceberg on R2 | Firehose to S3 Tables, Pub/Sub to BigQuery |
| Live fan-out (optional) | K2 (public beta) | Kafka, Kinesis, Pub/Sub |

**Redundancy is switched on per deployment by a flag, off by default.** With
`STATEWAY_DECISION_LOG_REPLICA` set, the shipper writes each decision segment to a second store,
for example a second bucket or an S3 bucket. Policy and skill bundles are pinned by digest,
so any copy of a bundle can be verified.

## Why the others lost

- **Isolate-only:** native dependencies and fsync rule it out today.
- **Embedded-only:** leaves out clients that aren't Python.

## Consequences

Phase 3 delivers the library and an offline example. The container image and the Cloudflare
deployment adapters (Workflows approver, R2 shipper) are tracked as follow-up work.

## Revision, 2026-11-30: findings from checking the reference deployment

Checking the platform documentation before building the adapters changed the plan.

**Cloudflare**

- **Containers have no durable local disk.** All disk is ephemeral: a container that sleeps,
  restarts or is replaced in a rollout starts from a fresh disk. Snapshots (public beta)
  capture a point in time, and a FUSE mount of R2 doesn't give per-write `fsync`. The decision
  log, which must be durable before a tool runs, can't live on a container's disk. Running
  central mode on Containers needs a different log backend, such as a Durable Object's SQLite
  storage.
- **R2 fits as the shipping destination.** Its S3 API applies `If-None-Match: *` atomically,
  so write-once shipping works unchanged, and bucket locks provide write-once retention.
- **Workflows can drive approvals from outside Workers.** Instances can be created and sent
  events over the REST API.
- **Access service tokens carry no `sub`.** The client ID is in `common_name`, so agents and
  human approvers would be identified by different claims.

**Google Cloud**

- **Cloud Run has no durable local disk either.** The container filesystem, in-memory volumes
  and ephemeral disk are deleted when an instance stops. Filestore over NFS persists, but its
  smallest tier costs on the order of $200 a month and `flock` over NFS is unreliable for the
  single-writer lock.
- **A regional persistent disk works unchanged.** On GKE or Compute Engine it replicates
  synchronously across two zones, and `fsync` and `flock` behave as on a local disk.
- **IAP works with `jwt` mode through configuration alone.** It sends an ES256 assertion in
  `x-goog-iap-jwt-assertion`, signed with keys published as a JWK set at
  `https://www.gstatic.com/iap/verify/public_key-jwk`, with issuer
  `https://cloud.google.com/iap`, the backend's audience, and the caller in `email`. IAP
  assertions carry no custom claims, so `intent_claim`, `tenant_claim` and RFC 8693
  delegation aren't available behind IAP. IAP can protect a Cloud Run service directly,
  without a load balancer.

**Options for one tenant** (list prices on 2026-11-30, low traffic, always on; check current
pricing before relying on them):

| Option | Log storage | Approximate monthly cost | Notes |
|---|---|---|---|
| Local Docker (`make serve`) | Docker volume | $0 | For development. |
| Compute Engine VM | Regional persistent disk | $15 to $35 | Cheapest cloud option. Reach it privately over IAP TCP forwarding or a tunnel to avoid a load balancer. |
| GKE Autopilot StatefulSet | Regional persistent disk | about $40 | The first Autopilot cluster's management fee is covered by GKE's monthly credit; a load balancer adds about $18. |
| Cloud Run with a database-backed log | Cloud SQL or Firestore | $10 to $30 | Needs a new log backend. Scales to zero and to many tenants. |
| Cloudflare Containers with a Durable Object log | Durable Object SQLite | about $15 | Needs a new log backend and a Worker. |

**Revised decision**

1. During development, central mode runs locally with `make serve`
   (`deploy/local/compose.yaml`).
2. The first cloud deployment, when needed, is one tenant on Compute Engine or GKE Autopilot
   with a regional persistent disk, behind IAP. Shipped segments go to R2 with a bucket lock.
3. A database-backed decision log, which Cloud Run or Cloudflare Containers would need, is
   deferred until scale calls for it. It would sit behind the same `DecisionLog` interface, so
   both platforms could share one design.
