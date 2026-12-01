# Phase 1 audit: Uber's AI agent governance, as summarized by Kai Waehner

All 11 sources were reachable on 2026-11-30. The audit relies only on what they say.
Source keys:
**[W]** primary article (Waehner, 2026-11-30) ·
**[U-SK]** Uber, *How Uber Evals 1 Million Agent Skill Invocations a Month* (2026-11-23) ·
**[U-SEC]** Uber, *Securing AI Agents* (2026-11-06) ·
**[U-GW]** Uber, *Designing MCP Gateway* (2026-10-01) ·
**[A-SK]** Anthropic, skills donation to AAIF (2026-10-22) ·
**[A-CE]** Anthropic, *Code execution with MCP* (2025-11-04) ·
**[CF]** Cloudflare, *Code Mode* (2025-09-26, modified 2026-11-09) ·
**[W-TD]** agentic technical debt · **[W-JEV]** System One models ·
**[W-MCP]** MCP vs REST vs Kafka · **[W-RAG]** decision models in RAG ·
**[W-S1]** *What Anthropic's S-1 Says About AI Agent Orchestration* (the brief called this
post "#1"; its title says S-1).

## 1. Core model

**Capability governance: what an agent can do.**
- **Skills.** A skill is a folder with a `SKILL.md` (name, description, body) plus optional
  scripts and references [U-SK][A-SK]. Skills load in three stages: name and description
  always (about 100 tokens), the body on invocation (under 500 lines), and scripts and
  references on demand [U-SK].
- **Tiers.** Domain skills publish after one peer approval and CI. Core skills are
  team-maintained, and the platform team reviews every change. Always-on skills (about 100)
  are enabled for everyone. Promotion requires passing evals and quality checks [U-SK].
- **Evals.** Each suite is about 5% golden cases, 80% real prompts graded on trajectory, and
  15% judged by the author. Ablation replays real prompts with and without a skill, and a
  blind judge picks the better answer [U-SK].
- **Telemetry.** OpenTelemetry in agent hooks records 12 measures per skill. Events carry
  the skill and its version, never prompt text or file contents [U-SK].
- **Cost levers.** Code instead of LLM calls, a cheaper sub-model, scripts that run at load
  time, and polling moved out of the main session [U-SK]. Code Mode is Cloudflare's idea
  [CF], which Uber adopted [U-SK][U-GW].
- **MCP gateway.** Uber's gateway hosts over 800 servers and over 5,000 tools [U-GW]:
  - tools are crawled from the service definitions in Uber's internal IDL registry;
  - every tool starts disabled until its owning team enables it;
  - owners approve every change to a tool description;
  - access policies are set per server, with per-tool overrides, for humans, services and
    agents;
  - the gateway enforces authorization, rate limits and PII redaction [U-GW].

**Behavioral governance: what an agent actually does.**
- **Who plays which role.** All three mappings are Uber's own words [U-SEC]:
  - The **AI Registry is the policy administration point (PAP).** It holds identity, owner,
    persona, permitted intents, constraints, dependencies and risk tier.
  - **AI Guard is the policy decision point (PDP).** It is a shared service whose inputs are
    persona, intents, constraints, user context and multi-turn history. It runs on **small,
    locally hosted, partly fine-tuned models running in parallel**, with optional vector
    search. No rules engine is described.
  - **Agent Guard hooks are the policy enforcement points (PEPs)** at agent and tool
    boundaries. They are deliberately *not* a standalone gateway.
- **Argus** analyzes code, prompts, configuration and tool paths. It derives intents and
  pre-generates personas and intents for teams to review [U-SEC].
- **Shadow mode, replay and calibration.** New guardrails run in shadow first. Recorded
  traffic is replayed against candidate policies, and thresholds are calibrated per agent
  [U-SEC].
- **Provenance and evidence chaining** link each privileged action back to the user's
  request [U-SEC].
- **One execution trace** connects agent actions, tool calls and guardrail decisions. It
  stores content only when needed [U-SEC].

## 2. Claim check

| Group | Claims |
|---|---|
| **Supported by Uber or vendor primary sources** | 1 → 5,000+ skills and 1M+ invocations a month; the three tiers and promotion rule; three-stage loading; the 5/80/15 eval mix; ablation (+13% tool calls, 6× tool errors, +31% time, 87% win rate); cost levers (−46%, 4→3 turns, −32%, about a third of spend on notifications); telemetry without content; 800+ servers and 5,000+ tools, disabled by default, `.mcp.json` blocked in skills; the PAP/PDP/PEP mapping; Argus; shadow mode and replay; "explicit intents and constraints" as the most effective mitigation; core guardrails also cover third-party agents [U-SK][U-SEC][U-GW]. Skills standard history and 70+ adopting platforms [A-SK]. Code Mode [CF]. |
| **The author's interpretation** | "Capabilities vs. behavior" as the two halves of governance; workflow orchestration (Kestra and similar) belonging above vendor agents [W][W-TD]; decision models as a governance layer [W][W-JEV][W-RAG]; the eight-item checklist; "SaaS agents can't host hooks" [W]. The phrasing "Uniform thresholds failed at Uber" [W]: Uber says it calibrates per agent but does not use those words. The article's per-*agent* tool view: Uber describes owner enablement plus per-caller access policies [U-GW]. |
| **Unverified or weak** | **Token figures are illustrative.** 150k → 2k tokens comes from one worked example without model, sample or method [A-CE]. 50–70k tokens of tool definitions, and 1.4M vs 900 tokens for one query, are Uber's own estimates [U-SK]. **Jev figures are vendor- or customer-reported:** 18× faster at Vercel, 194× faster, 445× cheaper [W][W-JEV]. In the one independent test cited, Jev scored *below* two LLMs (79.0% vs 83.9% and 86.2%) [W-JEV]. **The adopter list differs:** the article says AWS, Microsoft and Snowflake followed [W], while [W-JEV] names Vercel, Cloudflare, OpenRouter and Databricks. **Behavioral security has no numbers at all:** no false-block, false-allow, latency or prevented-attack figures; Uber says the controls "reduced risk … but did not eliminate it" [U-SEC]. **Skills impact** has no pre-skills baseline, and the ablation evidence is one skill judged by an LLM [U-SK]. **No affiliation disclosure** appears in any of the six Waehner posts, which repeatedly promote Kestra and Kafka [W-TD][W-MCP]. |

