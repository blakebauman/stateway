# stateway-skills

SKILL.md skills: loading, validation, lint, tiering, eval-gated promotion, and digest-pinned
bundles for progressive disclosure.

```python
from pathlib import Path
from stateway_skills import SkillBundle, build_bundle, load_skill, promote

skill = load_skill(Path("skills/answer-from-docs"))
record = promote(skill, "domain", approved_by=("docs-lead",))
digest = build_bundle([(skill, record)], Path("out/skills"))
bundle = SkillBundle.load(Path("out/skills"), expected_digest=digest)
bundle.summaries(("answer-from-docs",))  # names and descriptions only
bundle.body("answer-from-docs")  # read on invocation, digest re-checked
```

**Tiers:**
- `domain` needs one approval and no lint errors.
- `core` and `always_on` also need `EvalEvidence` for the exact skill digest: enough cases, a
  minimum pass rate, and a with/without ablation win rate (`PromotionPolicy` sets the
  thresholds).
- `always_on` skills are offered to every agent.

## Signing

A digest pins *what* a bundle contains; an Ed25519 signature shows *who* published it.
`sign_bundle_digest()` writes `bundle-signature.json` next to the manifest without changing
the digest. `SkillBundle.load(root, trusted_keys={...})` then requires a valid signature
from one of the trusted key IDs, plus `expected_digest` if you also pin one. A load must pin
a digest, trust a key, or both. Trusting several key IDs lets you rotate keys.

```sh
python -m stateway_skills keygen --private signing.pem --public signing.pub.pem
python -m stateway_skills sign out/skills --key signing.pem --key-id skills-2026
python -m stateway_skills verify out/skills --trust skills-2026=signing.pub.pem
```

`keygen` writes the private key with mode 0600 and encrypts it when
`STATEWAY_SIGNING_KEY_PASSPHRASE` is set.

Formats: [docs/formats.md](docs/formats.md).
