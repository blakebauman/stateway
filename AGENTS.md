# Project name

Use `stateway` for the project and CLI. Python imports use `stateway_*`, distributions
use `stateway-*`, environment variables use `STATEWAY_*`, and configuration lives in
`.stateway`.

## Python module and package organization

- Each distribution lives in `packages/<name>/` with its import package under
  `src/stateway_*/`, a `py.typed` marker, a `README.md`, its own `tests/` directory and
  a copy of the root `LICENSE`. `tests/test_repository.py` enforces this layout.
- Use short, descriptive lowercase module names. Place new code in the package that
  owns its behavior. Treat repeated filename prefixes as a cue to group modules.
- Export public names explicitly through `__all__` in each `__init__.py`.
- Organize tests by the behavior they exercise. Run the formatting, lint, type and
  test checks before finishing a change.

## Third-party code

Do not copy or adapt source, fixtures or test suites from other projects into this
repository. Use maintained libraries as ordinary PyPI dependencies instead. The
repository carries no third-party notice files, and the tests and release check fail if
one appears.
