---
name: update-docs
description: Edit a document under docs/ after reading it, keeping the existing structure.
metadata:
  version: "1.0.0"
---
# Update docs

1. Call `read_doc` on the target document.
2. Call `write_doc` with the full new content. Writes need human approval.
3. Summarize the change in one sentence.

## Errors and recovery

- If the write is denied, report the decision ID and stop.
