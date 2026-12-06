/** Authoring under `stateway dev`: the app's files, its check and its build (`/v1/dev/app`). */
import { type Reply, record } from './service.ts';

export interface AppFile {
  /** Relative to the app directory. */
  path: string;
  kind: 'manifest' | 'registry' | 'skill' | 'evals' | 'lock';
  editable: boolean;
}

export interface AppState {
  files: AppFile[];
  /** What `stateway check` reports now. Empty when the app is ready to build. */
  problems: string[];
}

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item) => typeof item === 'string') : [];
}

function isFile(value: unknown): value is AppFile {
  const fields = record(value);
  return typeof fields.path === 'string' && typeof fields.kind === 'string';
}

/** The files and problems from a successful reply to listing or saving. */
export function appState(reply: Reply): AppState | undefined {
  const fields = record(reply.body);
  if (reply.status !== 200 || !Array.isArray(fields.files)) return undefined;
  return { files: fields.files.filter(isFile), problems: strings(fields.problems) };
}

export function filePath(path: string): string {
  return `/v1/dev/app/files/${path.split('/').map(encodeURIComponent).join('/')}`;
}

export function fileText(reply: Reply): string | undefined {
  const { text } = record(reply.body);
  return reply.status === 200 && typeof text === 'string' ? text : undefined;
}

export type BuildResult =
  | { kind: 'built'; digest: string; reloaded: boolean; restartFor: string[] }
  | { kind: 'failed'; problems: string[] };

/** What the reply to a build means. */
export function buildResult(reply: Reply): BuildResult {
  const fields = record(reply.body);
  if (reply.status === 200 && typeof fields.release_digest === 'string') {
    return {
      kind: 'built',
      digest: fields.release_digest,
      reloaded: fields.reloaded === true,
      restartFor: strings(fields.restart_for),
    };
  }
  const problems = strings(fields.problems);
  return {
    kind: 'failed',
    problems: problems.length > 0 ? problems : [`The service answered ${reply.status}.`],
  };
}

/** A tool a server offers now, and where it stands against the manifest and the lock. */
export interface OfferedTool {
  server: string;
  name: string;
  description: string;
  input_schema: unknown;
  digest: string;
  /**
   * `approved`: enabled and the lock approves this description. `changed`: enabled, but the lock
   * approves a different one. `unapproved`: enabled with no lock entry. `available`: offered but
   * not enabled.
   */
  state: 'approved' | 'changed' | 'unapproved' | 'available';
}

export interface ToolReport {
  tools: OfferedTool[];
  /** Tools the manifest enables that their server does not offer. */
  missing: { server: string; name: string }[];
  problems: string[];
}

function isTool(value: unknown): value is OfferedTool {
  const fields = record(value);
  return typeof fields.name === 'string' && typeof fields.state === 'string';
}

/** The tool report from a reply. A manifest that does not load comes back as problems only. */
export function toolReport(reply: Reply): ToolReport | undefined {
  const fields = record(reply.body);
  if (reply.status === 422) return { tools: [], missing: [], problems: strings(fields.problems) };
  if (reply.status !== 200 || !Array.isArray(fields.tools)) return undefined;
  const missing = Array.isArray(fields.missing) ? fields.missing : [];
  return {
    tools: fields.tools.filter(isTool),
    missing: missing.flatMap((item) => {
      const { server, name } = record(item);
      return typeof server === 'string' && typeof name === 'string' ? [{ server, name }] : [];
    }),
    problems: strings(fields.problems),
  };
}

/** Whether a build must approve descriptions before it can succeed. */
export function needsApproval(report: ToolReport): boolean {
  return report.tools.some((tool) => tool.state === 'changed' || tool.state === 'unapproved');
}

/** A recorded decision whose outcome the files on disk would change. */
export interface ReplayChange {
  decision_id: string;
  tool: string;
  intent: string;
  recorded: string;
  candidate: string;
  candidate_reason_code: string;
  candidate_policy_ids: string[];
}

export type ReplayResult =
  | {
      kind: 'replayed';
      total: number;
      unchanged: number;
      newlyDenied: number;
      newlyAllowed: number;
      /** Whether the files compile to the policy already in force. */
      samePolicy: boolean;
      changes: ReplayChange[];
    }
  | { kind: 'failed'; problems: string[] };

