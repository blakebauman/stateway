import { readFileSync } from 'node:fs';
import { expect, test } from 'vitest';
import { pendingApprovals, verdict } from '../app/lib/approvals.ts';
import {
  decisionsPage,
  decisionsPath,
  describeEvent,
  release,
  runSummaries,
  traceEvents,
} from '../app/lib/audit.ts';
import {
  appState,
  buildResult,
  caseBody,
  caseRefusal,
  evalRefusal,
  evalState,
  filePath,
  fileText,
  needsApproval,
  replayResult,
  savedCase,
  savedEvidence,
  toolReport,
} from '../app/lib/authoring.ts';
import { RunsClient, runEvent, sseData, startResult } from '../app/lib/runs.ts';
import { problem, Service } from '../app/lib/service.ts';
import { tokenFromFragment } from '../app/lib/session.ts';
import { applyEvent, caseDraft, type Entry, history } from '../app/lib/transcript.ts';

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

test('service calls carry the token and read the reply as JSON', async () => {
  const seen: { url: string; method: string | undefined; headers: unknown; body: unknown }[] = [];
  const service = new Service({
    token: 'secret',
    fetch: async (input, init) => {
      seen.push({
        url: String(input),
        method: init?.method,
        headers: init?.headers,
        body: init?.body,
      });
      return seen.length === 1 ? Response.json({ pending: [] }) : new Response('', { status: 502 });
    },
  });
  expect(await service.get('/v1/approvals')).toEqual({ status: 200, body: { pending: [] } });
  expect(await service.post('/v1/approvals/d1', { approved: true, reason: 'ok' })).toEqual({
    status: 502,
    body: {},
  });
  expect(seen).toEqual([
    {
      url: '/v1/approvals',
      method: undefined,
      headers: { authorization: 'Bearer secret' },
      body: undefined,
    },
    {
      url: '/v1/approvals/d1',
      method: 'POST',
      headers: { 'content-type': 'application/json', authorization: 'Bearer secret' },
      body: '{"approved":true,"reason":"ok"}',
    },
  ]);
});

test('a page of decisions keeps well-formed records and where to continue', () => {
  const item = {
    sequence: 4,
    ts: '2026-12-05T10:00:00Z',
    request: { tool: 'read_doc' },
    decision: { decision_id: 'd4' },
  };
  expect(
    decisionsPage({ status: 200, body: { decisions: [item, { sequence: 'x' }], before: 4 } }),
  ).toEqual({ decisions: [item], before: 4 });
  expect(decisionsPage({ status: 200, body: { decisions: [], before: null } })).toEqual({
    decisions: [],
    before: null,
  });
  expect(decisionsPage({ status: 403, body: { error: 'forbidden' } })).toBeUndefined();
  expect(decisionsPath(50, null)).toBe('/v1/audit/decisions?limit=50');
  expect(decisionsPath(50, 12)).toBe('/v1/audit/decisions?limit=50&before=12');
  expect(release({ status: 200, body: { agents: [] } })).toBeUndefined();
  // A service from before knowledge sources lists none.
  const loaded = { policy_bundle: { digest: 'sha256:a' }, agents: [], tools: [] };
  expect(release({ status: 200, body: loaded })?.knowledge).toEqual([]);
  const source = { source: 'handbook', tool: 'search_handbook', server: 'handbook' };
  expect(release({ status: 200, body: { ...loaded, knowledge: [source] } })?.knowledge).toEqual([
    source,
  ]);
});

test('refusals say which role a page needs', () => {
  expect(problem({ status: 403, body: { error: 'forbidden' } }, 'viewer')).toContain('viewer role');
  expect(problem({ status: 503, body: { error: 'audit_unavailable' } }, 'viewer')).toBe(
    'The service answered audit_unavailable.',
  );
});

test('deciding an approval reads the reply by status and error code', () => {
  const pending = { decision_id: 'd1', tool: 'write_doc' };
  expect(pendingApprovals({ status: 200, body: { pending: [pending, {}] } })).toEqual([pending]);
  expect(pendingApprovals({ status: 404, body: {} })).toBeUndefined();
  expect(verdict({ status: 200, body: {} })).toEqual({ kind: 'decided' });
  expect(verdict({ status: 409, body: { error: 'not_pending' } })).toEqual({ kind: 'gone' });
  expect(verdict({ status: 403, body: { error: 'self_approval' } }).kind).toBe('refused');
});

