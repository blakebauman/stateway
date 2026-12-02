---
name: stateway-enforcement
description: Change the stateway enforcement path, the harness PolicyGuard, approvals and the approval queue, or on-behalf-of delegation.
---

# Enforcement and approvals

`Enforcer.enforce` in `packages/policy/src/stateway_policy/enforcement.py` is the only
enforcement path. The harness `PolicyGuard` (`packages/harness/src/stateway_harness/guard.py`)
and the service `call_tool` and `/v1/decisions` handlers
(`packages/service/src/stateway_service/app.py`) both call it. Put new enforcement behavior there,
never in one caller. The order is fixed: revocations, gateway visibility (`hidden`), decision,
shadow decision, approval on `escalate`, a second revocation check after the approval, then the
durable record. Only `allow`, or `escalate` with an approved outcome, becomes a final `allow`.
`enforcer.revocations` and `enforcer.pdp` are swapped at runtime by the service's `SIGHUP`
reload; `enforce` reads `self.pdp` once per call so one decision never mixes two bundles.

`recordable_request` runs first: it drops undeclared inputs (denying the call as
`invalid_policy_input`) and replaces identifiers that aren't identifier-like with a digest, so
no caller or model text reaches the log. Keep every recorded field going through it.

In central mode the harness's `CentralService` guard defers to the service, which decides and
records once; the service returns its decision in the MCP result's `_meta.stateway_decision`, and
`Agent` uses it through `ToolResult.verdict`. Never decide twice for one call.

Callers deny on any failure. `PolicyGuard.before_tool_call` turns `DecisionLogError` into
`audit_unavailable` and any other exception into `guard_error`; the service returns an error
result or `503 audit_unavailable`. Policy inputs reach the request only through the declared
spec: `_policy_inputs` in the harness `agent.py` and the matching loop in the service drop
values of the wrong type so the decision point denies them as invalid input.

Approvers implement the `Approver` protocol in `approvals.py`. `request_approval` turns a timeout
or an approver exception into a denial, and the default `DenyAllApprover` denies everything.
`ApprovalQueue` in `approval_queue.py` records each escalation as a pending SQLite row before
waiting. A timeout or cancellation expires the row so a late approval cannot apply, and rows left
pending by a stopped process expire at startup. Resolving a non-pending row raises
`ApprovalConflict`. `submit` checks the per-agent pending cap and inserts in one transaction.
A row's `arguments` are removed when it is resolved or expired, and `purge` deletes decided
rows and truncates the write-ahead log, so call content doesn't stay on disk.

`on_behalf_of` is the verified user an agent acts for. It comes from the embedding application
through `Session.on_behalf_of` or from an RFC 8693 `act` token in the service, never from the
model or a request body. It goes into the decision request, the Cedar context and the decision
record, but never into a trace event.

Run `uv run pytest packages/harness/tests/test_harness.py packages/policy/tests/test_approval_queue.py
packages/policy/tests/test_policy.py` and, for service callers,
`packages/service/tests/test_service.py`.