/** What the reply to a replay means. */
export function replayResult(reply: Reply): ReplayResult {
  const fields = record(reply.body);
  if (reply.status === 200 && typeof fields.total === 'number' && Array.isArray(fields.changes)) {
    return {
      kind: 'replayed',
      total: fields.total,
      unchanged: typeof fields.unchanged === 'number' ? fields.unchanged : 0,
      newlyDenied: typeof fields.newly_denied === 'number' ? fields.newly_denied : 0,
      newlyAllowed: typeof fields.newly_allowed === 'number' ? fields.newly_allowed : 0,
      samePolicy: fields.candidate_digest === fields.running_digest,
      changes: fields.changes.filter(
        (item): item is ReplayChange => typeof record(item).decision_id === 'string',
      ),
    };
  }
  const problems = strings(fields.problems);
  return {
    kind: 'failed',
    problems: problems.length > 0 ? problems : [`The service answered ${reply.status}.`],
  };
}

/** One of the app's eval cases, from the file the manifest names with `evals`. */
export interface EvalCase {
  id: string;
  agent: string;
  skill: string | null;
  intent: string;
  prompt: string;
}

/** How one case did across its runs. */
export interface EvalCaseResult {
  agent: string;
  case: string;
  passes: number;
  runs: number;
  /** The grader's reasons, across the runs that failed. */
  failures: string[];
}

export interface EvalJob {
  state: 'running' | 'completed' | 'failed' | 'cancelled';
  /** Agent runs the job makes, and how many have finished. */
  total: number;
  done: number;
  repeat: number;
  startedAt: string;
  results: EvalCaseResult[];
  error: string | null;
  /** The skill the job measures, when it measures one. */
  skill: string | null;
  /** Set once a job that measures a skill completes. */
  measured: SkillMeasured | null;
}

/** How a skill did: its cases run with it, and the same cases run without it. */
export interface SkillMeasured {
  /** Pairs of runs, one with the skill and one without, and which did better. */
  trials: number;
  wins: number;
  losses: number;
  ties: number;
  /** Wins plus half the ties, over the pairs. */
  winRate: number;
  toolCallsWith: number;
  toolCallsWithout: number;
  cases: number;
  /** Share of runs with the skill that passed. */
  passRate: number;
  /** The digest of the skill that was measured. */
  skillDigest: string;
  /** Why the evidence is below the bar for a tier above `domain`. */
  shortfalls: string[];
}

function count(value: unknown): number {
  return typeof value === 'number' ? value : 0;
}

function measured(fields: Record<string, unknown>): SkillMeasured | null {
  const ablation = record(fields.ablation);
  const evidence = record(fields.evidence);
  if (typeof ablation.win_rate !== 'number' || typeof evidence.skill_digest !== 'string') {
    return null;
  }
  return {
    trials: count(ablation.trials),
    wins: count(ablation.wins),
    losses: count(ablation.losses),
    ties: count(ablation.ties),
    winRate: ablation.win_rate,
    toolCallsWith: count(ablation.tool_calls_with),
    toolCallsWithout: count(ablation.tool_calls_without),
    cases: count(evidence.cases),
    passRate: count(evidence.pass_rate),
    skillDigest: evidence.skill_digest,
    shortfalls: strings(fields.shortfalls),
  };
}

export interface EvalState {
  cases: EvalCase[];
  /** Why the build in force can't run the cases. */
  problems: string[];
  job: EvalJob | null;
  /** The cases file the manifest names, or null when it names none. */
  file: string | null;
}

const JOB_STATES = ['running', 'completed', 'failed', 'cancelled'];

/** An eval job from the service, with one result per case that has finished. */
export function evalJob(value: unknown): EvalJob | null {
  const fields = record(value);
  if (typeof fields.state !== 'string' || !JOB_STATES.includes(fields.state)) return null;
  const results: EvalCaseResult[] = [];
  for (const row of Array.isArray(fields.results) ? fields.results : []) {
    const item = record(row);
    if (typeof item.case !== 'string' || typeof item.agent !== 'string') continue;
    results.push({
      agent: item.agent,
      case: item.case,
      passes: typeof item.passes === 'number' ? item.passes : 0,
      runs: typeof item.runs === 'number' ? item.runs : 0,
      failures: strings(item.failures),
    });
  }
  return {
    state: fields.state as EvalJob['state'],
    total: typeof fields.total === 'number' ? fields.total : 0,
    done: typeof fields.done === 'number' ? fields.done : 0,
    repeat: typeof fields.repeat === 'number' ? fields.repeat : 1,
    startedAt: typeof fields.started_at === 'string' ? fields.started_at : '',
    results,
    error: typeof fields.error === 'string' ? fields.error : null,
    skill: typeof fields.skill === 'string' ? fields.skill : null,
    measured: measured(fields),
  };
}

