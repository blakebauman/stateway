# Production readiness audit

## 1. Verdict

**SHIP once `fix/audit-remediation` merges; DON'T SHIP central mode with shipping from `c85ad78`.**
The 2026-12-01 re-audit found SR-17: with the default `retain_local_records`, decision-log
shipping stopped for good after the first compaction while `/ready` reported it healthy. That
is an audit-integrity loss and a blocker; the branch fixes it with regression tests. The other
new findings are hardening and performance. Five remain open (SR-27, SR-30, SR-31, SR-34 and
SR-35), as does approver scoping under SR-19. None qualifies under the freeze; SR-30 and SR-35
wait on a product decision.

## 2. Remaining risks

1. **SR-35:** behind Google Cloud IAP, the reference deployment, the intent can't be bound to
   the token, so a compromised agent can name its most permissive intent per call.
2. **SR-19 (rest):** any approver can decide any agent's escalation; self-approval is refused.
3. **SR-30:** the delegated user is recorded raw in write-once segments, which conflicts with
   erasure requests.
4. **SR-27:** one fsync per decision under one lock caps throughput per process.
5. **SR-31:** upstream results are read whole before the 64 KiB cap, and no redaction is
   configured.

Earlier, configuration-dependent fixes still apply:

- Binding the intent to the session (SR-8) needs `[auth] intent_claim`, which needs JWT auth.
  Without it, the caller still names the intent on each request, as `SECURITY.md` describes.

- Shipped segments are write-once from the service's side (SR-7), but anyone else with write
  access to the bucket can still replace them. `SECURITY.md` and the service README require a
  write-once retention lock on production buckets.

The policy engine depends on a community binding with one main maintainer (SR-9). Its
provenance is now verified in CI, and ADR-0001 lists when to revisit it and the fallbacks.

## 3. Scope and verification

- **First audit:** 2026-11-30 at `335ac78`. **Re-audit:** 2026-11-30 at `a33a161`.
  **Latest re-audit:** 2026-12-01 at `c85ad78` (`main`, clean), with fixes on branch
  `fix/audit-remediation`. SR-17 and SR-18 were reproduced with scripts against `c85ad78`:
  shipping stalled at record 11999 of 12050 with `last_error` empty, and a decision took 87 ms
  with 100 registered agents (2.6 ms after the fix).
