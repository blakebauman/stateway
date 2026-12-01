# Formats: `doris.trace.v1`

One JSON object per line. Schema: [trace.schema.json](trace.schema.json). Golden fixture:
[tests/fixtures/trace.jsonl](../tests/fixtures/trace.jsonl).

Every event has `schema`, `type`, `ts` (UTC), `run_id` and `tenant_id`. Event types:

| `type` | Adds |
|---|---|
| `run_started` | agent ID and version, model, session intent, policy bundle digest, skill bundle digest |
| `model_call` | turn, model, input and output tokens, duration, finish reason |
| `skill_loaded` | turn, skill name, version and digest |
| `tool_call` | turn, call ID, tool, decision ID, outcome, reason code, policy IDs, executed, is_error, duration, and the active skill name and version |
| `run_ended` | reason, turns, token totals |

Events never contain prompts, model output, tool arguments or tool results. The models reject
unknown fields, so adding content requires a new schema version. A `tool_call` event explains a
denial through `reason_code` and `policy_ids`; the full reasons are in the decision log under
the same `decision_id`.

Compatibility: new optional fields keep `v1`. Removing or retyping a field requires `v2`.