/** The cases and the job from a successful reply to listing the evals. */
export function evalState(reply: Reply): EvalState | undefined {
  const fields = record(reply.body);
  if (reply.status !== 200 || !Array.isArray(fields.cases)) return undefined;
  const cases: EvalCase[] = [];
  for (const value of fields.cases) {
    const item = record(value);
    if (typeof item.id !== 'string' || typeof item.agent !== 'string') continue;
    cases.push({
      id: item.id,
      agent: item.agent,
      skill: typeof item.skill === 'string' ? item.skill : null,
      intent: typeof item.intent === 'string' ? item.intent : '',
      prompt: typeof item.prompt === 'string' ? item.prompt : '',
    });
  }
  return {
    cases,
    problems: strings(fields.problems),
    job: evalJob(fields.job),
    file: typeof fields.file === 'string' ? fields.file : null,
  };
}

/** Where saved evidence went, and whether the manifest names that file. */
export function savedEvidence(reply: Reply): { path: string; inManifest: boolean } | undefined {
  const fields = record(reply.body);
  if (reply.status !== 200 || typeof fields.path !== 'string') return undefined;
  return { path: fields.path, inManifest: fields.in_manifest === true };
}

/** A new eval case, as the service takes it. Lists that are empty are left out. */
export function caseBody(fields: {
  id: string;
  agent: string;
  intent: string;
  prompt: string;
  skill: string;
  expectedTools: string;
  expectedDenied: string;
  answerContains: string;
}): Record<string, unknown> {
  const names = (text: string) => text.split(/[\s,]+/).filter((name) => name !== '');
  const lines = (text: string) =>
    text
      .split('\n')
      .map((line) => line.trim())
      .filter((line) => line !== '');
  const lists = {
    expected_tools: names(fields.expectedTools),
    expected_denied: names(fields.expectedDenied),
    answer_contains: lines(fields.answerContains),
  };
  return {
    id: fields.id.trim(),
    agent: fields.agent.trim(),
    intent: fields.intent.trim(),
    prompt: fields.prompt,
    ...(fields.skill.trim() === '' ? {} : { skill: fields.skill.trim() }),
    ...Object.fromEntries(Object.entries(lists).filter(([, list]) => list.length > 0)),
  };
}

/** Where a new case was written, with what the check reports afterwards. */
export function savedCase(reply: Reply): { path: string; problems: string[] } | undefined {
  const fields = record(reply.body);
  if (reply.status !== 200 || typeof fields.path !== 'string') return undefined;
  return { path: fields.path, problems: strings(fields.problems) };
}

/** Why a case was not written, in words for the page. */
export function caseRefusal(reply: Reply): string[] {
  const fields = record(reply.body);
  const problems = strings(fields.problems);
  if (problems.length > 0) return problems;
  if (fields.error === 'no_evals_file') {
    return ['The manifest names no cases file. Add `evals = "evals.toml"` to it on the App page.'];
  }
  if (fields.error === 'not_editable') return ["The cases file can't be written."];
  return [`The service answered ${reply.status}.`];
}

/** Why an eval job did not start, in words for the page. */
export function evalRefusal(reply: Reply): string[] {
  const fields = record(reply.body);
  const problems = strings(fields.problems);
  if (problems.length > 0) return problems;
  if (fields.error === 'evals_running') return ['An eval job is already running.'];
  if (fields.error === 'no_evidence') return ['There is no finished measurement to save.'];
  if (fields.error === 'not_editable' || fields.error === 'not_found') {
    return ["The evidence can't be written where the manifest names it."];
  }
  if (fields.error === 'model_not_configured') {
    return ['A model an agent uses has no entry under `[dev.models]` in the manifest.'];
  }
  return [`The service answered ${reply.status}.`];
}
