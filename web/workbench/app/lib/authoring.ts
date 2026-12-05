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
