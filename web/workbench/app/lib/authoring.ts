/** Authoring under `stateway dev`: the app's files, its check and its build (`/v1/dev/app`). */
import { type Reply, record } from './service.ts';

export interface AppFile {
  /** Relative to the app directory. */
  path: string;
  kind: 'manifest' | 'registry' | 'skill' | 'lock';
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
