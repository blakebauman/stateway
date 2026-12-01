---
name: stateway-readiness-audit
description: Run or re-run the stateway production readiness audit during a feature freeze and write docs/audits/production-readiness.md. Use when asked for a launch readiness, ship/don't-ship or freeze audit.
---

# stateway production readiness audit

## Freeze

New feature work is frozen. The only work allowed during the freeze is closing a launch gap. A gap
qualifies only if shipping without it would cause at least one of these:

- **Enforcement failure:** a tool call can run without an allow decision, without a durable
  decision record, or after an approval timed out, expired or was denied.
- **Audit integrity loss:** decision records can be lost, edited, reordered or left unverifiable,
  locally, after compaction or in shipped segments.
- **Security or isolation exposure:** a caller can choose its agent identity, user or tenant; an
  agent can reach approver routes; an unapproved or unallowlisted tool becomes visible; an
  unsigned or tampered skill bundle loads; or prompts, tool content or user identity reach a
  trace.
- **Operational blind spot:** a deployment has no readiness signal, no shipping status, no way to
  revoke an agent or tool, or no way to verify the log from storage.

Polish, "nice to have" items and new scope don't qualify, including open items in `ROADMAP.md`.
If you aren't sure whether something qualifies, flag it rather than build it.

## Baseline and method

- **What counts as a planned feature:** `README.md`, `ROADMAP.md`,
  `docs/architecture/02-reference-architecture.md`, the ADRs in `docs/architecture/adr/`, each
  package `README.md` and `docs/formats.md`. Before auditing an area, read the matching skill in
  `.agents/skills/`.
- **Starting point:** `docs/audits/production-readiness.md` if it exists. Re-verify every
  existing finding against the current working tree and record it as Open, Fixed (with the test
  that proves it) or Regressed. Keep existing finding IDs and number new findings after the
  highest existing ID. If the file doesn't exist, create it with the structure below.
- **Scope:** every package under `packages/`, `examples/`, `tools/`, root `tests/`, the
  `Dockerfile` and CI.
- **What to audit:** the working tree including uncommitted changes (`git status`, `git diff`).
  Record the base commit.
- **Checks to run, recording each result:** `uv sync --locked`, `uv run ruff check`,
  `uv run ruff format --check`, `uv run mypy`, `uv run pytest`,
  `uv run python tools/verify_release.py`, and `docker build --tag stateway-service:ci .` when
  Docker is available.
- **Evidence levels:** label every claim **Local** (proven by a test or command in this checkout),
  **Deployed** (proven by a record from a running deployment) or **Unverified**. A local test
  never proves deployed behavior.

## Audit areas

**Feature completeness.** List every documented feature and operation as Complete, Partial,
Stubbed or Missing, citing implementation and covering test, and state what remains. Test doubles
such as `StaticApprover`, `RecordedProvider` and `StaticTokenVerifier` are not stubs; flag any
that a production configuration could select by accident.

**Implementation quality.** TODOs, placeholder logic, hardcoded values in production paths, dead
code, swallowed exceptions that turn a failure into an allow, unawaited coroutines, and missing
tests on enforcement order, log durability, compaction, shipping recovery and approval expiry.

**Hardening.** Fail-closed behavior of the decision point, guard, log and approvals; fail-open
behavior of shipping and telemetry; timeouts on approvals, upstream MCP calls and JWKS fetches;
input bounds on policy inputs, identifiers and tool output; crash safety of log appends,
compaction and checkpoints; readiness reporting; and bundle and catalog pinning on startup.

**Security.**

- **Identity:** JWT signature, issuer, audience, expiry and tenant claim; static token hashing;
  `act` delegation and nested-chain refusal; agent and approver separation.
- **Tenant isolation:** the fixed tenant on every request, record and storage prefix.
- **Capability plane:** disabled-by-default tools, description approval, allowlists, revocation.
- **Supply chain:** skill bundle digests and signatures, symlink refusal, pinned base images,
  locked and hashed dependencies, `cedarpy` provenance (ADR-0001).
- **Data handling:** only declared policy inputs in records; no content or user identity in
  traces; file permissions on logs and keys; DNS-rebinding protection on `/mcp`.

## Output

Write `docs/audits/production-readiness.md`, keeping its structure if it exists:

1. **Verdict:** SHIP or DON'T SHIP with a one-paragraph reason.
2. **Top five risks**, each linked to finding IDs.
3. **Scope and verification:** date, base commit, each command and result, and what couldn't be
   checked and why.
4. **Feature inventory:** Feature | Status | Evidence (file:line, test) | Remaining work.
5. **Findings:** ID | Area | Severity (Critical/High/Medium/Low) | Location (file:line) | Issue |
   Recommended fix | Evidence (Local/Deployed/Unverified) | Status vs. prior audit | Blocker (Y/N).
6. **Production gap list:** only blockers that qualify under the freeze, in priority order, each
   with its fix and closing evidence. This list is the only work allowed during the freeze.

## Rules

- Cite a file and line for every finding. No generic advice.
- Don't change code, configuration or deployments. Run only the read-only and local commands
  above. The only file you write is the report.
- Don't read real decision logs, tokens or signing keys, and don't send repository contents to
  outside services.
- Mark anything you couldn't verify as **Unverified** and name the evidence that would settle it.
- Write for operators: what is wrong, where, and how to close it.