test('authoring replies are read into files, problems and build results', () => {
  const file = { path: 'skills/answer/SKILL.md', kind: 'skill', editable: true };
  expect(appState({ status: 200, body: { files: [file, 7], problems: ['bad', 3] } })).toEqual({
    files: [file],
    problems: ['bad'],
  });
  expect(appState({ status: 404, body: { error: 'not_found' } })).toBeUndefined();
  expect(filePath('skills/my skill/SKILL.md')).toBe('/v1/dev/app/files/skills/my%20skill/SKILL.md');
  expect(fileText({ status: 200, body: { path: 'a', text: '' } })).toBe('');
  expect(fileText({ status: 404, body: {} })).toBeUndefined();
  expect(
    buildResult({
      status: 200,
      body: { release_digest: 'sha256:1', reloaded: true, restart_for: ['models'] },
    }),
  ).toEqual({ kind: 'built', digest: 'sha256:1', reloaded: true, restartFor: ['models'] });
  expect(buildResult({ status: 422, body: { error: 'build_failed', problems: ['no'] } })).toEqual({
    kind: 'failed',
    problems: ['no'],
  });
  expect(buildResult({ status: 500, body: {} })).toEqual({
    kind: 'failed',
    problems: ['The service answered 500.'],
  });
});

test('run summaries and trace events are read and described', () => {
  const run = { run_id: 'r1', last_event_at: '2026-12-05T10:00:00Z' };
  expect(runSummaries({ status: 200, body: { runs: [run, {}] } })).toEqual([run]);
  expect(runSummaries({ status: 404, body: { error: 'traces_not_configured' } })).toBeUndefined();
  const call = {
    type: 'tool_call',
    ts: '2026-12-05T10:00:00Z',
    tool: 'write_doc',
    outcome: 'deny',
    reason_code: 'forbidden',
    executed: false,
    is_error: true,
    duration_ms: 0,
  };
  expect(traceEvents({ status: 200, body: { events: [call, { type: 1 }] } })).toEqual([call]);
  expect(describeEvent(call)).toBe('write_doc: deny (forbidden), not run, error');
  expect(describeEvent({ type: 'run_ended', ts: '', reason: 'completed', turns: 2 })).toBe(
    'Run ended: completed after 2 turns',
  );
});

test('the tool report says when descriptions wait for approval', () => {
  const tool = { server: 'docs', name: 'read_doc', description: 'Read.', state: 'changed' };
  const report = toolReport({
    status: 200,
    body: { tools: [tool, {}], missing: [{ server: 'docs', name: 'write_doc' }, 3], problems: [] },
  });
  expect(report).toEqual({
    tools: [tool],
    missing: [{ server: 'docs', name: 'write_doc' }],
    problems: [],
  });
  expect(report !== undefined && needsApproval(report)).toBe(true);
  expect(needsApproval({ tools: [], missing: [], problems: [] })).toBe(false);
  expect(toolReport({ status: 422, body: { problems: ['stateway.toml: bad'] } })).toEqual({
    tools: [],
    missing: [],
    problems: ['stateway.toml: bad'],
  });
  expect(toolReport({ status: 403, body: {} })).toBeUndefined();
});

test('a replay reply becomes counts and the decisions that would change', () => {
  const change = { decision_id: 'd1', tool: 'read_doc', recorded: 'allow', candidate: 'deny' };
  expect(
    replayResult({
      status: 200,
      body: {
        total: 2,
        unchanged: 1,
        newly_denied: 1,
        newly_allowed: 0,
        candidate_digest: 'sha256:a',
        running_digest: 'sha256:b',
        changes: [change, {}],
      },
    }),
  ).toEqual({
    kind: 'replayed',
    total: 2,
    unchanged: 1,
    newlyDenied: 1,
    newlyAllowed: 0,
    samePolicy: false,
    changes: [change],
  });
  expect(replayResult({ status: 422, body: { problems: ['registry.toml: bad'] } })).toEqual({
    kind: 'failed',
    problems: ['registry.toml: bad'],
  });
});

