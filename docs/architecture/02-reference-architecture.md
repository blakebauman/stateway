# Phase 2: reference architecture

This architecture builds on the Phase 1 audit ([01-audit.md](01-audit.md)), and its source
keys mean the same thing here. The architecture is vendor-neutral. Product choices live in
the ADRs in [adr/](adr/), and only [ADR-0008](adr/0008-deployment-target.md) names a
reference deployment.

## 1. Logical architecture

stateway separates two **planes**. Three **lifecycle stages** run across both.

| | Capability plane: *what an agent can do* | Behavior plane: *whether this action fits* |
|---|---|---|
| **Provisioning time** | Skills are validated, linted, tiered, and promoted only with eval evidence. Tools are onboarded **disabled**; owners enable them and approve description changes. | Agent records (owner, persona, intents, constraints, risk tier) are validated, then compiled into a signed policy bundle. Unknown tools or intents are rejected. |
| **Runtime** | Progressive skill loading. A per-agent tool allowlist decides what the model sees. Bounded tool execution. | A guard hook (PEP) runs before and after every tool call, consulting a deterministic decision point (PDP). The outcome is allow, deny, or escalate, and every outcome is appended to the audit log. |
| **Continuous assurance** | Telemetry recorded without content; evals and ablation; skill regressions; tool descriptions monitored for changes. | Shadow mode; candidate policies replayed against recorded decisions; re-evaluation when a model or bundle changes. |

**Design rules**, from the audit and the brief:
1. **Deny by default.** Unknown tools, disabled tools, unregistered agents, errors and
   timeouts all produce *deny*.
2. **The decision point is deterministic.** Classifiers and decision models may supply
   *inputs* to it, and each input carries its version. They are never the final authority
   ([ADR-0001](adr/0001-policy-engine.md), [ADR-0006](adr/0006-typed-decisions.md)).
3. **Content stays out by default.** Traces and decision records hold metadata and declared
   policy inputs only. Prompts, file bodies and tool outputs are never recorded unless an
   operator turns on the separate content store [U-SK][U-SEC].
4. **Layering only adds.** Organization, team and agent layers can add constraints. A lower
   layer can never remove one [U-SK].
5. **Every decision is recorded before its effect.** If a decision cannot be written durably
   to the audit log, the action does not run.

### Session intent instead of semantic guessing

Uber checks whether an action *fits the request* using models [U-SEC]. stateway makes that
check deterministic instead:
- Each session is bound to **one declared intent** from the agent's permitted intents. The
  calling application sets it, or a typed decision step chooses it at session start
  ([ADR-0006](adr/0006-typed-decisions.md)).
- An intent names the actions (tools) it allows, plus the constraints on their declared
  inputs.
- A call outside the session's intent is denied, and the deny record names the intent and
  the policy that matched.

This trades flexibility for predictability. Uber reports that "explicit intents and
constraints" were its most effective mitigation [U-SEC].

## 2. Component catalog

All components are libraries first. [ADR-0008](adr/0008-deployment-target.md) explains how
they also deploy as a service.

