# Working on stateway

stateway is a governed agent harness. Every tool call passes a policy enforcement point that asks a
deterministic Cedar decision point and records the decision before the call runs, in process
through the harness or centrally through `stateway serve`. Read the [reference architecture](docs/architecture/02-reference-architecture.md)
and the [ADRs](docs/architecture/adr/) for intended guarantees, and the [README](README.md) for
features you can exercise locally.

## Project name

Use `stateway` for the project and CLI. Python imports use `stateway_*`, distributions use
`stateway-*`, environment variables use `STATEWAY_*`, and configuration lives in `.stateway`.

## Workspace

Use Python 3.14 and uv >= 0.11.29; CI and the service image pin uv 0.13.10. Run
`uv sync --locked` after changing dependencies.

Ten packages live under `packages/`; dependencies point down this list:

- `stateway-service`: central mode (`stateway serve`, `Dockerfile`). Depends on evals, runtime,
  harness, gateway, knowledge, policy, skills and telemetry. `stateway_policy.Enforcer` is the single enforcement path shared with the harness.
- `stateway-evals`: golden cases, the cases file and grading. Depends on harness and skills.
- `stateway-runtime`: hosted runs (`RunManager`) and the run event stream. Depends on harness.
- `stateway-harness`: agent loop, `ModelProvider` protocol, `PolicyGuard` (the PEP) and skill
  loading. Depends on the four below it.
- `stateway-policy`: registry, Cedar compilation (`cedar.py`), decision point (`pdp.py`),
  hash-chained `DecisionLog`, approvals and replay. No workspace dependencies.
- `stateway-gateway`: MCP tool catalog and gateway. No workspace dependencies.
- `stateway-skills`: SKILL.md, promotion, bundles and signing. No workspace dependencies.
- `stateway-telemetry`: trace events and OTel spans. No workspace dependencies.
- `stateway-knowledge`: the search result format and the folder source
  (`stateway knowledge serve`). No workspace dependencies.
- `stateway-channels`: the Slack channel (`stateway slack`), a client of the service's HTTP API.
  No workspace dependencies, and nothing depends on it: the service loads it only for that
  command, and the service image leaves it out.

Keep these invariants: deny by default; the decision record is fsynced before a tool runs; traces
and decision records hold only declared policy inputs, never prompts or tool content; policy
decisions are deterministic.

## Web

`web/` is a pnpm workspace (Node 24) for browser interfaces, apart from the Python workspace.
`web/workbench` is the workbench ([ADR-0011](docs/architecture/adr/0011-workbench.md)): React
Router with server rendering off, built to static files under `/workbench/`. `web/ui` holds its
React primitives (shadcn/ui on Radix), its theme (`src/theme.css`) and the utilities they are
written in. [web/DESIGN.md](web/DESIGN.md) describes the design system.