test('an evals reply becomes the cases and a result for each finished case', () => {
  const state = evalState({
    status: 200,
    body: {
      cases: [{ id: 'a', agent: 'docs', skill: null, intent: 'answer', prompt: 'What?' }, {}],
      problems: [],
      job: {
        state: 'completed',
        total: 2,
        done: 2,
        repeat: 2,
        started_at: '2026-12-05T00:00:00Z',
        error: null,
        results: [{ agent: 'docs', case: 'a', passes: 1, runs: 2, failures: ['x'] }, {}],
      },
    },
  });
  expect(state?.cases).toEqual([
    { id: 'a', agent: 'docs', skill: null, intent: 'answer', prompt: 'What?' },
  ]);
  expect(state?.job?.results).toEqual([
    { agent: 'docs', case: 'a', passes: 1, runs: 2, failures: ['x'] },
  ]);
  expect(evalState({ status: 200, body: { cases: [], job: { state: 'odd' } } })?.job).toBeNull();
  expect(evalState({ status: 404, body: {} })).toBeUndefined();
  expect(evalRefusal({ status: 409, body: { error: 'evals_running' } })).toEqual([
    'An eval job is already running.',
  ]);
  expect(evalRefusal({ status: 422, body: { problems: ['p'] } })).toEqual(['p']);

  // A job that measured a skill carries the comparison, the evidence and what it lacks.
  const job = {
    state: 'completed',
    skill: 'answer',
    ablation: { trials: 2, wins: 1, losses: 0, ties: 1, win_rate: 0.75, tool_calls_with: 2 },
    evidence: { cases: 1, pass_rate: 1, skill_digest: 'sha256:a' },
    shortfalls: ['eval suite has 1 cases; needs 3'],
  };
  const measured = evalState({ status: 200, body: { cases: [], job } })?.job;
  expect(measured?.skill).toBe('answer');
  expect(measured?.measured).toMatchObject({
    wins: 1,
    ties: 1,
    winRate: 0.75,
    toolCallsWith: 2,
    toolCallsWithout: 0,
    passRate: 1,
    skillDigest: 'sha256:a',
    shortfalls: ['eval suite has 1 cases; needs 3'],
  });
  expect(state?.job?.measured).toBeNull();
  expect(savedEvidence({ status: 200, body: { path: 'evidence/a.json' } })).toEqual({
    path: 'evidence/a.json',
    inManifest: false,
  });
  expect(savedEvidence({ status: 409, body: { error: 'no_evidence' } })).toBeUndefined();
  expect(evalRefusal({ status: 409, body: { error: 'no_evidence' } })).toEqual([
    'There is no finished measurement to save.',
  ]);
});

test('the last run becomes the start of an eval case', () => {
  const decision = {
    decision_id: 'd',
    outcome: 'allow',
    reason_code: 'r',
    policy_ids: [],
    message: '',
  };
  const call = (tool: string, executed: boolean): Entry => ({
    kind: 'tool',
    callId: tool,
    tool,
    arguments: null,
    decision,
    executed,
  });
  const opened: Entry = {
    kind: 'notice',
    tone: 'quiet',
    text: 'Intent: answer',
    agent: 'docs',
    intent: 'answer',
  };
  expect(caseDraft([])).toBeNull();
  // A message the service refused started no run.
  expect(caseDraft([{ kind: 'user', text: 'hi' }])).toBeNull();
  const entries: Entry[] = [
    { kind: 'user', text: 'first' },
    opened,
    call('write_doc', true),
    { kind: 'assistant', text: 'done' },
    { kind: 'user', text: 'What does a say?' },
    opened,
    call('load_skill', true),
    call('read_doc', true),
    call('write_doc', false),
    { kind: 'tool', callId: 'x', tool: 'pending', arguments: null },
    { kind: 'assistant', text: 'It says text.' },
    { kind: 'notice', tone: 'quiet', text: 'Saved.' },
  ];
  expect(caseDraft(entries)).toEqual({
    prompt: 'What does a say?',
    agent: 'docs',
    intent: 'answer',
    expectedTools: ['read_doc'],
    expectedDenied: ['write_doc'],
    hadHistory: true,
  });
  expect(caseDraft(entries.slice(0, 3))?.hadHistory).toBe(false);

  const fields = {
    id: ' reads-a ',
    agent: 'docs',
    intent: 'answer',
    prompt: 'What does a say?',
    skill: '',
    expectedTools: 'read_doc, list_docs',
    expectedDenied: '',
    answerContains: ' text \n\nMonday at 10\n',
  };
  expect(caseBody(fields)).toEqual({
    id: 'reads-a',
    agent: 'docs',
    intent: 'answer',
    prompt: 'What does a say?',
    expected_tools: ['read_doc', 'list_docs'],
    answer_contains: ['text', 'Monday at 10'],
  });
  expect(caseBody({ ...fields, skill: 'answer' }).skill).toBe('answer');
  expect(savedCase({ status: 200, body: { path: 'e.toml', problems: [] } })).toEqual({
    path: 'e.toml',
    problems: [],
  });
  expect(savedCase({ status: 422, body: { problems: ['p'] } })).toBeUndefined();
  expect(caseRefusal({ status: 422, body: { problems: ['p'] } })).toEqual(['p']);
  expect(caseRefusal({ status: 409, body: { error: 'no_evals_file' } })[0]).toContain('evals =');
});
