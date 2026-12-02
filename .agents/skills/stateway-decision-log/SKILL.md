---
name: stateway-decision-log
description: Change the stateway decision log, its hash chain, compaction, segment shipping, the replica or replay.
---

# Decision log

`DecisionLog.append` in `packages/policy/src/stateway_policy/decision_log.py` writes one JSONL
record, fsyncs it and only then returns. The enforcement point calls it before a tool runs, and
a failed write raises `DecisionLogError`, which every caller treats as a denial. Never move the
append after the effect, buffer it, or make it best effort.

Appends are all-or-nothing. `_write_durably` completes short writes or truncates back to the
starting size; if that rollback fails, the log refuses every later write until restart, because a
record must never chain onto a partial one. At startup `_tail` trims bytes after the last
newline, since a partial line was never acknowledged, and refuses to open a log whose last
record doesn't hash to its own `hash`, so a new record never chains onto an edited one. The
first append to a new file also fsyncs its directory. `healthy` is false once the log is closed
or poisoned; the service's `/ready` reports it.

One writer owns a log. `DecisionLog` takes an exclusive `flock` on `<log>.lock` (not the log
itself, which compaction replaces) and holds it until `close()`. Tests that reopen a log must
close the first writer. `Enforcer` calls `append` through `asyncio.to_thread`, so the fsync
never blocks the event loop.

Each record's `hash` is the SHA-256 of its canonical JSON (sorted keys, compact separators,
`hash` omitted) and its `prev_hash` is the previous record's hash, starting from
`GENESIS_HASH`. Any change to `DecisionRecord`, `DecisionRequest`, `Decision` or
`ApprovalOutcome` changes what is hashed; treat it as a format change and follow
[stateway-formats](../stateway-formats/SKILL.md). Old records must still verify.

`compact(through_sequence)` rewrites the file atomically with a `stateway.decision.anchor.v1`
first line that carries the chain forward, then fsyncs the file and its directory. Compact only
records that every shipping destination has shipped; the service uses the minimum
`shipped_sequence` across shippers minus `retain_local_records`. An anchor anywhere but line one
fails verification, and anchors are never shipped. Compaction holds the append lock only to
snapshot the file size and, at the end, to copy records appended meanwhile and swap the file;
keep the slow copy (`_write_compacted`) outside it.

`SegmentShipper` in `shipping.py` runs after the decision and fails open: an unavailable store
delays segments but never blocks a call. Segments are exact byte copies named
`<prefix>/<log_id>/<first>-<last>.jsonl`, and each destination keeps its own checkpoint in
`<log>.ship-<name>.json`, so the replica never holds back the primary. The checkpoint's byte
offset is a hint valid only for the file it names (`file_id`, the device and inode): after
compaction replaces the file, `_read_batch` scans from the start in `max_bytes` windows past
records already shipped, however large the retained head is, and saves a checkpoint for the
new file even when nothing is new. `_attempt` reports a stall (a `DecisionLogError` in
`status.last_error`) when records written before a flush are still unshipped after it, so
`/ready` shows a destination that stops making progress. A crash between upload and
checkpoint can produce overlapping segments. Segments are write-once: `_ship_once` uses
`ObjectStore.put_new`, accepts an existing identical object as shipped and refuses a different
one. Stores must keep the create atomic (`os.link` for files, `If-None-Match: *` for S3).
`verify_segments` accepts an overlap only when the records are byte-identical. Keep the shipper correct when the local file is rewritten by
compaction. The local chain alone can't detect a rewrite by someone with write access to the
file, so `cross_verify` checks a local log against its shipped segments, catching forged anchors
over unshipped records and tail truncation. Operators run these through
`stateway verify-log` and `stateway verify-segments` (`packages/service/src/stateway_service/cli.py`);
keep those read-only and lock-free so they work against a live log.

One shipment per destination runs at a time (`SegmentShipper._shipping`), because uploads and
checkpoint writes reuse file names. `run` shields an attempt in progress from cancellation:
its upload runs in a thread that cancelling the task can't stop, so the shutdown `flush` must
wait for it rather than race it.

`replay` in `replay.py` re-decides enforced records against a candidate bundle and skips shadow
records. It works only because records hold exactly the declared policy inputs.

Run `uv run pytest packages/policy/tests/test_compaction.py packages/policy/tests/test_shipping.py
packages/policy/tests/test_policy.py`. The Hypothesis tests there cover edits, reordering and
interleaved compaction and shipping. See
[ADR-0004](../../../docs/architecture/adr/0004-trace-store.md) and
[ADR-0007](../../../docs/architecture/adr/0007-sync-versus-event-driven.md).
