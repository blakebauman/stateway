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
  | { kind: 'notice'; tone: 'quiet' | 'bad'; text: string };

/** The transcript after one more run event. */
export function applyEvent(entries: readonly Entry[], event: RunEvent): Entry[] {
  const last = entries.at(-1);
  switch (event.type) {
    case 'run_started':
      return [...entries, { kind: 'notice', tone: 'quiet', text: `Intent: ${event.intent}` }];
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