| Component | Responsibility | Interfaces | Data it owns | Failure mode (why) | Package |
|---|---|---|---|---|---|
| **Agent runtime** | Runs turns: build the request, stream the model, validate tool arguments, call the guard hooks, run tools, append results in order. | `Agent.run() -> AsyncIterator[AgentEvent]`; `Tool` protocol; hook protocols | In-memory run state | **Fail-closed per call.** A guard error aborts that call and the model receives a tool error. | `stateway-harness` |
| **Model provider** | Streams chat completions through a protocol, so no vendor is required. | `ModelProvider.stream(ChatRequest)`; OpenAI-compatible adapter; recorded (offline) adapter | None | Bounded retry, then a run error. No effect on policy. | `stateway-harness` |
| **Skill loader** | Offers each skill's name and description; loads the body and resources only on invocation. | `SkillIndex.describe()`, `SkillIndex.load(name)` | Bundle cache, pinned by content digest | **Fail-closed.** If the digest doesn't match or the bundle is missing, the run doesn't start. An invalid skill is simply not offered. | `stateway-harness` (uses `stateway-skills`) |
| **Skill registry and promotion gate** | Validates and lints `SKILL.md`, assigns tiers (always-on, core, domain), and promotes a skill only when an eval report passes. | `validate(path)`, `promote(skill, tier, report)`, `build_bundle()` | Skill manifests, tier assignments, promotion records | **Fail-closed.** Without a passing report, nothing is promoted. | `stateway-skills` |
| **Tool gateway** | MCP client to the upstream servers. Keeps a tool catalog where every tool starts **disabled**, records digests of tool descriptions, enforces per-agent allowlists, and redacts results. | `Gateway.visible_tools(agent)`, `Gateway.call(agent, tool, args)`; MCP over Streamable HTTP in service mode | Tool catalog, enablement and description-approval records | **Fail-closed** for unknown or disabled tools and for unapproved description changes. If the upstream server is down, the call fails as a tool error, never as a bypass. | `stateway-gateway` |
| **Policy registry (PAP)** | Holds the agent records (owner, persona, intents, constraints, risk tier), validates them at provisioning time, and compiles them into a versioned policy bundle. | `register(AgentRecord)`, `compile() -> PolicyBundle` | Registry records, compiled bundles | **Fail-closed when publishing.** At runtime it keeps using the last good pinned bundle. | `stateway-policy` |
| **Decision point (PDP)** | Evaluates a decision request against the bundle and returns allow, deny or escalate, with the policy IDs and reasons that decided it. Enforce and shadow modes. | `PolicyDecisionPoint.decide(DecisionRequest) -> Decision` | None (loads the bundle) | **Fail-closed.** An evaluation error returns *deny* with reason `pdp_error`. Shadow evaluation only logs, so it can't block. | `stateway-policy` |
| **Guard hooks (PEP)** | Before a call: build the decision request from the tool's declared policy inputs and enforce the decision. After a call: check output constraints (size, redaction, data class). | Hooks on the harness tool lifecycle | None | **Fail-closed.** | `stateway-harness` |
| **Approval broker** | Turns an *escalate* into an approval request, then resumes or denies the call. | `Approver.request(ApprovalRequest) -> ApprovalOutcome` | Approval records | **Fail-closed.** A timeout or an unavailable approver means *deny*. | `stateway-policy` (protocol); deployment adapters |
| **Decision log** | Append-only, hash-chained record of every decision (enforced and shadow) and every approval. | `DecisionLog.append(record)`, `DecisionLog.read()`, `verify()` | Decision records | **Fail-closed.** The action waits until the record is durable, because audit is a control in its own right. | `stateway-policy` |
| **Telemetry** | OpenTelemetry spans and metrics using the GenAI semantic conventions. Every event carries the skill and its version. Content is off by default. | OTel tracer and meter; `stateway.trace.v1` JSONL exporter | None (exports only) | **Fail-open.** Records are dropped and counted rather than blocking agents; the decision log already covers audit. | `stateway-telemetry` |
| **Replay and shadow** | Re-evaluates recorded decision requests against a candidate bundle and reports how the outcomes would change. | `replay(log, bundle) -> ReplayReport` | Replay reports | Offline: if it fails, the job fails. | `stateway-policy` |
| **Eval runner** | Golden cases, trajectory grading, and ablation with and without a skill. Produces the reports the promotion gate consumes. | `run_suite(suite, provider) -> EvalReport` | Eval cases, reports | Offline. A missing report blocks promotion. | `stateway-evals` |
| **Run manager** | Runs an agent for a verified caller inside the service: starts the run, buffers its events for that caller, enforces limits, cancels. Tool calls go through the same guard path as every other call. | `RunManager.start()`, `events()`, `cancel()`; `/v1/runs` in service mode ([ADR-0009](adr/0009-hosted-runs.md)) | Runs in flight and their events, in memory only | **Fail-closed per call**, as in the agent runtime. A run over a limit or its timeout ends in error; a restart ends the runs in flight, whose decisions are already recorded. | `stateway-runtime` |
| **App build** | Validates an app's manifest, registry, skills and tool lock, then builds a release: policy bundle, tool catalog, skills bundle and an index that pins each by digest. | `stateway check`, `stateway build`; `release` and `release_digest` in service configuration ([ADR-0010](adr/0010-app-manifest.md)) | The manifest, the tool lock, release directories | **Fail-closed.** A missing tool or a changed tool description fails the build, and the service refuses a release that doesn't match its pinned digest. | `stateway-service` |

