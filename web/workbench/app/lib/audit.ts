/** The service's audit routes, read by viewers: `/v1/audit/decisions` and `/v1/audit/release`. */
import { type Reply, record } from './service.ts';

/** One `stateway.decision.v1` record, as the decision log holds it. */
export interface DecisionRecord {
  sequence: number;
  ts: string;
  request: {
    agent_id: string;
    tool: string;
    intent: string;
    inputs: Record<string, string | number>;
    on_behalf_of: string | null;
    run_id: string;
    call_id: string;
  };
  decision: {
    decision_id: string;
    outcome: string;
    reason_code: string;
    reasons: string[];
    policy_ids: string[];
    bundle_version: string;
    bundle_digest: string;
    mode: string;
  };
  final_outcome: 'allow' | 'deny';
  approval: { approved: boolean; approver: string; reason: string; decided_at: string } | null;
  hash: string;
}

export interface DecisionsPage {
  decisions: DecisionRecord[];
  /** Pass as `before` to read older records; null when the local log has no more. */
  before: number | null;
}

function isDecision(value: unknown): value is DecisionRecord {
  const fields = record(value);
  return (
    typeof fields.sequence === 'number' &&
    typeof fields.ts === 'string' &&
    typeof record(fields.request).tool === 'string' &&
    typeof record(fields.decision).decision_id === 'string'
  );
}

/** A page of decisions from a successful reply, or undefined when the reply is not one. */
export function decisionsPage(reply: Reply): DecisionsPage | undefined {
  const fields = record(reply.body);
  if (reply.status !== 200 || !Array.isArray(fields.decisions)) return undefined;
  return {
    decisions: fields.decisions.filter(isDecision),
    before: typeof fields.before === 'number' ? fields.before : null,
  };
}

export function decisionsPath(limit: number, before: number | null): string {
  const query = new URLSearchParams({ limit: String(limit) });
  if (before !== null) query.set('before', String(before));
  return `/v1/audit/decisions?${query}`;
}

export interface Release {
  tenant_id: string;
  policy_bundle: { version: string; digest: string };
  skills: { digest: string } | null;
  agents: {
    agent_id: string;
    version: string;
    owner: string;
    risk_tier: string;
    model: string;
    skills: string[];
    intents: { name: string; description: string; actions: string[] }[];
    revoked: boolean;
  }[];
  tools: { name: string; server: string; usable: boolean; revoked: boolean }[];
  /** The app's knowledge sources: the tool that searches each, and whether its server is told
   * who each search is for. */
  knowledge: {
    source: string;
    tool: string;
    server: string;
    passes_user: boolean;
    usable: boolean;
  }[];
}

/** What the service has loaded, from a successful reply. */
export function release(reply: Reply): Release | undefined {
  const fields = record(reply.body);
  const ok =
    reply.status === 200 &&
    typeof record(fields.policy_bundle).digest === 'string' &&
    Array.isArray(fields.agents) &&
    Array.isArray(fields.tools);
  if (!ok) return undefined;
  // A service from before knowledge sources sends none.
  const knowledge = Array.isArray(fields.knowledge) ? fields.knowledge : [];
  return { ...(fields as unknown as Release), knowledge };
}

/** What the traces say about one run. Traces hold no prompts or tool content. */
export interface RunSummary {
  run_id: string;
  first_event_at: string;
  last_event_at: string;
  agent_id: string | null;
  intent: string | null;
  model: string | null;
  model_calls: number;
  tool_calls: number;
  denied: number;
  escalated: number;
  tool_errors: number;
  input_tokens: number;
  output_tokens: number;
  end_reason: string | null;
}

function isRun(value: unknown): value is RunSummary {
  const fields = record(value);
  return typeof fields.run_id === 'string' && typeof fields.last_event_at === 'string';
}

export function runSummaries(reply: Reply): RunSummary[] | undefined {
  const { runs } = record(reply.body);
  if (reply.status !== 200 || !Array.isArray(runs)) return undefined;
  return runs.filter(isRun);
}

/** One `stateway.trace.v1` event, with the fields this page shows. */
export interface TraceEvent {
  type: string;
  ts: string;
  turn?: number;
  tool?: string;
  outcome?: string;
  reason_code?: string;
  decision_id?: string;
  executed?: boolean;
  is_error?: boolean;
  duration_ms?: number;
  model?: string;
  input_tokens?: number;
  output_tokens?: number;
  finish_reason?: string;
  skill?: string;
  intent?: string | null;
  probability?: number;
  reason?: string;
  turns?: number;
}

export function traceEvents(reply: Reply): TraceEvent[] | undefined {
  const { events } = record(reply.body);
  if (reply.status !== 200 || !Array.isArray(events)) return undefined;
  return events.filter(
    (event): event is TraceEvent =>
      typeof record(event).type === 'string' && typeof record(event).ts === 'string',
  );
}

/** One line saying what a trace event records. */
export function describeEvent(event: TraceEvent): string {
  switch (event.type) {
    case 'run_started':
      return `Run started under intent ${event.intent ?? 'unknown'}`;
    case 'intent_selected':
      return `Intent ${event.outcome}: ${event.intent ?? 'none'} at ${Math.round((event.probability ?? 0) * 100)}%`;
    case 'model_call':
      return `Model call, turn ${event.turn}: ${event.input_tokens} in, ${event.output_tokens} out, ${event.duration_ms} ms, ${event.finish_reason}`;
    case 'skill_loaded':
      return `Skill loaded: ${event.skill}`;
    case 'tool_call':
      return `${event.tool}: ${event.outcome} (${event.reason_code})${event.executed ? `, ran in ${event.duration_ms} ms` : ', not run'}${event.is_error ? ', error' : ''}`;
    case 'run_ended':
      return `Run ended: ${event.reason} after ${event.turns} turns`;
    default:
      return event.type;
  }
}