**Points I'd push back on in a design review:**
1. **The PDP isn't deterministic.** Uber's decision point is a set of ML models, so the same
   request can get different decisions. That weakens auditability and makes replay only as
   good as model-version pinning, which none of the sources discusses.
2. **Argus-derived intents are probabilistic.** If they're wrong, they widen the policy
   being administered. Uber keeps a human review step [U-SEC]; that step is load-bearing,
   not optional.
3. **No source states fail-open or fail-closed behavior** [U-SK][U-SEC][U-GW].

## 3. Gaps an enterprise needs filled

| Area | What the sources say | What is missing |
|---|---|---|
| Agent identity and delegation | The registry holds identity and owner. The gateway relays the user's token, and third-party services exchange it [U-GW][U-SEC]. | Workload identity for agents; on-behalf-of scopes; time-limited delegation; agent-to-agent chains of authority. |
| Multi-tenancy | Not mentioned in any source. | Tenant-scoped registry, policies, traces and budgets. |
| Data residency | Not mentioned. Trace access is restricted by data sensitivity [U-SEC]. | Region pinning for traces, the PDP and model calls. |
| A2A | Not mentioned beyond "content from other agents" [U-SEC]. [W-MCP] names A2A only to separate it from MCP. | Policy and provenance across agent-to-agent hops. |
| Human-in-the-loop | Human review happens only at authoring time: peer approval, core-skill review, diff approval [U-SK][U-GW]. | **Runtime escalation**, i.e. pausing a run for approval. [W-TD] and [W-S1] place approvals in the orchestration layer. |
| Incident response | Not covered. Closest: papercut reports and replay [U-SK][U-SEC]. | Kill switch, credential revocation, quarantining an agent or tool, and trace export for forensics. |
| Model supply chain | "LLMs undergo security evaluation before deployment" [U-SEC]. Per-model skill compiling is future work [U-SK]. | Model and version pinning, provenance, and re-evaluation when a model changes, including the guardrail models themselves. |
| Failure modes and service levels | None stated. | A fail-open or fail-closed rule for every component, and a latency budget for the PDP. |
| Skill supply chain | Peer review, linting, `.mcp.json` blocked [U-SK]; scanning of third-party tools [U-SEC]. | Skill scripts are executable code: they need signing, scanning and sandboxing. Security guidance is only *proposed* for the standard [A-SK]. |

## 4. Generalizability

- **Specific to Uber's scale:**
  - a 5,000-skill marketplace with discovery ranking and quality scores;
  - crawling tools from internal service definitions (IDL) through a workflow engine
    (Cadence);
  - fine-tuned, locally hosted guardrail models;
  - LLM-based intent derivation (Argus);
  - ablation at production traffic volumes;
  - the automated software-maintenance factory (Fawkes) feeding evals.
- **Applies to a typical enterprise:**
  - skills in Git with owners, tiers and promotion gates;
  - progressive loading;
  - tools disabled by default, with owner-approved description changes;
  - telemetry with no content by default;
  - a registry of agents with explicit intents and constraints. Uber found these the
    single most effective control, and they're cheap.
  - shadow mode and replay before enforcing;
  - deterministic steps in code.
- **Smaller-scale substitutes:**
  - Declare intents by hand (or generate them and have a person review), instead of deriving
    them with ML.
  - Use a deterministic policy engine as the primary decision point. A classifier can be an
    optional, version-pinned input to it.
  - Golden cases and trajectory checks are enough until traffic supports ablation.

## 5. Fit with the earlier doris code

This repository starts empty, so this section compares the earlier repo's design ideas, not code to reuse.

| Governance component | Earlier doris idea | How well it fits |
|---|---|---|
| Enforcement points (Agent Guard) | `before_tool_call` / `after_tool_call` hooks that cannot bypass validation | **Good.** The same shape as [U-SEC]'s hooks. Rebuild it and add decision records. |
| Execution trace | Versioned JSONL journal with golden fixtures | **Forced.** It stores full message and tool content, which conflicts with "no content by default" [U-SK][U-SEC]. Branching, forking and bookmarks don't apply. Keep the format discipline, not the format. |
| Config layering (`aifx`) | Defaults → TOML → env → CLI, where later layers override | **Partial.** Uber's six layers are *additive*: later layers add and never remove [U-SK]. Policy layering should be the same, so a user layer can't remove a company constraint. |
| Constraints | Workspace path confinement and protected names | **Good.** It's a deterministic constraint enforced outside the model. |
| Gateway allowlist | Built-in tool allow/deny selection | **Weak.** It was static per run. [U-GW] needs a disabled-by-default state, owner enablement and description diffs. |
| Registry, PDP, evals, skills, telemetry | — | **Absent.** Build new. |
