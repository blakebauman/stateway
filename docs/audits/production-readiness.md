# Production readiness audit

## 1. Verdict

**DON'T SHIP.** The committed tree (`335ac78`) passes every check, and the core controls hold
under test: deny by default, the decision is recorded before any tool runs, the hash chain and
its shipped copy verify, identity always comes from verification, and each deployment serves
one tenant. One blocker remains. The central service writes caller-supplied free text into the
audit log: undeclared `inputs` on `POST /v1/decisions`, and unbounded `stateway-intent`,
`stateway-run-id` and tool-name values on `/mcp` (SR-1). That breaks the invariant that
decision records hold only declared policy inputs. A compromised or careless agent can put
prompt or tool content into an append-only record that can't be redacted later. The fix is
small. Separately, the uncommitted service work in the working tree fails lint and three
service tests (SR-15). It must not be committed as it stands.

## 2. Top five risks

1. Caller-supplied free text and content reach the hash-chained decision log (SR-1).
2. No request-size or concurrency limits on the service, so one caller can exhaust memory or
   disk (SR-2).
3. Compaction holds the log lock while the event loop waits on it, which stalls every request
   (SR-3).
4. Nothing stops two processes appending to the same log, which would fork the hash chain
   (SR-4).
5. The uncommitted startup tool check hides every catalog tool in the service tests, and the
   change fails CI (SR-15).

## 3. Scope and verification

- **Date:** 2026-11-30. **Base commit:** `335ac786840bda9c2c2ee6e2ff324630d0b0c912`.
- **Working tree:** 12 changed paths. Five are developer-experience changes: a new `Makefile`,
  CI, `AGENTS.md`, `README.md` and two skills. Six are uncommitted harness and service changes
  from another session (`agent.py`, `guard.py`, `app.py`, `config.py` and their tests). Findings
  on HEAD cite HEAD line numbers. Working-tree findings (SR-15, SR-16) describe the snapshot
  taken when the audit started. That work was still changing during the audit (for example, the
  `assert` behind the lint failure was later removed), so re-check those two against the current tree.
- **Scope:** every package under `packages/`, `examples/`, `tools/`, root `tests/`, the
  `Dockerfile` and `.github/workflows/verify.yml`.

| Command | Working tree | Clean HEAD checkout |
|---|---|---|
| `make sync` | pass | pass |
| `make lint` | **fail**: S101 `assert` at `app.py:412` (working tree) | pass |
| `make format-check` | pass | pass |
| `make typecheck` | pass (66 files) | pass |
| `make test` | **fail**: 3 failed, 135 passed | pass: 137 passed |
| `make release` | pass: 7 wheels, isolated install, `pip check`, import smoke | not re-run (no packaging changes) |
| `make image-check` | pass: image builds, `User` is `stateway` | not re-run |

Not checked:

- **Dependency advisories:** no advisory scanner is in the toolchain, and none was run because
  it would send dependency data to an outside service. **Unverified.** Run `pip-audit` against
  `uv export --locked` in CI to close this.
- **Deployed behavior:** no deployment record was available, so every claim below is **Local**
  or **Unverified**.
- **`cedarpy` provenance:** see SR-9.

## 4. Feature inventory