- Anything that shows an agent at work (a conversation, a tool call, a choice put to the
  person, the message field) is composed from shadcn's
  [AI Elements](https://ui.shadcn.com/docs/ai-elements) on the `web/ui` primitives, in the Radix
  variant. Their examples use the AI SDK; here run events are mapped to them
  (`app/lib/transcript.ts`), and the AI SDK is not a dependency.

- Pin every version exactly in the catalog in `web/pnpm-workspace.yaml`, and nowhere else.
- `make web-check` runs Biome, `tsc`, Vitest and the build. `make check` does not run it.
  The image build runs the same checks in its own stage, so CI's `container` job covers them,
  and ships the output in the `stateway-service` wheel; the runtime image holds no Node.
- `stateway dev --workbench web/workbench/build/client` serves a local build at `/workbench/`.
- `pnpm dev` in `web/workbench` serves the page and sends `/v1` to a local `stateway dev`
  (`STATEWAY_URL`, default `http://127.0.0.1:8080`).
- Run content stays in the page's memory. Never write it, or a token, to browser storage.

## Python module and package organization

- Each distribution lives in `packages/<name>/` with its import package under
  `src/stateway_*/`, a `py.typed` marker, a `README.md`, its own `tests/` directory and a copy of
  the root `LICENSE`. `tests/test_repository.py` enforces this layout.
- When adding a package, add its `src` directory to `mypy_path` and its `tests` directory to
  `testpaths` in the root `pyproject.toml`, and add it to the root project's dependencies and
  `[tool.uv.sources]`.
- Use short, descriptive lowercase module names. Place new code in the package that owns its
  behavior. Treat repeated filename prefixes as a cue to group modules.
- Export public names explicitly through `__all__` in each `__init__.py`.

## Formats

Versioned formats (`stateway.trace.v1`, `stateway.decision.v1`, `stateway.policy.bundle.v1`,
`stateway.skills.bundle.v1`, `stateway.gateway.catalog.v1`, `stateway.recording.v1`,
`stateway.run.v1`, `stateway.app.v1`, `stateway.lock.v1`, `stateway.release.v1`,
`stateway.evals.v1`, `stateway.knowledge.v1`) each have a
JSON Schema generated by `tools/generate_schemas.py`, an entry in the owning package's
`docs/formats.md`, and golden fixtures where records are produced. A format change updates all
three; the repository test fails on stale schemas.

## Checks

The `Makefile` runs every check the way CI does; `make help` lists the targets. Run
`make check` before finishing a change. It runs, in CI order:

```sh
make lint           # ruff check (E, F, I, UP, B, ASYNC, RUF, S, DTZ; line length 100)
make format-check   # ruff format --check; `make fix` applies fixes and formatting
make typecheck      # strict mypy with the pydantic plugin
make test           # package tests, root tests/ and the example
make release        # isolated build and install check
```

`make schemas` regenerates the format schemas, `make example` runs the offline example into
`build/example`, and `make image-check` builds the service image and checks its user.
`make serve` runs central mode locally in Docker (`deploy/local/compose.yaml`; `tools/local_service.py`
builds the example app's release into `build/local/`), `make agent` runs the example agent against it
with a real model (`examples/governed_docs/central.py`), `make eval` evaluates the example skills
with a real model (`examples/governed_docs/evals.py`), `make approvals` acts as the approver,
`make token` mints local JWTs
(`tools/local_token.py`), and `make serve-stop` stops it.
`make audit` checks every locked dependency against known advisories; it queries PyPI, and CI
runs it on every change and weekly. `make provenance` checks that every locked `cedarpy` wheel
carries a build attestation from its source repository and release tag (`TRUSTED` in
`tools/verify_provenance.py`); it needs an authenticated `gh`, and CI runs it with the audit.
Dependabot (`.github/dependabot.yml`) proposes updates to `uv.lock`, the pinned Actions and the
Dockerfile base images.

Organize tests by the behavior they exercise. Pytest uses `--import-mode=importlib` and
`asyncio_mode = "strict"`, so async tests need `@pytest.mark.asyncio`. Run one test with
`make test ARGS=packages/policy/tests/test_policy.py::test_decisions`.

## Repository skills

- Read [stateway-policy](.agents/skills/stateway-policy/SKILL.md) when changing the registry,
  Cedar compilation, the decision point, reason codes or intent selection.
- Read [stateway-decision-log](.agents/skills/stateway-decision-log/SKILL.md) when changing the
  decision log, its hash chain, compaction, shipping, the replica or replay.
- Read [stateway-enforcement](.agents/skills/stateway-enforcement/SKILL.md) when changing the
  `Enforcer`, `PolicyGuard`, approvals or on-behalf-of delegation.
- Read [stateway-gateway](.agents/skills/stateway-gateway/SKILL.md) when changing the tool
  catalog, tool visibility, upstream MCP connections or the service's MCP proxy.
- Read [stateway-skills](.agents/skills/stateway-skills/SKILL.md) when changing SKILL.md loading,
  promotion, skill bundles or bundle signing.
- Read [stateway-service](.agents/skills/stateway-service/SKILL.md) when changing central mode:
  configuration, caller identity, tenant isolation, storage, routes or the container image.
- Read [stateway-formats](.agents/skills/stateway-formats/SKILL.md) when adding or changing a
  versioned format, a trace event or a JSON Schema.
- Read [stateway-evals](.agents/skills/stateway-evals/SKILL.md) when changing golden cases,
  trajectory grading, ablation or eval evidence.
- Read [stateway-readiness-audit](.agents/skills/stateway-readiness-audit/SKILL.md) when running
  a launch readiness or feature-freeze audit.

## Third-party code

Do not copy or adapt source, fixtures or test suites from other projects into this repository.
Use maintained libraries as ordinary PyPI dependencies instead. The one exception is `web/ui/src`:
shadcn/ui components are distributed as source (MIT), so they are added there with the shadcn
CLI and nowhere else. The repository carries no
third-party notice files, and the tests and release check fail if one appears.
