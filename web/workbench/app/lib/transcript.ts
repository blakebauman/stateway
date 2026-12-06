import type { Decision, RunEvent, Turn } from './runs.ts';

/** One thing shown in the conversation. Held in the page's memory only. */
export type Entry =
  | { kind: 'user'; text: string }
  | { kind: 'assistant'; text: string }
  | {
      kind: 'tool';
      callId: string;
      tool: string;
      arguments: unknown;
      /** Absent while the call waits for its decision, or for an approver. */
      decision?: Decision;
      executed?: boolean;
      isError?: boolean;
      result?: unknown;
    }
  | {
      kind: 'notice';
      tone: 'quiet' | 'bad';
      text: string;
      /** On the notice that opens a run: its agent and the intent it is held under. */
      agent?: string;
      intent?: string;
    };

/** The transcript after one more run event. */
export function applyEvent(entries: readonly Entry[], event: RunEvent): Entry[] {
  const last = entries.at(-1);
  switch (event.type) {
    case 'run_started':
      return [
        ...entries,
        {
          kind: 'notice',
          tone: 'quiet',
          text: `Intent: ${event.intent}`,
          agent: event.agent_id,
          intent: event.intent,
        },
      ];
    case 'text':
      return last?.kind === 'assistant'
        ? [...entries.slice(0, -1), { kind: 'assistant', text: last.text + event.text }]
        : [...entries, { kind: 'assistant', text: event.text }];
    case 'tool_call_proposed':
      return [
        ...entries,
        { kind: 'tool', callId: event.call_id, tool: event.tool, arguments: event.arguments },
      ];
    case 'tool_call':
      return entries.map((entry) =>
        entry.kind === 'tool' && entry.callId === event.call_id && entry.decision === undefined
          ? {
              ...entry,
              decision: event.decision,
              executed: event.executed,
              isError: event.is_error,
              result: event.result,
            }
          : entry,
      );
    case 'run_ended':
      if (event.end_reason === 'completed') return [...entries];
      return [
        ...entries,
        {
          kind: 'notice',
          tone: event.end_reason === 'cancelled' ? 'quiet' : 'bad',
          text: `Run ended: ${event.end_reason}${event.error ? ` (${event.error})` : ''}`,
        },
      ];
  }
}

/** The user and assistant text of earlier runs, which the next run is given as history. */
export function history(entries: readonly Entry[]): Turn[] {
  return entries.flatMap((entry): Turn[] =>
    entry.kind === 'user' || entry.kind === 'assistant'
      ? [{ role: entry.kind, content: entry.text }]
      : [],
  );
}

/** What the last run did, as the start of an eval case for the author to correct. */
export interface CaseDraft {
  prompt: string;
  agent: string;
  intent: string;
  /** Tools that ran, in order. */
  expectedTools: string[];
  /** Tools the policy stopped, in order. */
  expectedDenied: string[];
  /** The run had earlier turns as history. A case is one prompt, so it may go differently. */
  hadHistory: boolean;
}

// Loading a skill is how a run gets its instructions, not a step the grader counts.
const SKILL_TOOL = 'load_skill';

/** A draft case from the last run in the transcript, or null when no run has started. */
export function caseDraft(entries: readonly Entry[]): CaseDraft | null {
  const from = entries.findLastIndex((entry) => entry.kind === 'user');
  const asked = entries[from];
  if (asked?.kind !== 'user') return null;
  const run = entries.slice(from + 1);
  const opened = run.find((entry) => entry.kind === 'notice' && entry.intent !== undefined);
  if (opened?.kind !== 'notice' || opened.intent === undefined) return null;
  if (opened.agent === undefined) return null;
  const calls = run.flatMap((entry) =>
    entry.kind === 'tool' && entry.decision !== undefined ? [entry] : [],
  );
  return {
    prompt: asked.text,
    agent: opened.agent,
    intent: opened.intent,
    expectedTools: calls
      .filter((call) => call.executed === true && call.tool !== SKILL_TOOL)
      .map((call) => call.tool),
    expectedDenied: calls.filter((call) => call.executed !== true).map((call) => call.tool),
    hadHistory: from > 0,
  };
}
