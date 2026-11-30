# CLAUDE.md

Read `AGENTS.md` first. It sets naming, package layout and the third-party code rule.

## Commands

Requires Python 3.14 and uv >= 0.11.29. CI pins uv 0.12.10.

```sh
uv sync --locked
uv run ruff check            # lint (E, F, I, UP, B, ASYNC, RUF; line length 100)
uv run ruff format --check   # formatting
uv run mypy                  # strict, pydantic plugin
uv run pytest                # root tests/ (add package test dirs to testpaths)
uv run python tools/verify_release.py   # isolated build+install check (last CI step)
```

Pytest uses `--import-mode=importlib` and `asyncio_mode = "strict"`, so async tests need
`@pytest.mark.asyncio`.

## When adding a package

Add its `src` directory to `mypy_path` and `files`, and its `tests` directory to
`testpaths`, in the root `pyproject.toml`.

## Formats

Event, journal and trace formats are versioned. Each has a JSON Schema, an entry in the
owning package's `docs/formats.md`, and golden fixtures. A format change updates all three.
