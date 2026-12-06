# Security

## Reporting a vulnerability

Please report vulnerabilities privately through GitHub's "Report a vulnerability" button
(Security → Advisories) on this repository rather than in a public issue.

## Security model

stateway puts a policy enforcement point in front of every agent tool call:

- **Deny by default.** Unknown agents, intents, tools or policy inputs are denied. So are
  policy engine errors, approval timeouts, and decisions that cannot be written to the audit
  log.
- **Decided before it runs.** Each decision is written to an append-only, hash-chained log
  and fsynced before the tool runs. A write that fails partway is rolled back; if that is
  impossible, the log refuses further writes until restart.
- **Pinned policy.** Policy bundles are content-addressed: a bundle whose content does not
  hash to its pinned digest cannot be loaded.
- **Verified callers.** In central mode, the agent always comes from a verified credential:
  a JWT from an identity-aware proxy, or a hashed static token. RFC 8693 `act` delegation
  supplies the user an agent acts for. Approvers are a separate identity set and cannot be
  agents, and the user an agent acts for can't approve that agent's request.
- **Hosted runs.** When the service runs an agent for a caller, the caller is a verified
  subject limited to the agents listed for it, the user comes from its token, and the service
  holds the run's intent. Tool calls take the same decision path as every other call. A run's
  prompts, model output and tool results stay in memory and are readable only by the caller
  that started it.
- **Viewers.** Subjects listed in `viewers` may read recent decision records, run summaries
  from the trace log and what the service has loaded, through read-only routes. They can't call tools, start runs or decide
  approvals, and an agent identity can't be a viewer. Decision records name users and
  declared policy inputs, so the role is audit access.
- **Editing an app.** Only `stateway dev` has routes that write an app's files, for one local
  token over loopback. They write the manifest, the registry and skills inside the app
  directory and nothing else. `stateway serve` has no such routes.
- **Workbench.** When configured, the service serves a browser page from its own origin.
  The page's files need no identity; every request the page makes is verified like any other
  caller's. The page loads nothing from other origins, can't be framed, and keeps run content
  in memory only.
- **Governed tools.** New tools are disabled by default. A changed description or schema
  hides the tool until its owner approves it again, and the service re-checks its upstream
  servers at startup and periodically. While a server's tools can't be checked, they are
  hidden.
- **Signed skills.** Skill bundles are pinned by digest and can be required to carry an
  Ed25519 signature from a trusted key.
- **Content stays out of traces.** Traces exclude prompts, model output and tool content.
  Identifiers the model or a caller supplies are hashed unless they look like identifiers
  (letters, digits and `._:-`), so an email address or base64 text is hashed too. Approval
  requests hold the full call arguments only until they are decided.

## Known limitations

- **Behind Google Cloud IAP, the intent can't be bound to the token.** IAP assertions carry no
  custom claims, so `intent_claim` and `act` delegation aren't available there, and the
  limitation below applies.
- **Without `intent_claim`, the caller chooses the intent.** Through the central service, the
  caller sends the session intent with each request. It is checked against the agent's
  declared intents, but a compromised agent could switch to its most permissive one. Set
  `[auth] intent_claim` so the signed token decides the intent; a request that names another
  intent is then denied.
- **Hosted runs put content and model credentials in the service process.** With `[runs]`,
  the process that writes the decision log also holds model API keys and, in memory, the
  content of runs in flight. Leave `[runs]` out of a deployment that must keep them apart.
- **The workbench's styles allow inline style attributes.** Its content security policy
  permits `'unsafe-inline'` for styles, which the components need. Scripts are limited to the
  service's origin and the page's own hashed bootstrap scripts.
- **Under `stateway dev`, the workbench link holds the local token.** It is in the URL
  fragment, which isn't sent to the server, but it is printed to the terminal and may stay in
  shell scrollback. The token works only against the local development service.
- **A channel caller is trusted to name the user.** A caller with `relays_users = true`
  states the person each run and approval is for, and the service doesn't verify it. Whoever
  holds that caller's credential can act as any user and decide approvals as any listed
  approver. Grant it only to a channel you operate, and guard the credential like an identity
  provider's signing key. Decision records don't say that a user was relayed.
- **Slack keeps what the Slack channel carries.** Prompts and answers posted through
  `stateway slack` are Slack messages, kept for as long as the workspace's retention says.
  stateway itself still stores none of it. A thread's earlier messages, from anyone in it,
  become the history of the next run in that thread.
- **A server with `passes_user` learns who each call is for, and trusts its caller.** The
  service sends the verified user in the call's MCP `_meta`; a model can't write it. The
  server can't tell stateway from anyone else who reaches it, so it must accept calls only
  from the service.
- **Retrieved passages are content someone else wrote.** The service shows a knowledge
  source's passages to the agent as quoted documents. A document can still carry
  instructions aimed at the model; policy decides every call the agent makes afterwards.
- **A hosted run's caller chooses its intent.** The calling application names the intent when
  it starts a run, and it is fixed for that run. Grant `[callers]` only to applications you
  trust to choose it.
- **The local log is not a standalone trust anchor.** Someone who can rewrite the local log
  file can truncate it or forge a compaction anchor without the local chain noticing.
  Ship the log to object storage and use `stateway verify-log` to check the local log against
  the shipped copy.
- **Shipped segments are protected only from the service.** The service writes each segment
  once and never replaces one, but anyone else with write access to the bucket can. In
  production, enable a write-once retention lock, such as S3 Object Lock in compliance mode.
- **Signed skill bundles can be rolled back.** Any bundle signed by a trusted key loads, so
  pin `expected_digest` when you need a specific version.
- **Constraints match literal text unless you opt in.** Declare path arguments with the
  `path` input type, which accepts only normalized relative paths. Use
  `case_insensitive = true` on `denied_patterns` when the target system ignores case.
- **The tool catalog file is not signed.** Set `catalog_digest` to pin it.

An independent review of the policy, service, identity, logging and skill-signing code found
one high and several medium-severity issues, all fixed with regression tests. See pull request
#1, merged on November 30, 2026. The production readiness audit and its status are in
[docs/audits/production-readiness.md](docs/audits/production-readiness.md).
