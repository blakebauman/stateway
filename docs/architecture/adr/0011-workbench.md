# ADR-0011: A workbench served by the service

**Status:** proposed, 2026-12-05

## Context

Everything stateway does is reachable only from a terminal: `stateway check`, `build`, `dev`,
`approvals`, `make eval`, and `curl` against `/v1/runs`. A person building an agent can't try
it under an intent and see why each call was allowed or denied without reading JSON. An
approver or auditor has no view of pending approvals or recent decisions.

A workbench is a web interface for that. It runs into four existing rules:

- **Content.** A playground shows prompts, model output and tool results. None of that may be
  stored, traced or recorded ([ADR-0009](0009-hosted-runs.md)).
- **Policy changes.** The service has no route that changes policy. An app's sources live in
  Git, and reviewing a change there is the approval, including for tool descriptions
  ([ADR-0010](0010-app-manifest.md)).
- **Identity.** Every route except `/health` and `/ready` needs a verified subject, and
  decision records name the users agents act for.
- **Supply chain.** Dependencies are locked, hash-checked and audited, and the repository is
  Python only.

## Options

**Where it runs**

| Option | For | Against |
|---|---|---|
| **Static assets served by the service, off unless configured** | One deployment and one identity boundary. Same origin as the API, so no cross-origin rules. | The image grows, and the service serves a browser for the first time. |
| A separate web application | Scales and deploys apart. | A second service to secure, and cross-origin access to an API that carries content. |
| A desktop or terminal interface | No browser surface. | Nothing an approver or auditor can open from a link. |

**How authoring works**

| Option | For | Against |
|---|---|---|
| **Edit the app's files, only under `stateway dev`** | Git stays the source of truth. A deployed service still can't change policy. | Authoring needs a local checkout. |
| Routes that change policy on a deployed service | Edit from anywhere. | A second source of truth, a new high-privilege role, and approval outside review. ADR-0010 rejected this. |

**How the interface is built**

| Option | For | Against |
|---|---|---|
| **A single-page application built to static files: React, React Router, Tailwind and Radix-based components** | Streaming chat, tables, forms and an editor are ordinary work. No Node at runtime. | A second toolchain and lockfile to audit. |
| The same stack rendered on a server | Per-response script nonces and server-held sessions. | A Node or Workers runtime beside the Python service, and a second thing to deploy and secure. |
| Hand-written modules with no build and no dependencies | No new supply chain. | Slow to build and maintain beyond a few screens. |
| Pages rendered by the service | No JavaScript toolchain. | The playground's live event stream fits poorly, and the service gains templating and session handling. |

## Decision

1. **The workbench is static assets served by the service at `/workbench`**, off unless
   `service.toml` has a `[workbench]` section. `stateway dev` turns it on. It is a client of
   the same routes any caller uses, plus the read routes in point 4. The static files are
   served without a caller identity, since a browser can't attach one to a page load and
   they hold nothing about the deployment; every request the page makes is verified.
2. **Two modes, decided by how the service was started:**
   - **Under `stateway dev`:** playground, authoring, checks and builds, evals and replay.
   - **In a deployment:** playground for callers, approvals for approvers, and read-only
     views of decisions, releases and eval evidence. Nothing in a deployment edits an app.
3. **Authoring edits files.** Under `stateway dev` only, loopback-only routes read and write
   the manifest, the registry and the skills in the app directory, and run `check` and
   `build`. The tool lock is read-only there: only a build asked to update it rewrites it.
   The developer commits the result. These routes don't exist in `stateway serve`.
4. **A `viewer` role reads the audit trail.** `viewers` lists verified subjects that may
   call new read-only routes under `/v1/audit`: recent decisions from the local log, the
   loaded release, and the trace summary. Viewers can't start runs or decide approvals. Decision records name
   users and policy inputs, so this role is granted like audit access.
5. **The playground holds its conversation in the page.** It starts runs through `/v1/runs`
   and reads their events. Content lives in the page's memory and is gone on reload. It is
   never written to browser storage, and the service keeps it only as ADR-0009 already
   allows.
6. **Tool content follows the caller's grant.** A caller without `tool_content` sees each
   call's tool, decision and reason, not its arguments or result.
7. **Identity comes from where it already does.** Behind an identity-aware proxy the browser
   is already authenticated and the proxy adds the signed assertion. Under `stateway dev` the
   command prints a link carrying the local token in the URL fragment, which the page keeps
   in memory for the session.
8. **The interface is a single-page application built to static files.** Sources live in
   `web/workbench/`; `web/` is the workspace for everything built with this toolchain.
   - **Stack:** TypeScript, React, React Router in framework mode with server rendering off,
     Vite, Tailwind CSS, and shadcn/ui components on Radix primitives with `lucide-react`
     icons, in `web/ui`. Conversations, tool calls and the message field are composed from
     shadcn's AI Elements, fed by run events with no AI SDK dependency.
     CodeMirror is the editor for the manifest, registry and skills. Model output is rendered
     as Markdown and never parsed as HTML.
   - **Tooling:** pnpm, Biome for lint and format, `tsc`, Vitest, and Playwright for browser
     tests against `stateway dev` with a recorded model.
   - **Supply chain:** versions are pinned exactly and locked. A version must have been
     published for three days before it installs, a package may not lose provenance between
     versions, and install scripts run only for packages on an allow list. CI audits the lock
     with the Python one.
   - **Delivery:** an image build stage produces the static files and the `stateway-service`
     wheel ships them. The runtime image holds no Node.
   - **Browser rules:** the service sends a content security policy that allows scripts,
     styles, fonts and requests from its own origin only, allows any inline bootstrap script
     by hash, and forbids framing. Fonts are bundled.
9. **It is built in this order:** playground with decisions; approvals and the decisions
   view; authoring, check and build; evals and replay.

## Why the others lost

- **Separate web application:** it adds a service and a cross-origin path for content, for
  no benefit at one tenant per deployment.
- **Policy-changing routes:** they undo the review that ADR-0010 makes the approval.
- **No-build, no-dependency interface:** the supply chain argument is real, but the evals
  and replay screens would be costly to build that way. A short, locked dependency list is
  the compromise.
- **Server-rendered pages:** the event stream and in-page conversation are the core of the
  playground.

## Consequences

- CI gains a JavaScript install, lint, type check, test and audit, and `make check` runs
  them. The release check must confirm the built assets are in the wheel.
- Contributors need Node 24 and pnpm to change the workbench. Python-only work doesn't.
- shadcn/ui components are distributed as source that a tool writes into the repository.
  The third-party code rule in `AGENTS.md` gains one exception, for `web/ui/src`.
- `SECURITY.md` gains the browser surface: the content security policy, the token in the URL
  fragment under `stateway dev`, and the `viewer` role.
- Authoring from a deployed workbench stays out. A team that wants it needs a Git-backed
  flow that opens a change for review, which is a later decision.
- Evals in the workbench run with a real model and spend tokens. The evals screen shows the
  case and repeat counts before a run starts.
- The trace viewer on the roadmap becomes the workbench's decisions and trace views.
