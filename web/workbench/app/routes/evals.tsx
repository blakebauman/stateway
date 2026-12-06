import { Alert, AlertDescription, AlertTitle } from '@stateway/ui/alert';
import { Badge } from '@stateway/ui/badge';
import { Button } from '@stateway/ui/button';
import { NativeSelect } from '@stateway/ui/native-select';
import { Progress } from '@stateway/ui/progress';
import { Table, TableBody, TableHead, Td, Th, Tr } from '@stateway/ui/table';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { PageHeader, Unavailable } from '../components/page.tsx';
import { type EvalState, evalRefusal, evalState } from '../lib/authoring.ts';
import { Service } from '../lib/service.ts';
import { sessionToken } from '../lib/session.ts';

const POLL_MS = 1500;
const REPEATS = [1, 3, 5];

/**
 * Under `stateway dev`, run the app's eval cases with a real model against the build in force,
 * and see which pass. The result lives in the service's memory until the next job.
 */
export default function Evals() {
  const service = useMemo(() => new Service({ token: sessionToken() }), []);
  const [state, setState] = useState<EvalState | null>(null);
  const [unavailable, setUnavailable] = useState<string | null>(null);
  const [refused, setRefused] = useState<string[]>([]);
  const [repeat, setRepeat] = useState(1);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const reply = await service.get('/v1/dev/app/evals');
      const next = evalState(reply);
      if (next === undefined) {
        setUnavailable(
          reply.status === 403 || reply.status === 404
            ? 'Evals are available only under `stateway dev`, with the link it prints.'
            : `The service answered ${reply.status}.`,
        );
        return;
      }
      setUnavailable(null);
      setState(next);
    } catch {
      setUnavailable('The service could not be reached.');
    }
  }, [service]);

  useEffect(() => {
    void load();
  }, [load]);

  const running = state?.job?.state === 'running';
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => void load(), POLL_MS);
    return () => clearInterval(timer);
  }, [running, load]);

  async function act(path: string, body: object) {
    setBusy(true);
    setRefused([]);
    try {
      const reply = await service.post(path, body);
      if (reply.status !== 200 && reply.status !== 202) setRefused(evalRefusal(reply));
      await load();
    } catch {
      setRefused(['The service could not be reached.']);
    } finally {
      setBusy(false);
    }
  }

  if (unavailable !== null) {
    return (
      <section aria-label="Evals" className="mx-auto w-full max-w-5xl">
        <PageHeader title="Evals" description="Run the app's eval cases with a real model." />
        <Unavailable message={unavailable} />
      </section>
    );
  }

  const cases = state?.cases ?? [];
  const job = state?.job ?? null;
  const problems = [...(state?.problems ?? []), ...refused];
  const results = new Map(job?.results.map((result) => [`${result.agent}/${result.case}`, result]));
  const passed = job?.results.filter((result) => result.passes === result.runs).length ?? 0;
  const runs = cases.length * repeat;

  return (
    <section aria-label="Evals" className="mx-auto w-full max-w-5xl overflow-y-auto">
      <PageHeader
        title="Evals"
        description="Run the app's eval cases with a real model, against the build in force."
      >
        <label
          htmlFor="eval-repeat"
          className="flex items-center gap-2 text-muted-foreground text-sm"
        >
          Runs per case
          <NativeSelect
            id="eval-repeat"
            size="sm"
            value={repeat}
            disabled={running}
            onChange={(event) => setRepeat(Number(event.target.value))}
          >
            {REPEATS.map((count) => (
              <option key={count} value={count}>
                {count}
              </option>
            ))}
          </NativeSelect>
        </label>
        {running ? (
          <Button
            size="sm"
            variant="outline"
            disabled={busy}
            onClick={() => void act('/v1/dev/app/evals/cancel', {})}
          >
            Stop
          </Button>
        ) : (
          <Button
            size="sm"
            disabled={busy || cases.length === 0 || (state?.problems.length ?? 0) > 0}
            onClick={() => void act('/v1/dev/app/evals', { repeat })}
          >
            {`Run ${runs} agent ${runs === 1 ? 'run' : 'runs'}`}
          </Button>
        )}
      </PageHeader>
      <div className="flex flex-col gap-4">
        <p className="text-muted-foreground text-sm">
          Each run uses the model under <code>[dev.models]</code> and spends tokens. A tool call the
          policy allows runs against your dev servers for real; a call that needs approval is
          denied. Eval runs and their decisions stay out of Runs and Decisions.
        </p>
        {problems.length > 0 && (
          <Alert variant="destructive">
            <AlertTitle>The evals can't run</AlertTitle>
            <AlertDescription>
              <ul className="list-disc pl-4">
                {problems.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </AlertDescription>
          </Alert>
        )}
        {state !== null && cases.length === 0 && problems.length === 0 && (
          <Alert>
            <AlertTitle>This app has no eval cases</AlertTitle>
            <AlertDescription>
              Name a cases file in the manifest with <code>evals = "evals.toml"</code>, and add a{' '}
              <code>[[cases]]</code> table per case.
            </AlertDescription>
          </Alert>
        )}
        {job?.state === 'running' && (
          <div className="flex flex-col gap-2" aria-live="polite">
            <p className="text-sm">{`${job.done} of ${job.total} agent runs finished`}</p>
            <Progress value={job.total > 0 ? (100 * job.done) / job.total : 0} />
          </div>
        )}
        {job?.state === 'completed' && (
          <Alert variant={passed === job.results.length ? 'success' : 'warning'}>
            <AlertTitle>{`${passed} of ${job.results.length} cases passed every run`}</AlertTitle>
            <AlertDescription>
              {`${job.total} agent runs, ${job.repeat} per case. A case passes when every one of its runs does.`}
            </AlertDescription>
          </Alert>
        )}
        {job?.state === 'cancelled' && (
          <Alert variant="warning">
            <AlertTitle>The eval job was stopped</AlertTitle>
            <AlertDescription>{`${job.done} of ${job.total} agent runs had finished. Cases that finished keep their results.`}</AlertDescription>
          </Alert>
        )}
        {job?.state === 'failed' && (
          <Alert variant="destructive">
            <AlertTitle>The eval job failed</AlertTitle>
            <AlertDescription>
              {`It stopped after ${job.done} of ${job.total} agent runs (${job.error ?? 'unknown error'}). Check that the model and the dev servers are running.`}
            </AlertDescription>
          </Alert>
        )}
        {cases.length > 0 && (
          <div className="rounded-2xl border border-border">
            <Table caption="Eval cases" scroll>
              <TableHead>
                <Tr>
                  <Th>Case</Th>
                  <Th>Agent</Th>
                  <Th>Intent</Th>
                  <Th>Skill</Th>
                  <Th>Prompt</Th>
                  <Th>Result</Th>
                </Tr>
              </TableHead>
              <TableBody>
                {cases.map((item) => {
                  const result = results.get(`${item.agent}/${item.id}`);
                  return (
                    <Tr key={`${item.agent}/${item.id}`}>
                      <Td className="font-mono text-xs">{item.id}</Td>
                      <Td className="font-mono text-xs">{item.agent}</Td>
                      <Td className="font-mono text-xs">{item.intent}</Td>
                      <Td className="font-mono text-xs">{item.skill ?? ''}</Td>
                      <Td className="max-w-xs text-xs">{item.prompt}</Td>
                      <Td>
                        {result !== undefined && (
                          <div className="flex flex-col items-start gap-1">
                            <Badge
                              variant={result.passes === result.runs ? 'secondary' : 'destructive'}
                            >
                              {`${result.passes} of ${result.runs} passed`}
                            </Badge>
                            {result.failures.map((failure) => (
                              <span key={failure} className="text-muted-foreground text-xs">
                                {failure}
                              </span>
                            ))}
                          </div>
                        )}
                      </Td>
                    </Tr>
                  );
                })}
              </TableBody>
            </Table>
          </div>
        )}
      </div>
    </section>
  );
}
