# stateway-telemetry

Content-free tracing for governed agents. `TraceRecorder` writes `stateway.trace.v1` events to
sinks and mirrors each one as an OpenTelemetry span that uses the GenAI semantic conventions
(`gen_ai.operation.name`, `gen_ai.agent.id`, `gen_ai.tool.name`, token usage). Spans also
carry `stateway.skill.name`, `stateway.skill.version`, `stateway.decision.*` and
`stateway.policy.bundle_digest`.

```python
from pathlib import Path
from stateway_telemetry import JsonlTraceSink, TraceRecorder

recorder = TraceRecorder([JsonlTraceSink(Path("trace.jsonl"))])
```

Spans go to whatever tracer provider the process configures. Without an OpenTelemetry SDK,
they are no-ops.

- **No content:** events have no fields for prompts, model output, tool arguments or
  results, and they reject unknown fields.
- **Fail-open:** a sink or span error drops that record and increments
  `TraceRecorder.dropped`; it never stops an agent. Audit durability belongs to the decision
  log in `stateway-policy`.
- **Summaries:** `recent_events(path, max_bytes=...)` reads the events at the end of a
  trace file and skips lines that are cut off, and `summarize_runs(events)` gives one
  `RunSummary` per run: calls, denials, tokens and how the run ended.

Format: [docs/formats.md](docs/formats.md).