- **Commits since the first audit:** `9ed7e43` (invalid calls recorded, hidden-tool schemas
  hidden, upstream tools re-discovered), `8576e17` (approvals, traces and endpoints hardened,
  `SECURITY.md`), `e72e5cf` (SR-1, PR #2), `0bff72b` (SR-3 and SR-4, PR #3), `cc3439a`
  (SR-2 and SR-16, PR #4).
- **Scope:** every package under `packages/`, `examples/`, `tools/`, root `tests/`, the
  `Dockerfile` and `.github/workflows/verify.yml`.

| Command | `335ac78` (first audit) | `e72e5cf` | `a33a161` (latest) |
|---|---|---|---|
| `make lint` | pass | pass | pass |
| `make format-check` | pass | pass | pass |
| `make typecheck` | pass | pass | pass |
| `make test` | pass: 137 passed | pass: 147 passed | pass: 152 passed |
| `make test` on `c85ad78` / `fix/audit-remediation` | | | pass: 179 / 200 passed |
| `make release` | pass | pass | pass: 7 wheels, isolated install, `pip check`, import smoke |
| `make image-check` | pass | pass | pass: image builds, `User` is `stateway` |

Not checked:

- **Dependency advisories:** not checked in the first audit. Since SR-14, `make audit` checks
  every locked dependency with `pip-audit`; it reported no known vulnerabilities on
  2026-11-30, and CI runs it on every change and weekly.
- **Deployed behavior:** no deployment record was available, so every claim below is **Local**
  or **Unverified**.
- **`cedarpy` provenance:** verified since SR-9; see ADR-0001.

## 4. Feature inventory

| Feature | Status | Evidence | Remaining work |
|---|---|---|---|
| Registry, Cedar compilation, content-addressed bundles | Complete | `cedar.py:308`, digest check on load in `PolicyBundle`; `test_policy.py::test_bundle_digest_is_stable_and_content_addressed` | — |
| Deterministic, fail-closed decision point with reason codes | Complete | `pdp.py`; `test_policy.py::test_decisions`, `test_engine_failure_is_a_denial` | — |
| Recordable requests: declared inputs only, safe identifiers | Complete | `enforcement.py` `recordable_request`; `test_policy.py::test_records_hold_only_declared_inputs_and_identifiers`, `test_service.py::test_caller_text_never_reaches_the_decision_log` | — |
| Hash-chained, fsynced decision log | Complete | `decision_log.py:196`; `test_policy.py::test_any_edit_breaks_the_chain`, `test_unwritable_log_raises`, `test_compaction.py::test_one_writer_per_log_across_processes` | — |
| Compaction with an anchor line | Complete | `decision_log.py:146`; `test_compaction.py::test_compaction_keeps_the_chain_verifiable_and_resumable`, `test_appends_proceed_and_survive_while_compaction_copies` | — |
| Segment shipping, replica, storage-only and cross verification | Complete | `shipping.py`; `test_shipping.py`, `test_compaction.py::test_cross_verify_catches_forged_anchors_and_truncation` | SR-6, SR-7 |
| Shadow mode and replay | Complete | `enforcement.py`, `replay.py:42`; `test_policy.py::test_replay_reports_outcome_changes` | — |
| Escalation with a durable approval queue | Complete | `approval_queue.py`; `test_approval_queue.py`, `test_service.py::test_escalated_call_waits_for_a_human_approval` | — |
| Typed intent selection with confidence bands | Complete (in process) | `intents.py`; `test_intents.py` | In central mode, binding needs `intent_claim` (SR-8) |
| MCP gateway: disabled by default, description approval, allowlists, re-discovery | Complete | `catalog.py`, `gateway.py:113`, `app.py` `_discover`; `test_gateway.py`, `test_service.py::test_hidden_tools_leak_no_schema_and_invalid_calls_are_recorded` | — |
| Skill loading, promotion, pinned and signed bundles, key rotation | Complete | `bundle.py`, `signing.py`; `test_signing.py`, `test_skills.py` | — |
| Evals: golden cases, trajectory grading, ablation | Complete | `runner.py`, `trajectory.py`; `test_evals.py` | — |
| Content-free traces and OTel GenAI spans | Complete | `events.py` `safe_identifier`; `test_telemetry.py::test_events_have_no_place_for_content` | — |
| Central mode: `/mcp`, `/v1/decisions`, `/health`, `/ready` | Complete | `app.py`; `test_service.py::test_health_and_ready_are_public_and_everything_else_needs_identity`, `test_every_route_limits_body_size` | — |
| Verified identity: JWT, static hashes, RFC 8693 delegation | Complete | `identity.py`; `test_service.py::test_jwt_verifier_requires_signature_audience_issuer_and_expiry`, `test_delegated_tokens_carry_the_user_into_decisions_only` | — |
| Tenant isolation, one deployment per tenant | Complete | `app.py` `_Identity`, `config.py`; `test_service.py::test_each_deployment_serves_exactly_one_tenant` | — |
| Kill switch: revoke an agent or tool | Complete | `enforcement.py` `Revocations`; service `[revoked]` reloaded on `SIGHUP` with the bundle and catalog; `test_policy.py::test_revocations_deny_first_and_after_an_approval_wait`, `test_service.py::test_sighup_applies_revocations_without_a_restart` | — |
| Operator verification of the log | Complete | `stateway verify-log`, `stateway verify-segments` (`cli.py`); `test_service.py::test_operators_verify_the_log_from_the_command_line` | — |
| Container image | Complete | `Dockerfile`; CI `container` job, `make image-check` | — |

Test doubles (`StaticApprover`, `RecordedProvider`, `MemoryTraceSink`) can't be selected from
service configuration. `StaticTokenVerifier` can be selected, through `auth.mode = "static"`,
and the service logs a warning when it is (SR-13).

## 5. Findings

| ID | Area | Severity | Location (`e72e5cf`) | Issue | Recommended fix | Evidence | Status vs. prior audit | Blocker |
|---|---|---|---|---|---|---|---|---|
| SR-1 | Data handling | High | `packages/policy/src/stateway_policy/enforcement.py` (`recordable_request`) | Caller-controlled text (undeclared inputs, oversized intent, run ID and tool name) reached the decision log. | Done: the enforcer keeps only declared inputs, denies a call that supplied others as `invalid_policy_input`, and replaces identifiers that aren't identifier-like with a `sha256:` digest. | Local: `test_policy.py::test_records_hold_only_declared_inputs_and_identifiers`, `test_service.py::test_caller_text_never_reaches_the_decision_log` | **Fixed** in `e72e5cf` | N |
| SR-2 | Hardening | Medium | `packages/service/src/stateway_service/app.py` (`_BodyLimit`); `cli.py` | Only `/v1/decisions` and the approval routes limited body size; `/mcp` accepted any body, and uvicorn ran with no concurrency limit. | Done: `_BodyLimit` caps every request body, `/mcp` included, at `max_request_bytes` (64 KiB by default) and answers `413`, for declared and streamed bodies alike. `stateway serve` passes `max_concurrent_requests` (100 by default) to uvicorn as `limit_concurrency`. | Local: `test_service.py::test_every_route_limits_body_size`, `test_concurrency_and_body_limits_are_configured` | **Fixed** in `cc3439a` | N |
| SR-3 | Hardening | Medium | `packages/policy/src/stateway_policy/decision_log.py` (`compact`); `enforcement.py` | `compact` held the append lock for the whole rewrite, freezing every request, and each `append` fsynced on the event loop. | Done: compaction holds the lock only to snapshot the file size and, at the end, to copy records appended meanwhile and swap the file. `Enforcer` runs `append` through `asyncio.to_thread`. | Local: `test_compaction.py::test_appends_proceed_and_survive_while_compaction_copies`, `test_policy.py::test_enforcer_appends_off_the_event_loop` | **Fixed** in `0bff72b` | N |
| SR-4 | Audit integrity | Medium | `packages/policy/src/stateway_policy/decision_log.py` (`_claim`); `packages/service/src/stateway_service/config.py` (`dependencies`) | Two writers on one log file would each continue the chain from their own tail, forking it. | Done: `DecisionLog` takes an exclusive `flock` on `<log>.lock` and holds it until `close()`; a second writer in any process gets `DecisionLogError`. The service opens the log only after every configuration check, so a failed start never holds the lock. | Local: `test_compaction.py::test_one_writer_per_log_across_processes` (checks a separate process) | **Fixed** in `0bff72b` | N |
| SR-5 | Operations | Medium | `packages/policy/src/stateway_policy/enforcement.py` (`Revocations`); `packages/service/src/stateway_service/config.py` (`_reloader`), `app.py` (`_reload`) | Revoking an agent or tool needed a registry edit, a bundle rebuild, a new pinned digest and a restart. | Done: `[revoked]` agents and tools are denied before policy and again after an approval wait. `SIGHUP` re-reads the config and swaps in the revocations, the digest-checked bundle and the catalog together; a failed reload changes nothing, and `/ready` reports `policy_reload`. | Local: `test_policy.py::test_revocations_deny_first_and_after_an_approval_wait`, `test_service.py::test_sighup_applies_revocations_without_a_restart` | **Fixed** | N |
| SR-6 | Operations | Medium | `packages/service/src/stateway_service/cli.py` (`verify-log`, `verify-segments`) | Operators could verify the log only by writing Python against `verify_segments` and `cross_verify`. | Done: `stateway verify-log --config` checks the local chain and cross-checks it against every shipped copy; `stateway verify-segments` checks a shipped copy from storage alone. Both print JSON, exit 0, 1 or 2, take no lock, and ignore a last line still being written. | Local: `test_service.py::test_operators_verify_the_log_from_the_command_line` | **Fixed** | N |
| SR-7 | Audit integrity | Medium | `packages/policy/src/stateway_policy/shipping.py` (`ObjectStore.put_new`, `_ship_once`); `packages/service/src/stateway_service/storage.py` (`S3ObjectStore.put_new`) | The shipper overwrote segment objects, so a replaced segment couldn't be told apart from a re-upload. | Done: segments are write-once. S3 uploads use `If-None-Match: *` and files are published with `os.link`, so an existing key is never replaced. An identical existing object counts as shipped; a different one stops shipping with an error. Production buckets need a write-once retention lock against other writers, as `SECURITY.md` and the service README say. | Local: `test_shipping.py::test_segments_are_write_once`, `test_service.py::test_s3_store_puts_gets_and_lists_with_stubbed_api`; behavior against real S3 or R2 is Unverified | **Fixed** (residual risk documented) | N |
| SR-8 | Policy | Medium | `packages/service/src/stateway_service/identity.py` (`JwtVerifier`), `app.py` (`_intent`), `config.py` (`AuthConfig.intent_claim`) | In central mode the caller picked the intent on every call through `stateway-intent`, so intent binding was enforced only on the client. | Done: with `[auth] intent_claim`, the intent comes from the verified JWT, a token without the claim is rejected, and a request naming another intent is denied as `intent_mismatch` and recorded. It needs JWT auth and is off by default; without it the caller still names the intent, as `SECURITY.md` says. | Local: `test_service.py::test_a_token_bound_intent_cannot_be_switched_per_call`, `test_without_a_bound_intent_the_request_must_name_one` | **Fixed** (needs `intent_claim`) | N |
| SR-9 | Supply chain | Medium | `packages/policy/pyproject.toml` (`cedarpy==4.12.2`); `tools/verify_provenance.py`; ADR-0001 | The maintainer and source of `cedarpy` were unconfirmed, and PyPI's metadata names neither. | Done: the source is `k9securityio/cedar-py` (Apache-2.0), named by Cedar's own `cedar-awesome` list, and it wraps the official `cedar-policy` 4.12.0 crates. Every wheel pinned in `uv.lock` has a Sigstore build attestation from that repository's `CI.yml` at tag `v4.12.2`; `make provenance` checks this in CI on every change, weekly and after Dependabot updates. ADR-0001 records the evidence, when to revisit (lagging Cedar releases, an inactive maintainer) and the fallbacks. | Local: `make provenance` verified all 9 locked wheels, and rejects a wrong repository, a wrong tag or a wrong hash; `tests/test_provenance.py` | **Fixed** | N |
| SR-10 | Approvals | Low | `packages/policy/src/stateway_policy/approval_queue.py:205-209` | An approval landing as the wait was cancelled left the queue and the decision log disagreeing. | Done: when the row was already decided at the deadline, the stored decision is returned. | Local: `test_approval_queue.py` | **Fixed** in `8576e17` | N |
| SR-11 | Supply chain | Low | `packages/skills/src/stateway_skills/bundle.py:32`, `:40-48` | Manifest skill names and file paths weren't validated. | Done: names match the skill name pattern, and empty, `.` and `..` path segments are rejected. | Local: `test_skills.py::test_bundle_manifest_rejects_paths_outside_the_skill` | **Fixed** in `8576e17` | N |
| SR-12 | Data handling | Low | `packages/harness/src/stateway_harness/tools.py` (`SkillToolSource.call`); `packages/telemetry/src/stateway_telemetry/recorder.py` | Trace files used the default umask, and a failed skill read returned the filesystem path to the model. | Done: trace files are created with mode 0600 (`8576e17`), and an unreadable skill body now returns a generic error to the model while the path goes only to the log. | Local: `test_harness.py::test_unreadable_skills_hide_host_paths_from_the_model` | **Fixed** | N |
| SR-13 | Identity | Low | `packages/service/src/stateway_service/config.py` (`_verifier`) | `auth.mode = "static"` was accepted in any deployment without a warning. | Done: the service logs a startup warning in static mode that names `jwt` mode for production. | Local: `test_service.py::test_static_tokens_warn_that_they_are_for_local_use` | **Fixed** | N |
| SR-14 | Developer workflow | Low | `.github/dependabot.yml`; `.github/workflows/audit.yml`; `Makefile` (`audit`) | No automated dependency updates or advisory scanning. | Done: Dependabot proposes weekly updates to `uv.lock`, the SHA-pinned Actions and the digest-pinned Dockerfile images. `make audit` runs `pip-audit` (a locked dev dependency) over every hashed requirement in `uv.lock`, and the audit workflow runs it on every change and weekly. | Local: `make audit` reports no known vulnerabilities across the lockfile; Dependabot's first run is Unverified | **Fixed** | N |
| SR-15 | Gateway | High | `app.py` `_discover` | The startup tool re-check hid every catalog tool in the service tests, and the change failed lint. That was in uncommitted work at the first audit. | Done: the committed version passes lint and every service test. | Local: `test_service.py::test_hidden_tools_leak_no_schema_and_invalid_calls_are_recorded` | **Fixed** before commit (`9ed7e43`) | N |
| SR-16 | Code quality | Low | `packages/service/src/stateway_service/app.py` (`ServiceDependencies`) | A docstring followed the wrong field. | Done: the docstring is back under `retain_local_records`. | Local (code) | **Fixed** in `cc3439a` | N |
| SR-17 | Audit integrity | High | `shipping.py` (`_read_batch`, `_attempt`); `app.py` (`ready`) | After compaction the shipper rescanned only one 8 MiB window from the start; with the default 10,000 retained records it shipped nothing again, reported success, and stopped compaction. | Fixed: checkpoints carry the log file's identity; a replaced file is scanned window by window; a flush that leaves earlier records unshipped is reported as a stall. | Local: `test_shipping.py::test_shipping_continues_after_compaction_keeps_more_than_one_read`, `::test_a_lagging_replica_never_stalls_the_primary_after_compaction`, `::test_after_compaction_an_idle_shipper_rebases_its_checkpoint`, `::test_a_shipper_that_falls_behind_reports_a_stall` | **New; Fixed** on branch | Y |
| SR-18 | Performance | Medium | `cedar.py` (`CedarEngine.evaluate`) | Cedar re-parsed the whole bundle on every evaluation, on the event loop: 87 ms per decision with 100 agents. | Fixed: one parsed `cedarpy.PolicySet` per policy text, cached. | Local: `test_policy.py::test_policies_are_parsed_once_and_decide_exactly_as_policy_text` | **New; Fixed** on branch | N |
| SR-19 | Approvals | Medium | `app.py` (`decide_approval`) | The user an agent acts for could approve its own request; approvers aren't scoped to agents or tools. | Self-approval fixed (`403 self_approval`). Scoping open: needs a decision. | Local: `test_service.py::test_the_user_an_agent_acts_for_cannot_approve_its_request` | **New; Partly fixed** | N |
| SR-20 | Data handling | Medium | `approval_queue.py` | Full call arguments stayed in `approvals.db` forever. | Fixed: arguments removed when a row is decided or expired; decided rows purged after `approval_retention_days`; `secure_delete`; WAL truncated on purge. | Local: `test_approval_queue.py::test_arguments_are_removed_once_decided_and_old_rows_are_purged` | **New; Fixed** on branch | N |
| SR-21 | Gateway | Medium | `app.py` (`_discover`); `gateway.py`; `catalog.py` | A failed discovery kept every tool of that server usable on its old approval; one invalid tool name failed a whole server; a rejected listing was half-applied. | Fixed: the server's tools are hidden as `server_unverified` until a check succeeds; invalid descriptors are dropped one at a time; listings are checked before any change. | Local: `test_service.py::test_tools_are_hidden_while_their_server_cannot_be_checked`, `test_gateway.py::test_a_rejected_listing_leaves_the_catalog_unchanged`, `::test_an_invalid_upstream_tool_does_not_stop_the_others_being_checked` | **New; Fixed** on branch | N |
| SR-22 | Hardening | Medium | `app.py`; `approval_queue.py`; `gateway.py` | One agent could hold every connection; the pending-approval cap was check-then-insert; upstream calls had no deadline. | Fixed: `max_calls_per_agent` (denied as `too_many_calls`), atomic cap, `tool_timeout_seconds`. | Local: `test_service.py::test_one_agent_cannot_hold_more_than_its_share_of_calls`, `::test_a_slow_upstream_call_times_out`, `test_approval_queue.py::test_the_pending_cap_holds_under_concurrent_escalations` | **New; Fixed** on branch | N |
| SR-23 | Operations | Medium | `app.py` (`ready`) | `/ready` stayed 200 when the log refused writes, and didn't show discovery status. | Fixed: `DecisionLog.healthy` gates readiness; `discovery` is reported per server. | Local: `test_service.py::test_ready_reports_a_log_that_refuses_writes` | **New; Fixed** on branch | N |
| SR-24 | Identity | Medium | `identity.py` (`JwtVerifier`) | Every verification took one lock and a thread hop; one failed JWKS refresh rejected every caller for 30 s. | Fixed: lock-free cache while fresh, one coalesced fetch on expiry, last key set kept for `jwks_max_stale_seconds` only while the endpoint fails. | Local: `test_service.py::test_a_short_key_endpoint_outage_keeps_the_last_keys_for_a_bounded_time`, `::test_removed_keys_expire_and_a_down_endpoint_backs_off` | **New; Fixed** on branch | N |
| SR-25 | Audit integrity | Low | `decision_log.py` (`_tail`) | The log continued the chain from an edited last record. | Fixed: opening refuses a last record that doesn't hash to itself. | Local: `test_policy.py::test_a_log_whose_last_record_was_edited_is_refused_at_startup` | **New; Fixed** on branch | N |
| SR-26 | Durability | Low | `decision_log.py`; `shipping.py` (`FileObjectStore`) | No directory fsync when the log was created; file segments published without fsync. | Fixed. `os.fsync` on macOS is still not a full flush (development only). | Local (code) | **New; Fixed** on branch | N |
| SR-27 | Performance | Low | `decision_log.py` (`append`) | One open, write, fsync and close per record under one lock. | Open: group commit would need an ADR-0007 note; depends on expected decision rates. | Unverified (not measured on the target disk) | **New; Open** | N |
| SR-28 | Operations | Low | `recorder.py` (`JsonlTraceSink`) | Trace file reopened per event and never rotated. | Fixed: kept open; rotates at `trace_log_max_bytes`. | Local: `test_telemetry.py::test_jsonl_sink_rotates_at_its_size_limit` | **New; Fixed** on branch | N |
| SR-29 | Data handling | Low | `enforcement.py`; `events.py`; `agent.py` | The identifier alphabet admitted email addresses and base64; some trace fields skipped `safe_identifier`, and a bad one raised after the tool ran. | Fixed: alphabet narrowed to letters, digits and `._:-`; all those fields bounded. | Local: `test_telemetry.py::test_untrusted_identifiers_are_hashed` | **New; Fixed** on branch | N |
| SR-30 | Data handling | Low | `pdp.py` (`on_behalf_of`) | The delegated user is recorded raw in write-once segments; the reference architecture says pseudonymous. | Open: needs a decision (pseudonymizing breaks delegation patterns and changes `stateway.decision.v1`). | Local (code) | **New; Open** | N |
| SR-31 | Gateway | Low | `gateway.py` (`McpClientConnection.call_tool`); `app.py` | Upstream results are read whole before truncation; no redaction is configured. | Open. | Local (code) | **New; Open** | N |
| SR-32 | Operations | Low | `config.py` (`_RELOADED`) | Removing an approver or narrowing an allowlist needed a restart. | Fixed: `[allowlists]`, `[identities]` and `[approvers]` reload on `SIGHUP`. | Local: `test_service.py::test_sighup_applies_allowlists_identities_and_approvers` | **New; Fixed** on branch | N |
| SR-33 | Secrets | Low | `cli.py` (`_approvals`) | The approver token could be sent over plain HTTP to a remote host. | Fixed: `http://` only for loopback. | Local: `test_service.py::test_approvals_command_calls_the_approver_routes` | **New; Fixed** on branch | N |
| SR-34 | Supply chain | Low | `.github/workflows` | The image's OS packages aren't scanned. | Open: adding a scanner action is a supply-chain choice. | Local (workflow files) | **New; Open** | N |
| SR-35 | Policy | Medium | `app.py` (`_intent`); ADR-0008 | Behind IAP, `intent_claim` is unavailable, so the reference deployment can't bind the intent. | Open: needs an ADR (for example a session token issued by stateway). Documented in `SECURITY.md`. | Local (code and ADR) | **New; Open** | N |

## 6. Production gap list

1. **SR-17**, fixed on `fix/audit-remediation`; closing evidence: the four `test_shipping.py`
   tests named in its row. Merge before running central mode with `[shipping]`.

Earlier status:

No item qualifies under the freeze. SR-1, the only blocker, is fixed in `e72e5cf` and proven by
`test_policy.py::test_records_hold_only_declared_inputs_and_identifiers` and
`test_service.py::test_caller_text_never_reaches_the_decision_log`.
