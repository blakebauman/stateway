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
