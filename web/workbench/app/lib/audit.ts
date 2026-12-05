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
}

/** What the service has loaded, from a successful reply. */
export function release(reply: Reply): Release | undefined {
  const fields = record(reply.body);
  const ok =
    reply.status === 200 &&
    typeof record(fields.policy_bundle).digest === 'string' &&
    Array.isArray(fields.agents) &&
    Array.isArray(fields.tools);
  return ok ? (fields as unknown as Release) : undefined;
}
