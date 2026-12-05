import { Badge } from '@stateway/ui/badge';
import { Button } from '@stateway/ui/button';
import { Table, TableBody, TableEmpty, TableHead, Td, Th, Tr } from '@stateway/ui/table';
import { Fragment, useCallback, useEffect, useMemo, useState } from 'react';
import { PageHeader, Unavailable, when } from '../components/page.tsx';
import { type DecisionRecord, decisionsPage, decisionsPath } from '../lib/audit.ts';
import { problem, Service } from '../lib/service.ts';
import { sessionToken } from '../lib/session.ts';

const PAGE = 50;

/**
 * Recent decisions from the service's local log, newest first. The records stay in this
 * component's state only.
 */
export default function Decisions() {
  const service = useMemo(() => new Service({ token: sessionToken() }), []);
  const [records, setRecords] = useState<DecisionRecord[]>([]);
  const [before, setBefore] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [open, setOpen] = useState<number | null>(null);

  const load = useCallback(
    async (from: number | null) => {
      setLoading(true);
      try {
        const reply = await service.get(decisionsPath(PAGE, from));
        const page = decisionsPage(reply);
        if (page === undefined) {
          setError(problem(reply, 'viewer'));
          return;
        }
        setError(null);
        setRecords((now) => (from === null ? page.decisions : [...now, ...page.decisions]));
        setBefore(page.before);
      } catch {
        setError('The service could not be reached.');
      } finally {
        setLoading(false);
      }
    },
    [service],
  );

  useEffect(() => {
    void load(null);
  }, [load]);

  return (
    <section aria-label="Decisions" className="mx-auto w-full max-w-5xl overflow-y-auto">
      <PageHeader
        title="Decisions"
        description="Every tool call the service decided, newest first, from its local log."
      >
        <Button size="sm" variant="outline" disabled={loading} onClick={() => void load(null)}>
          Refresh
        </Button>
      </PageHeader>
      {error !== null ? (
        <Unavailable message={error} />
      ) : (
        <div className="rounded-2xl border border-border">
          <Table caption="Decisions" scroll>
            <TableHead>
              <Tr>
                <Th>Time</Th>
                <Th>Agent</Th>
                <Th>Tool</Th>
                <Th>Intent</Th>
                <Th>Outcome</Th>
                <Th>Reason</Th>
              </Tr>
            </TableHead>
            <TableBody>
              {records.length === 0 && (
                <TableEmpty colSpan={6}>
                  {loading ? 'Loading…' : 'No decisions are in the local log yet.'}
                </TableEmpty>
              )}
              {records.map((item) => (
                <Fragment key={item.sequence}>
                  <Tr>
                    <Td className="whitespace-nowrap">
                      <button
                        type="button"
                        className="text-left underline-offset-4 hover:underline"
                        aria-expanded={open === item.sequence}
                        onClick={() => setOpen(open === item.sequence ? null : item.sequence)}
                      >
                        {when(item.ts)}
                      </button>
                    </Td>
                    <Td className="font-mono text-xs">{item.request.agent_id}</Td>
                    <Td className="font-mono text-xs">{item.request.tool}</Td>
                    <Td className="font-mono text-xs">{item.request.intent}</Td>
                    <Td>
                      <Badge variant={item.final_outcome === 'allow' ? 'secondary' : 'destructive'}>
                        {item.final_outcome}
                      </Badge>
                    </Td>
                    <Td className="font-mono text-xs">{item.decision.reason_code}</Td>
                  </Tr>
                  {open === item.sequence && (
                    <Tr>
                      <Td colSpan={6} className="bg-muted/40">
                        <Details item={item} />
                      </Td>
                    </Tr>
                  )}
                </Fragment>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
      {error === null && before !== null && (
        <div className="flex justify-center pt-4">
          <Button size="sm" variant="outline" disabled={loading} onClick={() => void load(before)}>
            Load older
          </Button>
        </div>
      )}
    </section>
  );
}

function Details({ item }: { item: DecisionRecord }) {
  const { request, decision, approval } = item;
  const inputs = Object.entries(request.inputs);
  const rows: [string, string][] = [
    ['Decision', decision.decision_id],
    ['Policy outcome', `${decision.outcome} (${decision.mode})`],
    ['Why', decision.reasons.join('; ') || 'none given'],
    ['Policies', decision.policy_ids.join(', ') || 'none (denied by default)'],
    ['Policy bundle', `${decision.bundle_version} · ${decision.bundle_digest}`],
    ['Acting for', request.on_behalf_of ?? 'no one'],
    ['Run', request.run_id],
    ['Policy inputs', inputs.map(([name, value]) => `${name} = ${value}`).join(', ') || 'none'],
    [
      'Approval',
      approval === null
        ? 'not asked'
        : `${approval.approved ? 'approved' : 'denied'} by ${approval.approver}: ${approval.reason}`,
    ],
    ['Record', `${item.sequence} · ${item.hash}`],
  ];
  return (
    <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs">
      {rows.map(([name, value]) => (
        <Fragment key={name}>
          <dt className="text-muted-foreground">{name}</dt>
          <dd className="font-mono wrap-anywhere">{value}</dd>
        </Fragment>
      ))}
    </dl>
  );
}
