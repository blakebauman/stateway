# ADR-0003: Skills live in Git and ship as digest-pinned bundles

**Status:** proposed, 2026-11-30

## Context

Uber keeps every skill in one Git repository, because "version control already gives each
skill an owner, a review, and a history". It uses tiers, and promotion is gated on evals
[U-SK]. A skill is a folder containing `SKILL.md` plus scripts and references [A-SK][U-SK].
At runtime the harness needs an immutable, verifiable set of skills.

## Options

| Option | For | Against |
|---|---|---|
| **Git as the source of truth, plus a built bundle** (a manifest with a digest per file, the tier, and a reference to eval evidence) published to an object store and pinned by digest | Review and history come from Git. Runtime is immutable and verifiable. Rollback means pinning the previous digest. | Needs a build step. |
| Database registry | Easy to query and rank. | Duplicates what Git already provides, and introduces a second source of truth. |
| Loading from a Git checkout at runtime | Simple. | Mutable. No proof of what actually ran. The runtime needs Git access. |

## Decision

1. `stateway-skills build` validates and lints the Git tree and writes
   `bundle-manifest.json` (versioned, with a JSON Schema) plus the content files.
2. Promotion records (tier, eval report digest, approver) live in the manifest.
3. The harness loads a bundle **by digest only**. Every telemetry event records the skill
   name, its version and the bundle digest.

## Why the others lost

- **Database:** duplicates provenance that Git already gives.
- **Live checkout:** not reproducible, and not auditable.

## Consequences

- Bundle signing is a planned extension; the manifest digest is the signing target.
- Discovery and ranking at Uber's scale is out of scope.
