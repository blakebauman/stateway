# stateway-knowledge

Knowledge sources for stateway. A source is a search tool on an MCP server: an app enables
it like any tool, policy decides every search, and stateway keeps none of the documents.
[ADR-0013](../../docs/architecture/adr/0013-knowledge-sources.md) records the design.

This package holds the format a source answers in, [`stateway.knowledge.v1`](docs/formats.md),
and a first source: keyword search over a folder of files.

## Serve a folder

```sh
stateway knowledge serve --name handbook --dir ./handbook --port 8082
```

This serves one tool, `search_handbook`, at `http://127.0.0.1:8082/mcp`. Add the server and
the tool to the app like any other:

```toml
# stateway.toml
[servers.handbook]
owner = "people-team"
tools = ["search_handbook"]

[dev.servers]
handbook = "http://127.0.0.1:8082/mcp"
```

```toml
# registry.toml
[[tools]]
name = "search_handbook"
```

Then list `search_handbook` in the `actions` of the intents that may search it, and run
`stateway build --update-lock` to approve its description.

Name it as a knowledge source, and let its server know who is asking:

```toml
# stateway.toml
[servers.handbook]
owner = "people-team"
tools = ["search_handbook"]
passes_user = true

[knowledge.handbook]
tool = "search_handbook"
```

- **`[knowledge.<name>]`.** The service checks the tool's reply against the format and
  shows the agent each passage under its `id`, marked as quoted documents, within a budget
  of 10 passages and 12,000 characters. A reply in any other shape becomes an error result.
- **`passes_user`.** The service sends the verified user the run acts for with every call
  to that server. It is off by default. The embedded harness does not send it yet.

- **Files.** `.md`, `.markdown` and `.txt` files under the folder, up to 1 MiB each and
  5,000 files. Hidden files and links are skipped, so the source can't read outside its
  folder.
- **Passages.** A Markdown file is split at its headings, and long sections are cut at
  paragraphs. A passage's `id` is its path and position, such as `oncall.md#2`.
- **Search.** Keyword ranking (BM25) over words in the title and text, ignoring common
  English filler words in the query such as "how" and "the". There are no embeddings and no
  stemming: "rotate" does not match "rotation". The same folder and
  query always give the same answer.
- **Changes.** The index is in memory. Edited, added and removed files are picked up
  within a couple of seconds.

## Limit files to people

An `access.toml` in the folder limits paths to users:

```toml
[[rules]]
paths = ["hr/*"]
users = ["*@hr.example.com", "lead@example.com"]
```

- `*` matches any run of characters, `/` included, so `hr/*` covers everything under `hr/`.
- A file matching a rule is shown only to a user matching one of its rules. Files matching
  no rule are shown to everyone.
- The user is the verified person the run acts for, read from the call's `_meta` under
  `stateway/on-behalf-of`. A call that names no user sees only unrestricted files.
- The server must be listed with `passes_user = true`; otherwise it is told nothing and
  files under a rule stay hidden.
- If `access.toml` can't be read, every file is hidden until it is fixed.

The source believes whoever calls it about who the user is. Bind it to loopback or a private
network that only the stateway service can reach.

## Try it

[examples/handbook](../../examples/handbook) is a small app whose agent answers from a
handbook folder, with one directory limited to the people team:

```sh
stateway knowledge serve --name handbook --dir examples/handbook/handbook
stateway dev --manifest examples/handbook/stateway.toml
```

Its manifest points the agent's model at a local Ollama; change `[dev.models]` and the
`model` in `registry.toml` to use another.

## Use it from Python

`FolderSource(root).search(query, user=..., limit=...)` returns `SearchResults`.
`build_folder_server(name, root)` is the MCP server, usable in process.
