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

Formats: [docs/formats.md](docs/formats.md).
