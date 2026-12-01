# ADR-0005: Which steps are code and which stay with the LLM

**Status:** proposed, 2026-11-30

## Context

Uber's biggest cost and quality gains came from moving deterministic work into code. Examples
are Code Mode, scripts that run when a skill loads, and moving polling out of the main
session [U-SK][U-GW][CF][A-CE]. Its most effective security control was narrowing what an
agent may do [U-SEC]. The summary article draws the general lesson: the gains came "from
narrowing what the LLM decides on its own" [W].

## Decision

| Code (deterministic, tested) | LLM |
|---|---|
| Tool argument validation and coercion | Planning and decomposing the user's task |
| Tool visibility (gateway allowlist), the policy decision, approval routing | Choosing among the tools that are *already allowed* |
| Constraint checks on declared inputs: paths, amounts, data classes | Drafting text and summaries |
| Redaction and output-size limits | Interpreting tool results |
| Retries, timeouts, budgets, turn limits | Deciding when a task is done, within the turn limits |
| Skill loading and bundle verification | |
| **Intents are declared by people.** A suggestion tool may propose intents from code and prompts at provisioning time, and a person approves them. | **Never:** deriving intents or policy at runtime |

## Options rejected

- **Uber-style LLM intent derivation (Argus) as the authority:** probabilistic, and it widens
  the policy it administers. Human review is the load-bearing step, so stateway keeps only the
  review [U-SEC].
- **Code Mode in Phase 3:** it needs a hardened sandbox [A-CE][CF]. stateway keeps tool calls
  as discrete, governed calls. Code Mode stays a later option, behind the same gateway and
  policy point.

## Consequences

The example agent's skills put their deterministic steps in tools, not in prompt prose.
