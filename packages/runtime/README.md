# stateway-runtime

Run lifecycle for hosted agent runs: start a run in the background, read its events, cancel
it, and forget it. See [ADR-0009](../../docs/architecture/adr/0009-hosted-runs.md).

- `RunManager.start(agent, prompt, session, agent_id=..., owner=...)` starts a
  `stateway_harness.Agent` as a background task and returns its `RunStatus` at once.
  `history` passes earlier user and assistant text from the same conversation.
- `RunManager.events(run_id, owner, after=N)` yields the run's `stateway.run.v1` events with
  a sequence above `N` and waits for new ones until the run ends, so a reader that lost its
  connection resumes from the last sequence it saw.
- `RunManager.status` and `RunManager.cancel` read and stop a run. `aclose` cancels every
  run in flight.
- The owner is the verified subject that started the run. Any other subject gets
  `RunNotFound`, the same as for a run that doesn't exist.
- `RunLimits` caps runs in flight (in total and per owner), how long one run may take, how
  much content its event buffer may hold, and how long a finished run stays readable. A start
  over a limit raises `RunLimitExceeded`.

Runs and their events live in memory only. Events carry model text, and tool arguments and
results when the run was started with `tool_content=True`, so they must never be written to
disk, logged, or copied into a trace or decision record. The policy decision for each tool
call is still made and recorded by the agent's guard before the tool runs.

The event format is described in [docs/formats.md](docs/formats.md).
