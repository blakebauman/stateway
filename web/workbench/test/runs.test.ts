import { readFileSync } from 'node:fs';
import { expect, test } from 'vitest';
import { RunsClient, runEvent, sseData, startResult } from '../app/lib/runs.ts';
import { tokenFromFragment } from '../app/lib/session.ts';
import { applyEvent, type Entry, history } from '../app/lib/transcript.ts';

async function* chunks(...parts: string[]): AsyncGenerator<string> {
  yield* parts;
}

async function collect<T>(source: AsyncIterable<T>): Promise<T[]> {
  const out: T[] = [];
  for await (const item of source) out.push(item);
  return out;
}

/** The runtime package's golden events, so this reader is checked against what it writes. */
const FIXTURE = readFileSync(
  new URL('../../../packages/runtime/tests/fixtures/run-events.jsonl', import.meta.url),
  'utf8',
)
  .split('\n')
  .filter((line) => line !== '');

test('events split across chunks and line endings are read whole', async () => {
  const data = await collect(
    sseData(
      chunks('id: 1\nevent: text\nda', 'ta: {"a":1}\n\nid: 2\r', '\ndata: x\r\ndata: y\r\n\r\n'),
    ),
  );
  expect(data).toEqual(['{"a":1}', 'x\ny']);
});

test('an event cut off by the end of the stream is dropped', async () => {
  expect(await collect(sseData(chunks('data: whole\n\ndata: half\n')))).toEqual(['whole']);
});

test('the golden run becomes a transcript with its decision', () => {
  let entries: Entry[] = [{ kind: 'user', text: 'How often does on-call rotate?' }];
  for (const line of FIXTURE) {
    const event = runEvent(line);
    expect(event).toBeDefined();
    if (event !== undefined) entries = applyEvent(entries, event);
  }
  expect(entries.map((entry) => entry.kind)).toEqual(['user', 'notice', 'tool', 'assistant']);
  const tool = entries[2];
  expect(tool).toMatchObject({
    tool: 'read_doc',
    executed: true,
    decision: { outcome: 'allow', reason_code: 'permitted' },
  });
  expect(history(entries)).toEqual([
    { role: 'user', content: 'How often does on-call rotate?' },
    { role: 'assistant', content: 'It rotates weekly.' },
  ]);
});

test('text pieces join, and a run that fails says why', () => {
  const base = { run_id: 'r', turn: 1 };
  let entries = applyEvent([], { ...base, sequence: 1, type: 'text', text: 'It ' });
  entries = applyEvent(entries, { ...base, sequence: 2, type: 'text', text: 'rotates.' });
  entries = applyEvent(entries, {
    run_id: 'r',
    sequence: 3,
    type: 'run_ended',
    end_reason: 'timeout',
    turns: 1,
    input_tokens: 0,
    output_tokens: 0,
    error: null,
  });
  expect(entries).toEqual([
    { kind: 'assistant', text: 'It rotates.' },
    { kind: 'notice', tone: 'bad', text: 'Run ended: timeout' },
  ]);
});

test('event types this page does not know are skipped', () => {
  expect(runEvent('{"type":"later_addition","sequence":9}')).toBeUndefined();
});

test('the reply to starting a run is read by status and error code', () => {
  expect(startResult(202, { run_id: 'run_1', intent: 'answer' })).toEqual({
    kind: 'started',
    runId: 'run_1',
    intent: 'answer',
  });
  expect(
    startResult(409, {
      error: 'intent_unconfirmed',
      suggested: 'answer',
      candidates: [{ intent: 'answer', probability: 0.6 }, { intent: 7 }],
    }),
  ).toEqual({
    kind: 'confirm_intent',
    suggested: 'answer',
    candidates: [{ intent: 'answer', probability: 0.6 }],
  });
  expect(startResult(403, { error: 'agent_not_permitted' })).toEqual({
    kind: 'refused',
    status: 403,
    error: 'agent_not_permitted',
  });
  expect(startResult(502, 'bad gateway')).toEqual({
    kind: 'refused',
    status: 502,
    error: 'http_502',
  });
});

test('the client sends the token and resumes after the last event seen', async () => {
  const seen: { url: string; headers: Record<string, string> }[] = [];
  const client = new RunsClient({
    token: 'secret',
    fetch: async (input, init) => {
      seen.push({ url: String(input), headers: init?.headers as Record<string, string> });
      return new Response(`id: 5\ndata: ${FIXTURE[4]}\n\n`);
    },
  });
  const events = await collect(client.events('run 1', 4, new AbortController().signal));
  expect(events.map((event) => event.type)).toEqual(['run_ended']);
  expect(seen).toEqual([
    {
      url: '/v1/runs/run%201/events',
      headers: { 'last-event-id': '4', authorization: 'Bearer secret' },
    },
  ]);
});

test('the token is read from the link fragment', () => {
  expect(tokenFromFragment('#token=abc.def')).toBe('abc.def');
  expect(tokenFromFragment('')).toBeUndefined();
  expect(tokenFromFragment('#token=')).toBeUndefined();
});
