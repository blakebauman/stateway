/** The approver routes: `GET /v1/approvals` and `POST /v1/approvals/{decision_id}`. */
import { errorCode, type Reply, record } from './service.ts';

/** A tool call that waits for a person. `arguments` is absent when the service holds none. */
export interface PendingApproval {
  decision_id: string;
  created_at: string;
  agent_id: string;
  tool: string;
  intent: string;
  reasons: string[];
  inputs: Record<string, string | number>;
  on_behalf_of: string | null;
  arguments: Record<string, unknown> | null;
}

function isPending(value: unknown): value is PendingApproval {
  const fields = record(value);
  return typeof fields.decision_id === 'string' && typeof fields.tool === 'string';
}

export function pendingApprovals(reply: Reply): PendingApproval[] | undefined {
  const { pending } = record(reply.body);
  if (reply.status !== 200 || !Array.isArray(pending)) return undefined;
  return pending.filter(isPending);
}

export type Verdict =
  | { kind: 'decided' }
  /** Someone else decided it, or it timed out. */
  | { kind: 'gone' }
  | { kind: 'refused'; message: string };

/** What the reply to deciding an approval means. */
export function verdict(reply: Reply): Verdict {
  if (reply.status === 200) return { kind: 'decided' };
  if (reply.status === 409) return { kind: 'gone' };
  const code = errorCode(reply);
  if (code === 'self_approval') {
    return {
      kind: 'refused',
      message: 'The agent acts for you on this call, so a second person has to decide it.',
    };
  }
  if (code === 'invalid_request') return { kind: 'refused', message: 'Give a reason.' };
  return { kind: 'refused', message: `The service answered ${code}.` };
}
