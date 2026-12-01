# stateway-evals

Golden cases, trajectory grading and with-skill versus without-skill ablation.

- `GoldenCase` fixes a prompt and intent, plus the expected executed tools, expected
  denials and answer fragments.
- `grade_trajectory(expected, actual)` scores the right tools in the right order
  (`in_order`), or an identical sequence (`exact`).
- `run_suite(name, cases, run)` grades each case; `run` is an async function that executes
  an agent for a case, usually with a `RecordedProvider`.
- `ablate(cases, with_skill=..., without_skill=...)` compares the two variants with a
  `Judge`. The default `TrajectoryJudge` is deterministic and sees outcome metrics only.
- `to_evidence(skill, suite, ablation)` binds the results to the skill's digest for
  `stateway_skills.promote`.
