/** The service's hosted runs: `POST /v1/runs` and the `stateway.run.v1` event stream. */

export interface Decision {
  decision_id: string;
  outcome: string;
  reason_code: string;
  policy_ids: string[];
  message: string;
}

interface EventBase {
  run_id: string;
  sequence: number;
}

export type RunEvent =
  | (EventBase & { type: 'run_started'; agent_id: string; intent: string })
  | (EventBase & { type: 'text'; turn: number; text: string })
  | (EventBase & {
      type: 'tool_call_proposed';
      turn: number;
      call_id: string;
      tool: string;
      arguments: unknown;
    })
  | (EventBase & {
      type: 'tool_call';
      turn: number;
      call_id: string;
      tool: string;
      decision: Decision;
      executed: boolean;
      is_error: boolean;
      result: unknown;
    })
  | (EventBase & {
      type: 'run_ended';
      end_reason: string;
      turns: number;
      input_tokens: number;
      output_tokens: number;
      error: string | null;
    });

const KNOWN = new Set(['run_started', 'text', 'tool_call_proposed', 'tool_call', 'run_ended']);

export interface Turn {
  role: 'user' | 'assistant';
  content: string;
}

export interface RunRequest {
  agent: string;
  intent?: string;
  input: string;
  history: Turn[];
}

export interface IntentCandidate {
  intent: string;
  probability: number;
}

export type StartResult =
  | { kind: 'started'; runId: string; intent: string }
  /** The service's rules were not confident; the person picks and the run starts again. */
  | { kind: 'confirm_intent'; suggested: string | null; candidates: IntentCandidate[] }
  | { kind: 'refused'; status: number; error: string };

function record(value: unknown): Record<string, unknown> {
  return typeof value === 'object' && value !== null ? (value as Record<string, unknown>) : {};
}

/** What the service's reply to `POST /v1/runs` means. */
export function startResult(status: number, body: unknown): StartResult {
  const fields = record(body);
  if (status === 202 && typeof fields.run_id === 'string') {
    return { kind: 'started', runId: fields.run_id, intent: String(fields.intent ?? '') };
  }
  const error = typeof fields.error === 'string' ? fields.error : `http_${status}`;
  if (status === 409 && error === 'intent_unconfirmed') {
    const candidates = Array.isArray(fields.candidates) ? fields.candidates : [];
    return {
      kind: 'confirm_intent',
      suggested: typeof fields.suggested === 'string' ? fields.suggested : null,
      candidates: candidates.flatMap((item) => {
        const { intent, probability } = record(item);
        return typeof intent === 'string' && typeof probability === 'number'
          ? [{ intent, probability }]
          : [];
      }),
    };
  }
  return { kind: 'refused', status, error };
}

/**
 * The `data` of each server-sent event in `chunks`, in order. An event ends at a blank line;
 * one cut off by the end of the stream is dropped.
 */
export async function* sseData(chunks: AsyncIterable<string>): AsyncGenerator<string> {
  let pending = '';
  let data: string[] = [];
  for await (const chunk of chunks) {
    pending += chunk;
    for (;;) {
      const end = pending.search(/\r\n|\n|\r/);
      if (end === -1) break;
      // A lone \r at the end may be the first half of \r\n; wait for more.
      if (pending[end] === '\r' && end === pending.length - 1) break;
      const line = pending.slice(0, end);
      pending = pending.slice(end + (pending.startsWith('\r\n', end) ? 2 : 1));
      if (line === '') {
        if (data.length > 0) yield data.join('\n');
        data = [];
      } else if (line.startsWith('data:')) {
        data.push(line.slice(line[5] === ' ' ? 6 : 5));
      }
    }
  }
}

/** A run event from one event's data, or undefined for a type this page does not know. */
export function runEvent(data: string): RunEvent | undefined {
  const fields = record(JSON.parse(data));
  if (typeof fields.type !== 'string' || !KNOWN.has(fields.type)) return undefined;
  if (typeof fields.sequence !== 'number') return undefined;
  return fields as unknown as RunEvent;
}

async function* decoded(body: ReadableStream<Uint8Array>): AsyncGenerator<string> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) return;
      yield decoder.decode(value, { stream: true });
    }
  } finally {
    reader.releaseLock();
  }
}

/** Calls the service with the caller's token, when the page holds one. */
export class RunsClient {
  readonly #token: string | undefined;
  readonly #fetch: typeof fetch;

  constructor(options: { token?: string | undefined; fetch?: typeof fetch } = {}) {
    this.#token = options.token;
    this.#fetch = options.fetch ?? ((input, init) => fetch(input, init));
  }

  #headers(extra: Record<string, string> = {}): Record<string, string> {
    return this.#token === undefined ? extra : { ...extra, authorization: `Bearer ${this.#token}` };
  }

  async start(request: RunRequest): Promise<StartResult> {
    const response = await this.#fetch('/v1/runs', {
      method: 'POST',
      headers: this.#headers({ 'content-type': 'application/json' }),
      body: JSON.stringify(request),
    });
    const body: unknown = await response.json().catch(() => ({}));
    return startResult(response.status, body);
  }

  /** The run's events after sequence `after`, until the run ends or `signal` aborts. */
  async *events(runId: string, after: number, signal: AbortSignal): AsyncGenerator<RunEvent> {
    const response = await this.#fetch(`/v1/runs/${encodeURIComponent(runId)}/events`, {
      headers: this.#headers(after > 0 ? { 'last-event-id': String(after) } : {}),
      signal,
    });
    if (!response.ok || response.body === null) {
      throw new Error(`The event stream answered ${response.status}`);
    }
    for await (const data of sseData(decoded(response.body))) {
      const event = runEvent(data);
      if (event !== undefined) yield event;
    }
  }

  async cancel(runId: string): Promise<void> {
    await this.#fetch(`/v1/runs/${encodeURIComponent(runId)}/cancel`, {
      method: 'POST',
      headers: this.#headers(),
    });
  }
}
