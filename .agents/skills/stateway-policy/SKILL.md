---
name: stateway-policy
description: Change the stateway policy registry, Cedar compilation, the decision point, reason codes or session intent selection.
---

# Policy decisions

Start at the registry models in `packages/policy/src/stateway_policy/registry.py`. Names that
become Cedar identifiers match the `Name` pattern, so compiled text never escapes identifiers.
Runtime values such as prefixes and patterns go through `cedar_string` in `cedar.py`; pass
`pattern=True` only where `*` is meant as a wildcard. `load_skill` (`SKILL_TOOL`) is reserved
and compiled from each agent's `skills`.

`compile_bundle` in `cedar.py` turns a `RegistrySnapshot` into permit policies per intent action,
forbid policies for constraints, delegation, revoked agents and revoked tools, and a separate
approval policy set. Every policy carries an `@id` (`agent:<id>/intent:<name>/allow:<tool>`,
`org/constraint:<name>` and so on); decisions and replay cite these IDs, so keep them stable.
Cedar validation failure rejects the whole bundle. `bundle_digest` covers policies, approvals and
the registry, and `PolicyBundle` recomputes it on every construction or load, so a pinned digest
always describes the policies that run. Keep that validator; never trust a stored digest.

`CedarEngine` parses each policy text once (`_parsed`, an LRU cache of `cedarpy.PolicySet`)
and reuses it, because parsing dominates evaluation and grows with the bundle. A parsed set is
immutable, so this can't change a decision; keep evaluation on the text's exact content.

`PolicyDecisionPoint.decide` in `pdp.py` must stay deterministic and fail closed: any exception
becomes `pdp_error`. Checks run in order: registered agent, permitted intent, declared tool,
declared inputs (no extras, none missing, `string` or `long` only), Cedar, then approval policies.
Reason codes (`unregistered_agent`, `intent_not_permitted`, `unknown_tool`,
`invalid_policy_input`, `forbidden`, `skill_not_assigned`, `default_deny`, `out_of_intent`,
`approval_required`, `permitted`) are part of the decision record and traces. Add new ones rather
than renaming existing ones. Only declared policy inputs and the verified `on_behalf_of` user
enter the Cedar context.

Intent selection in `intents.py` follows ADR-0006. A `Decider` only chooses among an agent's
declared intents; it never decides policy. `select_intent` refuses below `refuse_below`, binds
at or above `bind_at`, and escalates otherwise, and a tie at the top always escalates.

A change to registry or bundle fields is a format change; follow
[stateway-formats](../stateway-formats/SKILL.md). Run
`uv run pytest packages/policy/tests/test_policy.py packages/policy/tests/test_intents.py` and
the example tests in `tests/test_example.py`, which replay a candidate bundle. See
[ADR-0001](../../../docs/architecture/adr/0001-policy-engine.md) and
[ADR-0006](../../../docs/architecture/adr/0006-typed-decisions.md).
