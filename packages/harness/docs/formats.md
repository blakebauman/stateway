# Formats: `stateway.recording.v1`

Schema: [recording.schema.json](recording.schema.json). An offline model recording names the
model and lists responses in order. Each response has an assistant `message` (text and tool
calls), `usage`, `finish_reason` and optional `expect_tools`. When `expect_tools` is set,
`RecordedProvider` fails if the tools offered in that request differ, which catches changes
to tool visibility. See [examples/governed_docs/recording.json](../../../examples/governed_docs/recording.json).
