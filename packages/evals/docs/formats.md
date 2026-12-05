# Format: `stateway.evals.v1`

Schema: [evals.schema.json](evals.schema.json). Example:
[examples/governed_docs/evals.toml](../../../examples/governed_docs/evals.toml).

## `stateway.evals.v1`: an app's eval cases

TOML, kept in Git with the app and named by `evals` in the app manifest. Unknown keys are
refused. The file holds a `format` line and one `[[cases]]` table per case.

| Key | Meaning |
|---|---|
| `id` | Lowercase words joined by hyphens. Unique for the agent. |
| `agent` | The agent that runs the case |
| `intent` | The intent the run is bound to |
| `prompt` | What the agent is asked |
| `skill` | Optional. The skill this case measures; an ablation runs the case with and without it. |
| `user` | Optional. The user the run acts for. Defaults to whoever runs the evals. |
| `expected_tools` | Tools the agent must run, in order |
| `allowed_tools` | Tools it may also call without a penalty |
| `expected_denied` | Exactly the calls that must be denied, in order |
| `answer_contains` | Text the final answer must contain, ignoring case |
| `mode` | `in_order` (default) tolerates extra calls; `exact` needs the identical sequence |

`stateway check` refuses a case that names an agent the registry lacks, an intent the agent
doesn't declare, or a skill the agent doesn't use.

A case's prompt is written by the app's author and reviewed with the app. Eval results hold
case IDs, counts and the grader's reasons, never model output.
