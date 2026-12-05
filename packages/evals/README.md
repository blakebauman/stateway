# stateway-evals

Golden cases, trajectory grading and with-skill versus without-skill ablation.

- `GoldenCase` fixes a prompt and intent, plus the expected executed tools, expected
  denials and answer fragments. `allowed_tools` names tools the agent may also call, such as
  a confirming read, without a penalty. Loading a skill is never penalized.
- `grade_trajectory(expected, actual)` scores the right tools in the right order
  (`in_order`), or an identical sequence (`exact`).
- `run_suite(name, cases, run)` grades each case; `run` is an async function that executes
  an agent for a case, usually with a `RecordedProvider`. With a real model, pass `repeat=N`
  to run each case N times: rates average over every trial, and `cases` stays the number of
  distinct cases, so repeats never satisfy a minimum case count.
- `ablate(cases, with_skill=..., without_skill=...)` compares the two variants with a
  `Judge`, judging each pair of runs separately (`repeat=N` as above). The default `TrajectoryJudge` is deterministic and sees outcome metrics only.
- `EvalCases.load(path)` reads an app's cases file
  ([`stateway.evals.v1`](docs/formats.md)); each `EvalCase` is a `GoldenCase` that also names
  its agent and, optionally, the skill it measures and the user it runs for.
- `to_evidence(skill, suite, ablation)` binds the results to the skill's digest for
  `stateway_skills.promote`.
