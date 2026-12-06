import { Alert, AlertDescription, AlertTitle } from '@stateway/ui/alert';
import { Badge } from '@stateway/ui/badge';
import { Button } from '@stateway/ui/button';
import { NativeSelect } from '@stateway/ui/native-select';
import { Progress } from '@stateway/ui/progress';
import { Table, TableBody, TableHead, Td, Th, Tr } from '@stateway/ui/table';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { PageHeader, Unavailable } from '../components/page.tsx';
import { type EvalState, evalRefusal, evalState, savedEvidence } from '../lib/authoring.ts';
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
  const [skill, setSkill] = useState('');
  const [saved, setSaved] = useState<{ path: string; inManifest: boolean } | null>(null);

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

  async function save(name: string) {
    setBusy(true);
    setRefused([]);
    try {
      const reply = await service.post('/v1/dev/app/evals/evidence', { skill: name });
      const written = savedEvidence(reply);
      if (written === undefined) setRefused(evalRefusal(reply));
      else setSaved(written);
    } catch {
      setRefused(['The service could not be reached.']);
    } finally {
      setBusy(false);
    }
  }

  async function act(path: string, body: object) {
    setBusy(true);
    setRefused([]);
    setSaved(null);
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
  const skills = [...new Set(cases.flatMap((item) => (item.skill === null ? [] : [item.skill])))];
  const measuring = skills.includes(skill) ? skill : '';
  // Measuring runs each of the skill's cases with the skill and again without it.
  const runs = measuring
    ? cases.filter((item) => item.skill === measuring).length * repeat * 2
    : cases.length * repeat;
  const measured = job?.state === 'completed' ? job.measured : null;
  const percent = (share: number) => `${Math.round(share * 100)}%`;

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
        {skills.length > 0 && (
          <label
            htmlFor="eval-skill"
            className="flex items-center gap-2 text-muted-foreground text-sm"
          >
            Measure
            <NativeSelect
              id="eval-skill"
              size="sm"
              value={measuring}
              disabled={running}
              onChange={(event) => setSkill(event.target.value)}
            >
              <option value="">every case</option>
              {skills.map((name) => (
                <option key={name} value={name}>
                  {`skill ${name}`}
                </option>
              ))}
            </NativeSelect>
          </label>
        )}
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
            onClick={() =>
              void act('/v1/dev/app/evals', measuring ? { repeat, skill: measuring } : { repeat })
            }
          >
            {`Run ${runs} agent ${runs === 1 ? 'run' : 'runs'}`}
          </Button>
        )}
      </PageHeader>
      <div className="flex flex-col gap-4">
        <p className="text-muted-foreground text-sm">
          Each run uses the model under <code>[dev.models]</code> and spends tokens. A tool call the
          policy allows runs against your dev servers for real; a call that needs approval is
          denied. Eval runs and their decisions stay out of Runs and Decisions. Measuring a skill
          runs the cases that name it twice, with the skill and without it, to see whether the skill
          helps.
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
              {job.skill === null
                ? `${job.total} agent runs, ${job.repeat} per case. A case passes when every one of its runs does.`
                : `${job.total} agent runs: each case ${job.repeat} ${job.repeat === 1 ? 'time' : 'times'} with the skill and as often without it. A case passes when every one of its runs with the skill does.`}
            </AlertDescription>
          </Alert>
        )}
        {measured !== null && job?.skill != null && (
          <Alert variant={measured.shortfalls.length === 0 ? 'success' : 'warning'}>
            <AlertTitle>
              {measured.shortfalls.length === 0
                ? `The evidence for skill ${job.skill} meets the bar for the core tier`
                : `The evidence for skill ${job.skill} is below the bar for the core tier`}
            </AlertTitle>
            <AlertDescription>
              <div className="flex flex-col items-start gap-2">
                <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
                  <dt>With the skill</dt>
                  <dd>{`${percent(measured.passRate)} of runs passed, over ${measured.cases} ${measured.cases === 1 ? 'case' : 'cases'}`}</dd>
                  <dt>Against runs without it</dt>
                  <dd>{`better in ${measured.wins}, worse in ${measured.losses}, the same in ${measured.ties} of ${measured.trials} (win rate ${percent(measured.winRate)})`}</dd>
                  <dt>Tool calls</dt>
                  <dd>{`${measured.toolCallsWith} with the skill, ${measured.toolCallsWithout} without`}</dd>
                  <dt>Skill version</dt>
                  <dd className="font-mono text-xs wrap-anywhere">{measured.skillDigest}</dd>
                </dl>
                {measured.shortfalls.length > 0 && (
                  <ul className="list-disc pl-4">
                    {measured.shortfalls.map((item) => (
                      <li key={item}>{item}</li>
                    ))}
                  </ul>
                )}
                {saved === null ? (
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={busy}
                    onClick={() => void save(job.skill ?? '')}
                  >
                    Save as evidence
                  </Button>
                ) : saved.inManifest ? (
                  <p>
                    Saved to <code>{saved.path}</code>, which the manifest names. The next build
                    reads it.
                  </p>
                ) : (
                  <p>
                    Saved to <code>{saved.path}</code>. A build reads it once the manifest's{' '}
                    <code>{`[skills.${job.skill}]`}</code> table has{' '}
                    <code>{`evidence = "${saved.path}"`}</code>.
                  </p>
                )}
              </div>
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
