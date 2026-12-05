# stateway-policy

The behavior plane: a policy registry (agents, intents, constraints, declared tool inputs),
a deterministic decision point built on [Cedar](https://www.cedarpolicy.com/), an
append-only audit log, approvals for escalations, and replay of recorded decisions against
candidate policies.

```python
from pathlib import Path
from stateway_policy import (
    DecisionRequest,
    PolicyDecisionPoint,
    compile_bundle,
    load_registry,
)

bundle = compile_bundle(load_registry(Path("registry.toml")))  # validated against a Cedar schema
pdp = PolicyDecisionPoint(bundle)
decision = pdp.decide(
    DecisionRequest(
        agent_id="docs-assistant",
        tool="write_doc",
        intent="answer_question",
        inputs={"path": "docs/onboarding.md"},
    )
)
print(decision.explain())
# deny (out_of_intent): 'write_doc' is outside intent 'answer_question', which allows ...
```

- **Registry:** each agent has intents; an intent lists allowed actions, actions that
  need approval, and constraints on a tool's declared inputs: `allowed_prefixes`,
  `denied_patterns` (optionally `case_insensitive`), `max_value` and `min_value`. Declare
  path arguments with the `path` input type: only normalized relative paths are accepted,
  so `../` traversal and absolute paths are denied before constraints run. Org constraints and revocations apply to every agent and cannot be
  removed by an agent record.
- **Delegation:**
  - `Delegation(users=("*@example.com",))` on an org, agent or intent requires a verified user
    that the agent acts for, matching one of the patterns. Without one, the call is denied
    with the delegation policy's ID.
  - `DecisionRequest.on_behalf_of` carries that user. It is recorded in the decision log and
    shown to approvers, but never written to traces.
- **Decisions:** `allow`, `deny` or `escalate`, each with a reason code, reasons, and the
  IDs of the policies that decided it. Unknown agents, intents, tools or inputs are denied,
  and so is any evaluation error.
- **Audit log:** `DecisionLog.append()` fsyncs a hash-chained record before returning.
  `verify_decision_log()` detects edits, deletions and reordering. It ignores a last line
  without its newline, a write still in progress, so it can check a live log.
- **Revocations:** `Enforcer(revocations=Revocations(agents=..., tools=...))` denies listed
  agents and tools before policy, as `revoked_agent` or `revoked_tool`, and again after an
  approval wait. Assign `enforcer.revocations` or `enforcer.pdp` to change them at runtime.
- **Approvals:** `request_approval()` denies on timeout or approver failure.
  `DenyAllApprover` is the default. `QueueApprover` waits for a person to resolve the request
  in a SQLite-backed `ApprovalQueue`. Rows expire on timeout and at startup, so a late
  approval never applies to a call that was already denied.
- **Intent selection:**
  - `select_intent(agent, request, decider, bands)` asks a typed `Decider` to choose among
    the agent's declared intents only.
  - `RuleDecider` is deterministic: pattern matches become probabilities, and its version is
    a digest of its rules.
  - `IntentBands` maps the probability to `bind`, `escalate` or `refuse`. A tie at the top
    always escalates.
  - The decider's answer never enters a policy decision (ADR-0006).
- **Shipping:**
  - `SegmentShipper` copies sealed runs of the local log to an `ObjectStore`
    (`FileObjectStore` here; an S3-compatible store is in `stateway-service`). Segments are
    write-once: a store implements `put_new`, which creates a key only if it doesn't exist,
    as one atomic step.
  - Shipping fails open: the local fsync still gates every action.
  - `verify_segments()` checks the chain across shipped segments.
  - `DecisionLog.compact()` drops shipped records locally and leaves an anchor line, so
    the trimmed log still verifies and new appends continue the chain. Appends continue
    while it copies the kept records.
- **One writer:** `DecisionLog` holds an exclusive lock on `<log>.lock` until `close()` (or
  the end of a `with` block). A second writer, in this process or another, raises
  `DecisionLogError` instead of forking the chain.
- **Reading:** `read_decisions(path)` yields every record in order, and
  `recent_decisions(path, limit=...)` reads the newest from the end of the file. Neither
  takes the writer's lock, so both work on a live log.
- **Shadow and replay:** decide with a second `PolicyDecisionPoint(mode="shadow")`, or
  `replay(read_decisions(path), candidate)` to see which recorded decisions would change.

Formats: [docs/formats.md](docs/formats.md). Design: ADR-0001 and ADR-0004 in
[docs/architecture/adr](../../docs/architecture/adr).
