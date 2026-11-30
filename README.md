# doris

doris is a governed agent harness. It runs LLM agents whose tool calls pass through
policy enforcement before and after execution, with every decision recorded.

**Status:** project skeleton. The packages are not implemented yet; see
[ROADMAP.md](ROADMAP.md).

## Development

Requires Python 3.14 and uv >= 0.11.29.

```sh
uv sync --locked
uv run ruff check
uv run ruff format --check
uv run mypy
uv run pytest
uv run python tools/verify_release.py
```

## License

MIT, copyright 2026 Blake Bauman. See [LICENSE](LICENSE).
