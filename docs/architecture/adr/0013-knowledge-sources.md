# ADR-0013: Knowledge sources that stateway governs and does not hold

**Status:** proposed, 2026-12-05

## Context

An agent is only useful to a business if it can read what the business knows: handbooks,
runbooks, policies, tickets. Today an app can enable any MCP tool, and the example reads
documents that way. Nothing says which tools are knowledge, what a search result looks
like, or how a person's own access rights reach the place the documents live.

Knowledge runs into three existing rules:

- **Content.** stateway stores no prompts, model output or tool results, and traces and
  decision records hold only declared policy inputs.
- **Enforcement.** Every tool call is decided, and its record made durable, before it runs.
  Retrieval can't be a side door around that.
- **The user.** A run acts for a verified user, and the model can never choose that user.

## Options

**Where the content and its index live**

| Option | For | Against |
|---|---|---|
| **In sources stateway governs: search services reached as MCP tools** | stateway keeps no documents. A source is enabled, locked and decided like any tool. Any search product can be a source. | Someone has to run the source. Relevance is the source's business. |
| Inside stateway: it ingests documents and keeps an index | One thing to run. | stateway would store business content, with a store to secure, back up and delete from. It reverses a rule every earlier decision relies on. |
| Plain MCP tools with no shared shape | Nothing to build. | No common result, no citations, and no way for a source to know who is asking. |

**How a person's access rights apply**

| Option | For | Against |
|---|---|---|
| **Policy decides the search; the source also learns the verified user** | Cedar decides whether this agent, intent and user may search this source. A source that knows document permissions can filter for the person. | The source trusts stateway to name the user, so it must accept calls only from stateway. |
| Policy only | No new trust. | Everyone allowed to search a source sees the same results. |

**How the user reaches the source**

| Option | For | Against |
|---|---|---|
| **In the call's MCP `_meta`, set by the gateway** | The model never sees or sets it: it isn't in the tool's input schema. Works for any tool, not only searches. | A source must read `_meta`. |
| A tool argument the gateway fills in | Visible in the schema. | The gateway has to hide it from the model and strip whatever the model sends, for every such tool, forever. |

## Decision

1. **A knowledge source is a search tool on an MCP server.** It is listed under `[servers]`,
   its description is locked, and intents allow it in `actions`, exactly like any tool. The
   policy model does not change.
2. **A source answers in one format, `stateway.knowledge.v1`.** The tool takes a `query` and
   an optional `limit`. It returns results, each with an `id` that names the passage, a
   `title`, the passage `text`, and optionally a `uri`. This is a wire format: it carries
   content and stateway never stores it.
3. **The manifest names an app's sources.** `[knowledge.<name>]` gives the `tool` that
   searches it. For those tools the service checks the reply against the format, caps how
   much text reaches the model, and presents each passage with its `id` so answers can cite
   it. A reply that doesn't fit the format is an error result, not text for the model.
4. **A server may be told who the run acts for.** `[servers.<name>]` gains
   `passes_user = true`. The gateway then sends the verified user with every call to that
   server, in the call's `_meta` under `stateway/on-behalf-of`. It is off by default, so a
   server learns who is asking only when the app's author says so in a reviewed file.
5. **Traces and decision records gain no content.** A search is recorded like any call. The
   trace may add the number of results, never the query or the passages.
6. **A new package, `stateway-knowledge`, holds the format and a first source:** keyword
   search over a folder of Markdown and text files, started with
   `stateway knowledge serve`. It has no embeddings and no cloud dependency.
   - Files are split into passages by heading. A passage's `id` is its file path and
     position.
   - An `access.toml` in the folder can limit paths to users. A file with a rule is shown
     only to a matching user, and to nobody when the call names no user.
7. **It is built in this order:** the format and the folder source; `passes_user` and the
   `[knowledge]` table; the example app and the workbench.

## Why the others lost

- **Inside stateway:** it trades the one property that makes stateway easy to approve, that
  it holds no business content, for convenience a small source provides anyway.
- **Plain tools:** they work today, and they leave every app to invent its own result shape
  and its own answer to "who is asking".
- **Policy only:** document-level permissions are the first thing a security review asks
  about, and only the source knows them.
- **A tool argument for the user:** hiding and stripping it is a rule that must never be
  forgotten for any tool. `_meta` is outside what the model writes.

## Consequences

- A source with `passes_user` trusts whoever can call it to name the user. It must be
  reachable only by the stateway service. `SECURITY.md` gains this.
- Retrieved text is content an outsider may have written. The service presents it as
  quoted passages, and the agent's instructions treat it as data. That lowers, and does not
  remove, the risk of instructions hidden in documents; policy still decides every call the
  agent then makes.
- The service image gains the `stateway-knowledge` wheel, which needs only `mcp` and
  `pydantic`.
- Managed search products become further sources, each a small server that speaks the
  format. Choosing the first one is a later decision.
- The workbench can list an app's sources and show an answer's passages, because sources
  are named in the manifest.
