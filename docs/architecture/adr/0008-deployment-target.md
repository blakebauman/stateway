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
