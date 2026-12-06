# Format: `stateway.knowledge.v1`

Schema: [knowledge.schema.json](knowledge.schema.json).

## `stateway.knowledge.v1`: what a knowledge source answers

The reply of a source's search tool, as JSON. It is a wire format: it carries document text
and stateway never stores it.

A search tool takes a `query` string and an optional `limit`. It returns:

| Key | Meaning |
|---|---|
| `format` | `stateway.knowledge.v1` |
| `results` | Up to 50 passages, best match first |
| `results[].id` | Names the passage within the source, so an answer can cite it |
| `results[].title` | The document's title, with the section's when it has one |
| `results[].text` | The passage, up to 8,000 characters |
| `results[].uri` | Optional. Where a person can open the document. |

Unknown keys are refused. No results is an empty list, not an error.

The person a call is for is not an argument, so a model can't write it. A source that
filters by person reads the verified user from the call's MCP `_meta`, under
`stateway/on-behalf-of`, and must accept calls only from stateway.

Compatibility: adding an optional field keeps `v1`. Removing or retyping a field needs `v2`.
