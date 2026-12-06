# stateway

stateway is a governed agent harness. Agents run in a loop where every tool call passes a policy
enforcement point. That point asks a deterministic decision point (Cedar) whether the call
fits the session's declared intent, and records the decision in a hash-chained audit log
*before* the call runs. Traces carry identifiers, versions and decision reasons, never
prompts or tool content.

## Try it offline

Requires Python 3.14 and uv >= 0.11.29.

```sh
uv sync --locked
uv run python -m examples.governed_docs /tmp/stateway-example
```

The example runs one agent with two skills against one MCP server, using a recorded model:

```text
  load_skill  allow allow (permitted): 'load_skill' is permitted for intent 'answer_question' [policies: agent:docs-assistant/skills]
  read_doc    allow allow (permitted): 'read_doc' is permitted for intent 'answer_question' [policies: agent:docs-assistant/intent:answer_question/allow:read_doc]
  write_doc   deny  deny (out_of_intent): 'write_doc' is outside intent 'answer_question', which allows list_docs, read_doc
```

Add `--select-intent` to choose the session intent from the request instead. The example's
request both asks a question and asks for a fix, so the rule-based decider escalates rather
than guessing:

```text
Intent selection: escalate answer_question (answer_question=0.67, update_docs=0.33; rules:sha256:...)
No intent bound: confirm the intent with the user before running the agent.
```

The output directory contains:

| File | What it shows |
|---|---|
| `decisions.jsonl` | the verified audit log |
| `trace.jsonl` | content-free trace; the denied call carries `reason_code: out_of_intent` |
| `policy-bundle.json` | the compiled Cedar policies |
| `tool-catalog.json` | `delete_doc` exists on the server but stays disabled, so it is never offered |
| `skills-bundle/` | the digest-pinned skills |

## Packages

| Package | Role |
|---|---|
| [stateway-harness](packages/harness/README.md) | Agent loop, model provider protocol (OpenAI-compatible and recorded), progressive skill loading, guard hooks |
| [stateway-runtime](packages/runtime/README.md) | Hosted runs: run lifecycle, limits and the `stateway.run.v1` event stream |
| [stateway-policy](packages/policy/README.md) | Policy registry, Cedar decision point, audit log, approvals, shadow mode and replay |
| [stateway-gateway](packages/gateway/README.md) | MCP tool gateway with a disabled-by-default catalog and per-agent allowlists |
| [stateway-skills](packages/skills/README.md) | SKILL.md loading and lint, tiers, eval-gated promotion, digest-pinned bundles |
| [stateway-evals](packages/evals/README.md) | Golden cases, trajectory grading, with/without-skill ablation |
| [stateway-knowledge](packages/knowledge/README.md) | Knowledge sources: the search result format and keyword search over a folder of files |
| [stateway-channels](packages/channels/README.md) | The Slack channel: agents answer in threads, for the person who asked |
| [stateway-service](packages/service/README.md) | Central mode: MCP gateway proxy and decision API behind verified identity, with `/health` and `/ready`; `stateway serve` and a container image |
| [stateway-telemetry](packages/telemetry/README.md) | OpenTelemetry GenAI spans and the content-free `stateway.trace.v1` format |

## Central mode

`docker build -t stateway-service .` builds the service image. It serves the tool gateway as an
MCP proxy (`/mcp`) and a decision API (`/v1/decisions`) for many agents. The agent is
always taken from a verified identity, either a signed token from an identity-aware proxy
or hashed static tokens for local use, and never from the request. See
[packages/service/README.md](packages/service/README.md).

An app is described by a `stateway.toml` manifest; `stateway check` validates it and
`stateway build` turns it into a pinned release directory that the service loads by digest.

The architecture, its decisions and the source audit are in
[docs/architecture](docs/architecture/02-reference-architecture.md).

## Development

Supported platforms: Linux (x86_64 and arm64) and macOS on Apple silicon. Intel Macs are not
supported, because `cryptography`, which signing and token verification rely on, no longer
publishes Intel macOS wheels.

```sh
make sync    # install the locked workspace
make check   # lint, formatting, types, tests and the isolated release check, as CI runs them
make help    # list every target
```

`make schemas` regenerates the JSON Schemas for the versioned formats. The test suite fails
when they are out of date. `make audit` checks every locked dependency against known
advisories.

### Central mode on your machine

`make serve` provisions `build/local/` from the governed docs example and starts the service in
Docker on `http://127.0.0.1:8080`, in front of the example docs MCP server. The decision log,
approvals and shipped segments live on a Docker volume and survive restarts. `make serve-stop`
stops the stack and keeps the volume.

The stack uses `jwt` mode with a local signing key (`build/local/signing-key.pem`, which stays
on your machine). Agent tokens bind the session intent, and can act for a user:

```sh
make serve
make token ARGS="--intent answer_question"                          # agent token
make token ARGS="--intent update_docs --user dana@example.com"      # agent acting for a user
make token ARGS="--approver"                                        # approver token
make approvals ARGS="list"                                          # act as the approver
make approvals ARGS="approve dec_... --reason 'Checked the change'"
docker compose -f deploy/local/compose.yaml exec stateway \
  stateway verify-log --config /etc/stateway/service.toml
docker compose -f deploy/local/compose.yaml kill -s HUP stateway   # reload policy and [revoked]
```

To run the example agent with a real model, use `make agent`. It works with any
OpenAI-compatible endpoint and defaults to a local [Ollama](https://ollama.com) at
`http://127.0.0.1:11434/v1`; pick a model that supports tool calling.

```sh
make agent INTENT=answer_question MODEL=qwen3.6:27b PROMPT="How often does on-call rotate?"
make agent INTENT=update_docs AS_USER=dana@example.com MODEL=qwen3.6:27b \
  PROMPT="Update docs/oncall.md to say on-call rotates every Tuesday."
```

The `update_docs` write waits until an approver decides it with `make approvals` in another
shell.

`make eval MODEL=qwen3.6:27b` evaluates the example's two skills, `answer-from-docs` and
`update-docs`, with the same model. Golden cases run in process with policy enforced, once
with every skill and once with the skill under test removed, and the report gives each
skill's `EvalEvidence` for its digest and whether it would pass promotion to the `core`
tier. Writes are denied in evals, so the update cases check that the assistant reads first
and reports the denial. Add `SKILL=update-docs` to evaluate one skill. Models aren't
deterministic, so `REPEAT=3` runs every case three times and averages the rates; the
evidence still counts distinct cases. Your own agents use the harness's `CentralService` (see
[packages/harness/README.md](packages/harness/README.md)) or any MCP client.

## Security

See [SECURITY.md](SECURITY.md) for the security model, known limitations and how to report
a vulnerability.

## License

MIT, copyright 2026 Blake Bauman. See [LICENSE](LICENSE).