**Uber name to stateway component:**

| Uber name | stateway component |
|---|---|
| AI Registry | policy registry (PAP) |
| AI Guard | decision point (PDP) |
| Agent Guard hooks | guard hooks (PEP) |
| MCP Gateway | tool gateway |
| aifx, Skill Workshop | `stateway-skills` CLI |
| Secure AI | the behavior plane |
| Argus | **not built**. Intents are declared by people. A suggestion tool may propose intents, but only a person approves them ([ADR-0005](adr/0005-code-versus-llm.md)). |

## 3. Diagrams

### Context

```mermaid
flowchart LR
  accTitle: stateway system context
  accDescr: Users, owners and approvers interact with the stateway harness, which calls an LLM provider and MCP servers and exports traces and decision logs to observability and audit stores.
  user([User or calling app]) -->|request + session intent| stateway[stateway governed harness]
  owner([Agent and skill owners]) -->|agent records, skills, approvals| stateway
  approver([Human approver]) -->|approve or deny escalations| stateway
  stateway -->|chat completions| llm[(LLM gateway or provider)]
  stateway -->|MCP tool calls| mcp[(MCP servers)]
  stateway -->|OTel traces, metrics| obs[(Observability backend)]
  stateway -->|decision log segments| audit[(Audit store)]
  sec([Security and audit team]) -->|replay, review| audit
```

### Containers

```mermaid
flowchart TB
  accTitle: stateway containers
  accDescr: The harness loop calls guard hooks, which consult the policy decision point, write the decision log, escalate to the approval broker and route allowed calls through the gateway. Evals feed the skill registry and replay reads the decision log. In service mode, the run manager starts the same loop for a verified caller, and the app build produces the pinned bundles and catalog the other components load.
  subgraph harness[stateway-harness]
    loop[Agent loop]
    pep[Guard hooks PEP]
    skl[Skill loader]
    prov[Model provider protocol]
  end
  subgraph gateway[stateway-gateway]
    cat[Tool catalog and allowlists]
    mcpc[MCP client]
  end
  subgraph policy[stateway-policy]
    pap[Policy registry PAP]
    pdp[Decision point PDP]
    log[Decision log]
    appr[Approval broker]
    rep[Replay and shadow]
  end
  subgraph skills[stateway-skills]
    sreg[Skill registry and promotion gate]
  end
  evals[stateway-evals]
  tel[stateway-telemetry]
  runs[Run manager in stateway-runtime]
  build[App build in stateway-service]

  runs -->|starts a run for a caller| loop
  build -->|policy bundle| pap
  build -->|skills bundle| sreg
  build -->|tool catalog| cat
  loop --> pep
  pep -->|DecisionRequest| pdp
  pdp -->|bundle| pap
  pep -->|record| log
  pep -->|escalate| appr
  loop --> skl
  skl -->|pinned bundle| sreg
  loop --> prov
  pep -->|allowed call| cat
  cat --> mcpc
  evals -->|EvalReport| sreg
  rep -->|reads| log
  rep -->|candidate bundle| pap
  loop -.->|spans, metrics| tel
  pep -.->|spans| tel
```

