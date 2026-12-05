# Formats: `stateway.run.v1`

Schema: [run-event.schema.json](run-event.schema.json). Golden fixture:
[tests/fixtures/run-events.jsonl](../tests/fixtures/run-events.jsonl).

The events of one hosted run, sent to the caller that started it. This is a wire format: it
carries content and is never stored.

Every event has `schema`, `type`, `run_id` and `sequence`. `sequence` counts from 1 within a
run, and a reader resumes by naming the last one it saw.

| `type` | Adds |
|---|---|
| `run_started` | agent ID and the session intent |
| `text` | turn and a piece of model text, in order |
| `tool_call_proposed` | turn, call ID and tool. The decision is still to come; a call waiting for an approval stays here until someone decides it. |
| `tool_call` | turn, call ID, tool, `decision` (decision ID, outcome, reason code, policy IDs, message), `executed` and `is_error` |
| `run_ended` | `end_reason` (`completed`, `max_turns`, `error`, `cancelled`, `timeout`), turns, token totals, and an `error` code or provider message |

`run_ended` is always the last event. `arguments` on `tool_call_proposed` and `result` on
`tool_call` are present only when the caller is allowed to see tool content; otherwise they
are null. `decision.outcome` is what policy decided, so an `escalate` that an approver allowed
has `executed` true. The full decision is in the decision log under the same `decision_id`.

Compatibility: new optional fields and new event types keep `v1`, so readers should skip
event types they do not know. Removing or retyping a field requires `v2`.
