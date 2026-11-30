# ADR-0007: Decisions are synchronous; export is asynchronous; no Kafka or Flink

**Status:** proposed, 2026-11-30

## Context

Every tool call needs a decision before it runs. Guardrail decisions sit in the execution
path under a strict latency budget [U-SEC]. Decision records feed several consumers: audit,
replay, evals and a SIEM. Waehner recommends Kafka for high-volume, multi-consumer, ordered,
auditable data [W-MCP], but his posts carry no affiliation disclosure and repeatedly promote
Kafka [W-TD][W-MCP].

## Options

| Concern | Synchronous | Event-driven |
|---|---|---|
| Policy decision | **Chosen.** In-process Cedar; no network. | Rejected: an action can't wait on a consumer. |
| Decision record | **Chosen.** A local append plus fsync before the action. The local log doubles as the outbox. | Rejected as the primary path: if the broker is unavailable, audit is either lost or blocks. |
| Export to the object store, SIEM, analytics | Rejected: would put remote I/O on the hot path. | **Chosen.** A background shipper sends segments. |
| Escalation | Rejected: holding a request open across a human approval is fragile. | **Chosen.** Pause, wait for an approval event, resume. Timeout means deny. |

## Kafka or Flink?

**Not required.**
- **Volume.** Decision volume equals tool-call volume, roughly a few per agent turn.
- **Ordering.** Ordering matters only within one run, and the hash chain already provides it.
- **Consumers.**
  - Replay and evals read segments in batches from the object store.
  - Analytics can ingest segments into Iceberg tables.
  - None of these needs stream joins, windowed aggregation or exactly-once stream
    processing, which are the requirements that would justify Flink.

If several independent consumers need live fan-out, the shipper interface accepts a
durable-log sink: Kafka, Kinesis, Pub/Sub, or Cloudflare K2 (public beta). That is
configuration, not architecture.

## Consequences

The decision log's local durability is the throughput limit: one fsync per decision. Measure
it in Phase 3. If it limits throughput, batch records within a single tool batch, because
those decisions are known together.
