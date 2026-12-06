# Formats: `stateway.gateway.catalog.v1`

Schema: [catalog.schema.json](catalog.schema.json). The catalog lists each tool's server,
MCP descriptor (name, description, input schema), descriptor digest, `enabled`,
`approved_digest`, `owner` and declared `policy_inputs`. Two optional fields were added in a
compatible way: `passes_user` (send the verified user to the tool's server in the call's
`_meta`; default false) and `knowledge` (the knowledge source the tool searches; default null).

A tool is usable only when it is enabled and `approved_digest` equals the current digest.
The digest is the SHA-256 of the descriptor's canonical JSON, so any change to a tool's
description or input schema hides the tool until its owner approves the new digest.
