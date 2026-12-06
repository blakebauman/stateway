---
name: stateway-evals
description: Change stateway golden cases, trajectory grading, with/without-skill ablation or the eval evidence that gates skill promotion and model-backed deciders.
---

# Evals

`GoldenCase` in `packages/evals/src/stateway_evals/runner.py` fixes a prompt, its intent, the
expected tool sequence, expected denials and answer fragments. Tools are recorded or mocked by
the caller, for example with the harness `RecordedProvider`, so cases run without a live model.
`grade_trajectory` in `trajectory.py` scores in [0, 1]: `in_order` tolerates extra calls with a
penalty, `exact` passes only on an identical sequence. Keep scores bounded and symmetric.

An app keeps its cases in the file its manifest names with `evals` (`EvalCases` in `cases.py`,
`stateway.evals.v1`). `stateway check` validates it against the registry.

`run_suite` reports per-case results. `ablate` replays each case with and without the skill and
asks a `Judge` which run is better; ties count as half a win. `TrajectoryJudge` is deterministic
and sees only outcome metrics, never which variant had the skill. Keep any new judge blind the
same way.

`to_evidence` binds suite and ablation results to the exact skill digest. That `EvalEvidence` is
what `promote` in `stateway_skills` checks for `core` and `always_on` tiers
([stateway-skills](../stateway-skills/SKILL.md)). `evidence_shortfalls` there is the bar on its own.

Under `stateway dev`, a job started with `skill` measures one skill (`SkillMeasure` in
`packages/service/src/stateway_service/evaluation.py`). It reuses the runs with the skill for
the comparison, so a case costs two runs per repeat. The evidence names the digest of the
skill in the build in force, and it is written to disk only by the save route.

`Authoring.add_eval_case` appends a case to the app's cases file as a `[[cases]]` table and
checks that the file still loads with exactly that case. It never rewrites what is there.

A model-backed `Decider` for intent selection
(ADR-0006) needs the same kind of evidence that it beats `RuleDecider` before it replaces it, and
its model version must be recorded so replay stays reproducible.

Run `uv run pytest packages/evals/tests/test_evals.py`. When a recording changes, update
`examples/governed_docs/recording.json` and run `tests/test_example.py`.
