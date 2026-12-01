# doris-policy

The behavior plane: a policy registry (agents, intents, constraints, declared tool inputs),
a deterministic decision point built on [Cedar](https://www.cedarpolicy.com/), an
append-only audit log, approvals for escalations, and replay of recorded decisions against
candidate policies.

```python
from pathlib import Path
from doris_policy import (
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
  need approval, and constraints (`allowed_prefixes`, `denied_patterns`, `max_value`) on a
  tool's declared inputs. Org constraints and revocations apply to every agent and cannot be
  removed by an agent record.
- **Decisions:** `allow`, `deny` or `escalate`, each with a reason code, reasons, and the
  IDs of the policies that decided it. Unknown agents, intents, tools or inputs are denied,
  and so is any evaluation error.
- **Audit log:** `DecisionLog.append()` fsyncs a hash-chained record before returning.
  `verify_decision_log()` detects edits, deletions and reordering.
- **Approvals:** `request_approval()` denies on timeout or approver failure.
  `DenyAllApprover` is the default.
- **Shadow and replay:** decide with a second `PolicyDecisionPoint(mode="shadow")`, or
  `replay(read_decisions(path), candidate)` to see which recorded decisions would change.

Formats: [docs/formats.md](docs/formats.md). Design: ADR-0001 and ADR-0004 in
[docs/architecture/adr](../../docs/architecture/adr).
