# stateway-harness

The governed agent loop. Each turn it:
1. offers the model only the tools visible to the agent;
2. validates tool arguments against their JSON Schema;
3. passes only declared policy inputs to the guard hooks, which run before and after every
   tool call;
4. runs tools that were allowed;
5. emits content-free trace events tagged with the active skill and its version.

**Components:**
- **`ModelProvider`:** a protocol, with `OpenAICompatibleProvider` (streaming, retries only
  before output starts) and `RecordedProvider` for offline runs.
- **`PolicyGuard`:**
  - checks gateway visibility, then asks the decision point;
  - sends escalations to an approver;
  - appends to the audit log *before* returning. If anything fails, including the log
    write, the call is denied.
- **Skills:** the system prompt lists skill names and descriptions only. The model calls the
  built-in `load_skill` tool, which also passes through the guard, to read a skill body.
  If a body can't be read, the model gets a generic error and the file path goes only to
  the log.
- **`Session`:** binds a run to exactly one declared intent. `on_behalf_of` names the
  verified user the run acts for; the embedding application sets it, never the model.
- **`open_session()`:** chooses that intent from the request with a `Decider` from
  `stateway-policy`. It returns a session only when the decider is confident enough to bind,
  and records an `intent_selected` trace event either way. The request text is not recorded.
- **Prompt composition:** uses PEP 750 template strings. Skill names and descriptions are
  untrusted text from other teams, so each interpolation is flattened to one bounded line.

- **Central mode:** `CentralService` runs the loop against a stateway service instead of an
  in-process decision point. The service decides and records every tool call, asks for
  approval when needed, and returns its decision with each result, so traces and
  `RunResult` show what it decided. The token identifies the agent (and any delegated user),
  and the session's intent and run ID are sent as headers. Only the service's tools can be
  called. Skills come from the service as well: it offers `load_skill` for the agent's
  assigned skills, so don't give the agent a local skill bundle in central mode.

  ```python
  async with CentralService("http://127.0.0.1:8080", token=token, session=session) as central:
      agent = Agent(provider, config, tools=central.tools, guard=central.guard, telemetry=telemetry)
      result = await agent.run(prompt, session)
  ```

  The read timeout (330 seconds by default) must outlast the service's approval timeout.

- `Agent.run(prompt, session, history=..., observer=...)` takes two optional arguments.
  `history` is earlier user and assistant text from the same conversation, which the caller
  holds; it can't carry tool calls. `observer` is called with each `AgentEvent` as it happens:
  `TextEmitted`, `ToolCallProposed` before a call is decided, and `ToolCallFinished` with the
  decision and what the model received. Events carry content, so keep them out of traces and
  logs.

See [examples/governed_docs/run.py](../../examples/governed_docs/run.py) for full wiring.

Format: [docs/formats.md](docs/formats.md).
