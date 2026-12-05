import { Badge } from '@stateway/ui/badge';
import { Button } from '@stateway/ui/button';
import { CodeBlock, CodeBlockContent } from '@stateway/ui/code-block';
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from '@stateway/ui/empty';
import { Textarea } from '@stateway/ui/textarea';
import { useCallback, useEffect, useId, useMemo, useState } from 'react';
import { PageHeader, Unavailable, when } from '../components/page.tsx';
import { type PendingApproval, pendingApprovals, verdict } from '../lib/approvals.ts';
import { problem, Service } from '../lib/service.ts';
import { sessionToken } from '../lib/session.ts';

const POLL_MS = 5000;

/** Tool calls that wait for a person, for an approver to allow or deny with a reason. */
export default function Approvals() {
  const service = useMemo(() => new Service({ token: sessionToken() }), []);
  const [pending, setPending] = useState<PendingApproval[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const reply = await service.get('/v1/approvals');
      const found = pendingApprovals(reply);
      if (found === undefined) {
        setError(problem(reply, 'approver'));
        return false;
      }
      setError(null);
      setPending(found);
      return true;
    } catch {
      setError('The service could not be reached.');
      return true;
    }
  }, [service]);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    let stopped = false;
    const tick = async (first: boolean) => {
      // A tab in the background waits, except for its first load. A refusal won't change by
      // asking again; a lost connection might.
      const again = !first && document.hidden ? true : await load();
      if (!stopped && again) timer = setTimeout(() => void tick(false), POLL_MS);
    };
    void tick(true);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [load]);

  const remove = (id: string) =>
    setPending((now) => now?.filter((item) => item.decision_id !== id) ?? null);

  return (
    <section aria-label="Approvals" className="mx-auto w-full max-w-3xl overflow-y-auto">
      <PageHeader
        title="Approvals"
        description="Tool calls that policy sent to a person. Each one waits until it is decided or times out."
      />
      {error !== null ? (
        <Unavailable message={error} />
      ) : pending === null ? (
        <p className="text-muted-foreground text-sm">Loading…</p>
      ) : pending.length === 0 ? (
        <Empty className="rounded-2xl border border-border">
          <EmptyHeader>
            <EmptyTitle>Nothing is waiting</EmptyTitle>
            <EmptyDescription>
              A call appears here when policy escalates it. This page checks every few seconds.
            </EmptyDescription>
          </EmptyHeader>
        </Empty>
      ) : (
        <ul className="flex flex-col gap-4">
          {pending.map((item) => (
            <li key={item.decision_id}>
              <Request item={item} service={service} onDone={() => remove(item.decision_id)} />
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

function Request(props: { item: PendingApproval; service: Service; onDone: () => void }) {
  const { item, service, onDone } = props;
  const [reason, setReason] = useState('');
  const [sending, setSending] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const reasonId = useId();
  const inputs = Object.entries(item.inputs);

  async function decide(approved: boolean) {
    setSending(true);
    setMessage(null);
    try {
      const reply = await service.post(`/v1/approvals/${encodeURIComponent(item.decision_id)}`, {
        approved,
        reason: reason.trim(),
      });
      const result = verdict(reply);
      if (result.kind === 'refused') setMessage(result.message);
      else onDone();
    } catch {
      setMessage('The service could not be reached.');
    } finally {
      setSending(false);
    }
  }

  const ready = reason.trim() !== '' && !sending;
  return (
    <article className="flex flex-col gap-3 rounded-2xl border border-border p-4">
      <header className="flex flex-wrap items-center gap-2">
        <h2 className="font-medium font-mono text-sm">{item.tool}</h2>
        <Badge variant="outline">{item.agent_id}</Badge>
        <Badge variant="outline">{item.intent}</Badge>
        <span className="ml-auto text-muted-foreground text-xs">{when(item.created_at)}</span>
      </header>
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs">
        <dt className="text-muted-foreground">Why it needs you</dt>
        <dd>{item.reasons.join('; ') || 'Policy requires an approval.'}</dd>
        <dt className="text-muted-foreground">Acting for</dt>
        <dd className="font-mono wrap-anywhere">{item.on_behalf_of ?? 'no one'}</dd>
        <dt className="text-muted-foreground">Policy inputs</dt>
        <dd className="font-mono wrap-anywhere">
          {inputs.map(([name, value]) => `${name} = ${value}`).join(', ') || 'none'}
        </dd>
        <dt className="text-muted-foreground">Decision</dt>
        <dd className="font-mono wrap-anywhere">{item.decision_id}</dd>
      </dl>
      {item.arguments != null && (
        <CodeBlock size="sm">
          <CodeBlockContent wrap className="max-h-64">
            {JSON.stringify(item.arguments, null, 2)}
          </CodeBlockContent>
        </CodeBlock>
      )}
      <div className="flex flex-col gap-2">
        <label htmlFor={reasonId} className="text-muted-foreground text-xs">
          Reason, recorded with the decision
        </label>
        <Textarea
          id={reasonId}
          rows={2}
          maxLength={500}
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
      </div>
      {message !== null && (
        <p role="alert" className="text-destructive text-sm">
          {message}
        </p>
      )}
      <div className="flex gap-2">
        <Button size="sm" disabled={!ready} onClick={() => void decide(true)}>
          Approve
        </Button>
        <Button
          size="sm"
          variant="destructive"
          disabled={!ready}
          onClick={() => void decide(false)}
        >
          Deny
        </Button>
      </div>
    </article>
  );
}