| Feature | Status | Evidence | Remaining work |
|---|---|---|---|
| Registry, Cedar compilation, content-addressed bundles | Complete | `cedar.py:308`, digest check on load in `PolicyBundle`; `test_policy.py::test_bundle_digest_is_stable_and_content_addressed` | — |
| Deterministic, fail-closed decision point with reason codes | Complete | `pdp.py`; `test_policy.py::test_decisions`, `test_engine_failure_is_a_denial` | — |
| Hash-chained, fsynced decision log | Complete | `decision_log.py:196`; `test_policy.py::test_any_edit_breaks_the_chain`, `test_unwritable_log_raises` | SR-1, SR-3, SR-4 |
| Compaction with an anchor line | Complete | `decision_log.py:146`; `test_compaction.py::test_compaction_keeps_the_chain_verifiable_and_resumable` | SR-3 |
| Segment shipping, replica, storage-only and cross verification | Complete | `shipping.py`; `test_shipping.py`, `test_compaction.py::test_cross_verify_catches_forged_anchors_and_truncation` | SR-6, SR-7 |
| Shadow mode and replay | Complete | `enforcement.py:76`, `replay.py:42`; `test_policy.py::test_replay_reports_outcome_changes` | — |
| Escalation with a durable approval queue | Complete | `approval_queue.py`; `test_approval_queue.py`, `test_service.py::test_escalated_call_waits_for_a_human_approval` | SR-10 |
| Typed intent selection with confidence bands | Complete (in process) | `intents.py`; `test_intents.py` | SR-8 (central mode) |
| MCP gateway: disabled by default, description approval, allowlists | Complete | `catalog.py`, `gateway.py:113`; `test_gateway.py` | SR-15 (working tree) |
| Skill loading, promotion, pinned and signed bundles, key rotation | Complete | `bundle.py`, `signing.py`; `test_signing.py`, `test_skills.py` | SR-11 |
| Evals: golden cases, trajectory grading, ablation | Complete | `runner.py`, `trajectory.py`; `test_evals.py` | — |
| Content-free traces and OTel GenAI spans | Complete | `events.py`; `test_telemetry.py::test_events_have_no_place_for_content` | SR-12 |
| Central mode: `/mcp`, `/v1/decisions`, `/health`, `/ready` | Complete | `app.py`; `test_service.py::test_health_and_ready_are_public_and_everything_else_needs_identity` | SR-1, SR-2 |
| Verified identity: JWT, static hashes, RFC 8693 delegation | Complete | `identity.py`; `test_service.py::test_jwt_verifier_requires_signature_audience_issuer_and_expiry`, `test_delegated_tokens_carry_the_user_into_decisions_only` | SR-13 |
| Tenant isolation, one deployment per tenant | Complete | `app.py:103`, `config.py`; `test_service.py::test_each_deployment_serves_exactly_one_tenant` | — |
| Kill switch: revoke an agent or tool | Partial | `cedar.py` revocation forbids; gateway `disable` | Takes effect only after a rebuild and restart (SR-5) |
| Operator verification of the log | Partial | library functions only (`verify_segments`, `cross_verify`) | No CLI or endpoint (SR-6) |
| Container image | Complete | `Dockerfile`; CI `container` job, `make image-check` | — |

Test doubles (`StaticApprover`, `RecordedProvider`, `MemoryTraceSink`) can't be selected from
service configuration. `StaticTokenVerifier` can be selected, through `auth.mode = "static"`
(SR-13).

## 5. Findings

