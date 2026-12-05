import { Badge } from '@stateway/ui/badge';
import { Button } from '@stateway/ui/button';
import { Table, TableBody, TableEmpty, TableHead, Td, Th, Tr } from '@stateway/ui/table';
import { Fragment, useCallback, useEffect, useMemo, useState } from 'react';
import { PageHeader, Unavailable, when } from '../components/page.tsx';
import {
  describeEvent,
  type RunSummary,
  runSummaries,
  type TraceEvent,
  traceEvents,
} from '../lib/audit.ts';
import { problem, Service } from '../lib/service.ts';
import { sessionToken } from '../lib/session.ts';

/**
 * Recent runs, summarized from the service's trace log: what was called, what policy decided
 * and what it cost. Traces hold no prompts or tool content, so neither does this page.
 */
export default function Runs() {
  const service = useMemo(() => new Service({ token: sessionToken() }), []);
  const [runs, setRuns] = useState<RunSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [open, setOpen] = useState<string | null>(null);
  const [events, setEvents] = useState<TraceEvent[] | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const reply = await service.get('/v1/audit/runs');
      const found = runSummaries(reply);
      if (found === undefined) {
        setError(
          reply.status === 404
            ? 'This service keeps no trace log. Set `trace_log` to turn it on.'
            : problem(reply, 'viewer'),
        );
        return;
      }
      setError(null);
      setRuns(found);
    } catch {
      setError('The service could not be reached.');
    } finally {
      setLoading(false);
    }
  }, [service]);

  useEffect(() => {
    void load();
  }, [load]);

  async function toggle(runId: string) {
    if (open === runId) {
      setOpen(null);
      return;
    }
    setOpen(runId);
    setEvents(null);
    try {
      const reply = await service.get(`/v1/audit/runs/${encodeURIComponent(runId)}`);
      setEvents(traceEvents(reply) ?? []);
    } catch {
      setEvents([]);
    }
  }

  return (
    <section aria-label="Runs" className="mx-auto w-full max-w-5xl overflow-y-auto">
      <PageHeader
        title="Runs"
        description="Recent runs from the trace log: calls, decisions and tokens. No prompts or tool content."
      >
        <Button size="sm" variant="outline" disabled={loading} onClick={() => void load()}>
          Refresh
        </Button>
      </PageHeader>
      {error !== null ? (
        <Unavailable message={error} />
      ) : (
        <div className="rounded-2xl border border-border">
          <Table caption="Runs" scroll>
            <TableHead>
              <Tr>
                <Th>Last event</Th>
                <Th>Agent</Th>
                <Th>Intent</Th>
                <Th numeric>Model calls</Th>
                <Th numeric>Tool calls</Th>
                <Th numeric>Tokens in / out</Th>
                <Th>State</Th>
              </Tr>
            </TableHead>
            <TableBody>
              {(runs === null || runs.length === 0) && (
                <TableEmpty colSpan={7}>
                  {runs === null ? 'Loading…' : 'The trace log has no runs yet.'}
                </TableEmpty>
              )}
              {runs?.map((run) => (
                <Fragment key={run.run_id}>
                  <Tr>
                    <Td className="whitespace-nowrap">
                      <button
                        type="button"
                        className="text-left underline-offset-4 hover:underline"
                        aria-expanded={open === run.run_id}
                        onClick={() => void toggle(run.run_id)}
                      >
                        {when(run.last_event_at)}
                      </button>
                    </Td>
                    <Td className="font-mono text-xs">{run.agent_id ?? 'not in the log'}</Td>
                    <Td className="font-mono text-xs">{run.intent ?? ''}</Td>
                    <Td numeric>{run.model_calls}</Td>
                    <Td numeric>
                      {run.tool_calls}
                      {run.denied > 0 && (
                        <span className="text-destructive"> ({run.denied} denied)</span>
                      )}
                    </Td>
                    <Td numeric>
                      {run.input_tokens} / {run.output_tokens}
                    </Td>
                    <Td>
                      <Badge
                        variant={
                          run.end_reason === null
                            ? 'outline'
                            : run.end_reason === 'completed'
                              ? 'secondary'
                              : 'destructive'
                        }
                      >
                        {run.end_reason ?? 'no end recorded'}
                      </Badge>
                    </Td>
                  </Tr>
                  {open === run.run_id && (
                    <Tr>
                      <Td colSpan={7} className="bg-muted/40">
                        <p className="pb-2 font-mono text-muted-foreground text-xs wrap-anywhere">
                          {run.run_id}
                        </p>
                        {events === null ? (
                          <p className="text-muted-foreground text-xs">Loading…</p>
                        ) : events.length === 0 ? (
                          <p className="text-muted-foreground text-xs">
                            The run's events are no longer in the part of the log this reads.
                          </p>
                        ) : (
                          <ol className="flex flex-col gap-1 text-xs">
                            {events.map((event, i) => (
                              <li key={i} className="grid grid-cols-[auto_1fr] gap-x-4">
                                <time className="text-muted-foreground tabular">
                                  {new Date(event.ts).toLocaleTimeString()}
                                </time>
                                <span
                                  className={
                                    event.outcome === 'deny' || event.is_error === true
                                      ? 'text-destructive'
                                      : undefined
                                  }
                                >
                                  {describeEvent(event)}
                                </span>
                              </li>
                            ))}
                          </ol>
                        )}
                      </Td>
                    </Tr>
                  )}
                </Fragment>
              ))}
            </TableBody>
          </Table>
        </div>
      )}
    </section>
  );
}
