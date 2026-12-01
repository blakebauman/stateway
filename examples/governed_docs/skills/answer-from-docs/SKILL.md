---
name: answer-from-docs
description: Answer a question using only the team's documentation, citing the document read.
metadata:
  version: "1.0.0"
---
# Answer from docs

1. Call `list_docs` to see which documents exist.
2. Call `read_doc` with the path of the most relevant document.
3. Answer in two or three sentences and name the document you used.

## Errors and recovery

- If `read_doc` fails, say which path failed and answer only from documents you read.
- Never change documents while answering a question.