### Tool call: propose, PEP, PDP, outcome, trace

```mermaid
sequenceDiagram
  accTitle: Tool call governance sequence
  accDescr: A model's tool call is validated, checked for gateway visibility, decided by the policy decision point, optionally escalated for approval, durably logged, then executed or denied, with a content-free telemetry span.
  autonumber
  participant M as Model
  participant H as Harness loop
  participant P as Guard hook (PEP)
  participant G as Tool gateway
  participant D as Decision point (PDP)
  participant A as Approval broker
  participant L as Decision log
  participant T as Telemetry
  participant S as MCP server

  M->>H: tool_call(name, args)
  H->>H: validate args (pydantic / JSON Schema)
  H->>P: before_tool_call(call, session)
  P->>G: is tool visible to this agent?
  alt not visible, disabled or description changed
    G-->>P: no
    P->>L: append(deny, reason=tool_not_allowed)
  else visible
    P->>D: decide(principal, action, resource, context)
    D-->>P: Decision(outcome, policy_ids, reasons, bundle_version)
    opt outcome = escalate
      P->>A: request(approval)
      A-->>P: approved, denied or timeout (timeout = deny)
    end
    P->>L: append(decision, inputs, policy_ids, approval)
  end
  L-->>P: durable (hash-chained)
  alt allow
    P->>G: call(agent, tool, args)
    G->>S: tools/call
    S-->>G: result
    G-->>P: redacted result
    P->>P: after_tool_call: output constraints
  else deny
    P-->>H: tool error naming the intent and policy
  end
  P->>T: span with tool, decision and skill version, no content
  H-->>M: tool result or denial
```

## 4. Records

The detailed fields are fixed in Phase 3 as JSON Schemas with `formats.md` entries and golden
fixtures ([ADR-0004](adr/0004-trace-store.md)).

- **`DecisionRequest`** (four parts):
  - principal: agent ID and version, plus a pseudonymous user ID;
  - action: the tool name;
  - resource: the values of the tool's declared policy inputs, such as a path or an amount;
  - context: session intent, risk tier, bundle version, and decision-model outputs, each
    with its model version.
- **`stateway.decision.v1`**: the request above, plus the outcome, policy IDs, reasons, mode
  (enforce or shadow), approval, timestamp, `prev_hash` and `hash`.
- **`stateway.trace.v1`**: run, turn and tool events with skill and version, durations, usage
  and decision IDs. No content.

## 5. Gaps from the Phase 1 audit, and where they land

| Gap | Response | Phase |
|---|---|---|
| Fail-open or fail-closed undefined | Stated per component in the catalog above. | 2 |
| Runtime human approval | *Escalate* outcome plus the approval broker; timeouts deny. | 3 (protocol, plus an in-memory approver for the example) |
| Incident response | Kill switch: a bundle that revokes an agent or a tool, plus a gateway *disable*. Decision log export for forensics. | 3 (bundle revocation); runbook later |
| Identity and delegation | The principal carries agent identity; the user identity comes from upstream authentication. On-behalf-of scopes are recorded but **not issued** by stateway. | Interface in 3; token exchange later |
| Multi-tenancy | One deployment per tenant: its own bundle, catalog, logs, approvals and storage prefix. Requests cannot choose a tenant, and tokens can be bound to one with a claim. | Done after Phase 3 |
| Data residency | Log segments and bundles go to a configurable store location; content stays off by default. | Configuration in 3 |
| A2A | Out of scope. A call to another agent is a tool call and passes through the same PEP. | — |
| Model supply chain | The model ID is pinned in the agent record, recorded in every trace, and a change triggers re-eval. | 3 (record and trace fields) |
| Skill scripts are executable code | Scripts run only through tools, which pass through the gateway and PEP. Bundles are pinned by digest. Signing comes later. | 3 (digest); signing later |
