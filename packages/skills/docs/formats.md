# Formats: SKILL.md and `stateway.skills.bundle.v1`

## SKILL.md

A skill is a folder whose `SKILL.md` starts with YAML frontmatter:

| Key | Required | Rule |
|---|---|---|
| `name` | yes | lowercase words joined by hyphens, at most 64 characters, equal to the folder name |
| `description` | yes | non-empty, at most 1024 characters |
| `metadata.version` | no | short version string; defaults to `0` |

Other frontmatter keys are kept unchanged in `Skill.extra`. The markdown body follows the
frontmatter. Folders may also contain scripts and reference files. Symbolic links are
rejected. Lint warnings (not errors): bodies over 500 lines, no numbered steps, no section
on errors or recovery.

## `stateway.skills.bundle.v1`

Schema: [bundle-manifest.schema.json](bundle-manifest.schema.json). `bundle-manifest.json`
lists each skill's name, description, version, digest, tier, per-file SHA-256 digests and its
promotion record. The bundle digest is the SHA-256 of the manifest's canonical JSON.
`SkillBundle.load()` refuses a bundle whose digest or any file differs.

## `stateway.skills.signature.v1`

Schema: [bundle-signature.schema.json](bundle-signature.schema.json). `bundle-signature.json`
holds `digest`, `key_id`, `algorithm` (`ed25519`), `signature` (base64) and `signed_at`. The
signature covers the bytes `stateway.skills.signature.v1\n` followed by the digest, so it
cannot be replayed as a signature over other data. A signature whose `digest` differs from
the manifest's is rejected, so editing the manifest invalidates it.
