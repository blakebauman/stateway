---
name: stateway-skills
description: Change stateway SKILL.md loading and linting, tier promotion, skill bundles, Ed25519 bundle signing or the signing CLI.
---

# Skills, bundles and signing

`load_skill` in `packages/skills/src/stateway_skills/skill.py` reads a SKILL.md folder and raises
`SkillError` for anything unloadable, including symlinks and size or file-count limits.
`lint_skill` reports style issues; only `error` severity blocks promotion.

`promote` in `promotion.py` gates tiers. `domain` needs distinct approvals. `core` and
`always_on` also need `EvalEvidence` for the exact skill name and digest, with enough cases, a
passing rate and an ablation win rate. Evidence comes from
[stateway-evals](../stateway-evals/SKILL.md); never accept evidence for another digest.

`build_bundle` in `bundle.py` copies promoted skills and writes `bundle-manifest.json`; the
manifest digest pins what the bundle contains. `SkillBundle.load` refuses a bundle unless it has a
pinned digest or a trusted signing key, every file matches the manifest, and nothing is a
symlink. `body` re-checks the digest when a skill is invoked, so progressive disclosure never
serves changed bytes. `always_on` skills appear in every agent's summaries.

`signing.py` signs the domain-separated message `stateway.skills.signature.v1\n` plus the digest
and writes `bundle-signature.json`, leaving the bundle digest unchanged. Verification accepts any
trusted key by key ID, which is how rotation works. The harness records the signing key ID in
`RunStarted` traces. The CLI is `python -m stateway_skills keygen | sign | verify`; private keys
are written with mode 0600 and may be encrypted with `STATEWAY_SIGNING_KEY_PASSPHRASE`.

The central service serves the same bundles through `load_skill` (`stateway-service`), so
loading rules apply there too.

Manifest and signature changes are format changes; follow
[stateway-formats](../stateway-formats/SKILL.md). Run
`uv run pytest packages/skills/tests` and
`tests/test_example.py::test_skills_are_signed_and_the_trace_names_the_signing_key`. See
[ADR-0003](../../../docs/architecture/adr/0003-skill-registry-storage.md).