| ID | Area | Severity | Location | Issue | Recommended fix | Evidence | Status | Blocker |
|---|---|---|---|---|---|---|---|---|
| SR-1 | Data handling | High | `packages/service/src/stateway_service/app.py:68`, `:319`, `:220-221`, `:225`; `packages/policy/src/stateway_policy/pdp.py:24-32` | `POST /v1/decisions` records `inputs` exactly as sent, including undeclared keys. Each value can be up to 4 KiB and the number of keys is unbounded. On `/mcp`, the `stateway-intent` and `stateway-run-id` headers and the tool name go into the record unbounded. A probe recorded a 3.8 KB undeclared input in the log, with outcome `invalid_policy_input`. | Before the record is written, drop undeclared inputs and record only their names in the reasons. Bound `DecisionRequest` identifiers (`max_length=128`, as the harness's `ToolCall` already does) and cap the number of inputs. Add a regression test that undeclared values never reach the log. | Local (probe script plus code reading) | New | **Y** |
| SR-2 | Hardening | Medium | `packages/service/src/stateway_service/cli.py:29`; `app.py:429` | No limit on request body size or concurrency. Uvicorn runs with defaults, and Starlette reads whole bodies. | Add ASGI middleware that rejects bodies over a configured size (for example 64 KiB), and set `limit_concurrency` in `uvicorn.run`. | Local (code) | New | N |
| SR-3 | Hardening | Medium | `packages/policy/src/stateway_policy/decision_log.py:153`, `:204`; `enforcement.py:95`; `app.py:389` | `compact` runs in a thread while holding the same `threading.Lock` that `append` takes on the event loop thread. A large compaction freezes every request. Each `append` also fsyncs on the event loop. | Hold the lock only for the final swap. Copy the kept tail first, then append any records written meanwhile under the lock. Move `append` to a single writer thread. | Local (code) | New | N |
| SR-4 | Audit integrity | Medium | `decision_log.py:86` | No lock between processes. Two processes on one log file (a restart overlap, two containers sharing a volume) would each continue the chain from their own tail, forking it. | Take an exclusive `fcntl.flock` on a sidecar lock file in `DecisionLog.__init__`, and fail startup if it's already held. | Local (code) | New | N |
| SR-5 | Operations | Medium | `packages/service/src/stateway_service/config.py:152` (`dependencies`) | Revoking an agent or tool needs a registry edit, a bundle rebuild, a new pinned digest and a restart. There is no faster kill switch. | Document the procedure now. Later, add a signed revocation list or a bundle reload on `SIGHUP` that re-checks the pinned digest. | Local (code) | New | N |
| SR-6 | Operations | Medium | `packages/service/src/stateway_service/cli.py` (only `serve`) | Operators can verify the log only by writing Python against `verify_segments` and `cross_verify`. | Add `stateway verify-log` and `stateway verify-segments` commands. | Local (code) | New | N |
| SR-7 | Audit integrity | Medium | `packages/service/src/stateway_service/storage.py:37`; `packages/service/README.md` (Shipping section) | Segments can be overwritten by anyone with write access to the bucket. `cross_verify` catches a local mismatch, but storage alone can't prove a segment wasn't replaced together with its successors. | Document write-once storage (S3 Object Lock in compliance mode, or an equivalent retention lock) as required for production. Consider conditional puts (`If-None-Match: *`). | Unverified | New | N |
| SR-8 | Policy | Medium | `app.py:12-13`, `:221` | In central mode the caller picks the intent on every call through `stateway-intent`. A compromised agent can pick its most permissive declared intent each time, so intent binding and the confidence bands are enforced only on the client. | Bind the intent per run on the server, for example from a token claim or a session opened through the service, or document this as a trust assumption in the service README. | Local (code) | New | N |
| SR-9 | Supply chain | Medium | `packages/policy/pyproject.toml:11`; `ROADMAP.md:29` | The maintainer and source of `cedarpy` are still unconfirmed (ADR-0001). | Confirm provenance, or vendor-build from the upstream Cedar Rust crate under a stateway-owned binding. | Unverified | New | N |
| SR-10 | Approvals | Low | `packages/policy/src/stateway_policy/approval_queue.py:166-174` | If an approval lands just as the wait is cancelled, the queue row says `approved` but the call is denied as timed out. This fails closed, but the two records disagree. | When `expire` raises `ApprovalConflict`, read the outcome and record it in the denial reason. | Local (code) | New | N |
| SR-11 | Supply chain | Low | `packages/skills/src/stateway_skills/bundle.py:139`, `:29-38` | Manifest skill names and file paths aren't validated, so paths such as `../x` are joined under the bundle root. The manifest is pinned or signed, which limits the impact. | Validate `name` with the skill name pattern, and reject absolute paths or `..` segments in `files`. | Local (code) | New | N |
| SR-12 | Data handling | Low | `packages/telemetry/src/stateway_telemetry/recorder.py:51`; `packages/harness/src/stateway_harness/tools.py:102` | The trace JSONL is created with the default umask, while the decision log uses 0600. `load_skill` errors return the filesystem path to the model. | Create trace files with mode 0600, and return a generic "skill unavailable" message. | Local (code) | New | N |
| SR-13 | Identity | Low | `packages/service/src/stateway_service/config.py:137` | `auth.mode = "static"` is documented for local use but accepted in any deployment without a warning. | Log a startup warning for static mode, or require an explicit `allow_static_tokens = true`. | Local (code) | New | N |
| SR-14 | Developer workflow | Low | `.github/` | No automated dependency updates or advisory scanning, and no `CONTRIBUTING` guide. | Add Dependabot or Renovate for `uv.lock`, the Actions SHAs and the Docker digests, and add a `pip-audit` CI step. | Local | New | N |
| SR-15 | Gateway (working tree) | High | `app.py` lifespan `_discover` call and `_discovery_loop` (working-tree snapshot) | The uncommitted startup `_discover` marks every catalog tool as changed in the service fixtures, so none are visible. Three tests fail. `make lint` also fails on the `assert` at `:412`. | Find why live descriptors digest differently from the approved catalog (for example a missing `outputSchema` or annotations in `ToolDescriptor`), fix the tests, and replace the `assert` with an explicit check. Don't commit until `make check` passes. | Local | New | N (blocks committing that change) |
| SR-16 | Code quality (working tree) | Low | `app.py` `ServiceDependencies` (working-tree snapshot) | The new `discovery_interval_seconds` field was inserted between `retain_local_records` and its docstring, so the docstrings now describe the wrong fields. | Move the field below the `retain_local_records` docstring. | Local | New | N |

## 6. Production gap list

1. **SR-1: keep free text out of decision records.** Strip undeclared inputs before recording,
   bound every identifier in `DecisionRequest`, and cap the number of inputs. Done when a
   regression test shows that an undeclared input value and an oversized intent header never
   appear in `decisions.jsonl`, and `make check` passes.
