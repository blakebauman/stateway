import { Alert, AlertDescription, AlertTitle } from '@stateway/ui/alert';
import { Badge } from '@stateway/ui/badge';
import { Button } from '@stateway/ui/button';
import { Table, TableBody, TableHead, Td, Th, Tr } from '@stateway/ui/table';
import { useMemo, useState } from 'react';
import { PageHeader } from '../components/page.tsx';
import { type ReplayResult, replayResult } from '../lib/authoring.ts';
import { Service } from '../lib/service.ts';
import { sessionToken } from '../lib/session.ts';

/**
 * Under `stateway dev`, decide the recorded tool calls again under the policy the saved files
 * compile to, and see which outcomes would change before building. Nothing is written.
 */
export default function Replay() {
  const service = useMemo(() => new Service({ token: sessionToken() }), []);
  const [result, setResult] = useState<ReplayResult | null>(null);
  const [running, setRunning] = useState(false);

  async function run() {
    setRunning(true);
    try {
      const reply = await service.post('/v1/dev/app/replay', {});
      setResult(
        reply.status === 403 || reply.status === 404
          ? {
              kind: 'failed',
              problems: ['Replay is available only under `stateway dev`, with the link it prints.'],
            }
          : replayResult(reply),
      );
    } catch {
      setResult({ kind: 'failed', problems: ['The service could not be reached.'] });
    } finally {
      setRunning(false);
    }
  }

  return (
    <section aria-label="Replay" className="mx-auto w-full max-w-5xl overflow-y-auto">
      <PageHeader
        title="Replay"
        description="Decide the recorded tool calls again under the saved files, before you build."
      >
        <Button size="sm" disabled={running} onClick={() => void run()}>
          {running ? 'Replaying…' : 'Replay recorded decisions'}
        </Button>
      </PageHeader>
      {result === null && (
        <p className="text-muted-foreground text-sm">
          Replay takes the newest decisions in the local log and asks what the registry on disk
          would decide for each. It uses only the policy inputs the log recorded, changes nothing,
          and leaves the policy in force as it is.
        </p>
      )}
      {result?.kind === 'failed' && (
        <Alert variant="destructive">
          <AlertTitle>The replay did not run</AlertTitle>
          <AlertDescription>
            <ul className="list-disc pl-4">
              {result.problems.map((item) => (
                <li key={item}>{item}</li>
              ))}
            </ul>
          </AlertDescription>
        </Alert>
      )}
      {result?.kind === 'replayed' && (
        <div className="flex flex-col gap-4">
          <Alert variant={result.changes.length === 0 ? 'success' : 'warning'}>
            <AlertTitle>
              {result.changes.length === 0
                ? 'No recorded decision would change'
                : `${result.changes.length} of ${result.total} recorded decisions would change`}
            </AlertTitle>
            <AlertDescription>
              {result.total === 0
                ? 'The local log has no decisions to replay yet.'
                : `${result.newlyDenied} would become deny, ${result.newlyAllowed} would become allow, ${result.unchanged} stay the same.`}
              {result.samePolicy && ' The saved files compile to the policy already in force.'}
            </AlertDescription>
          </Alert>
          {result.changes.length > 0 && (
            <div className="rounded-2xl border border-border">
              <Table caption="Decisions that would change" scroll>
                <TableHead>
                  <Tr>
                    <Th>Tool</Th>
                    <Th>Intent</Th>
                    <Th>Recorded</Th>
                    <Th>Under the saved files</Th>
                    <Th>Reason</Th>
                    <Th>Decision</Th>
                  </Tr>
                </TableHead>
                <TableBody>
                  {result.changes.map((change) => (
                    <Tr key={change.decision_id}>
                      <Td className="font-mono text-xs">{change.tool}</Td>
                      <Td className="font-mono text-xs">{change.intent}</Td>
                      <Td>
                        <Badge variant="outline">{change.recorded}</Badge>
                      </Td>
                      <Td>
                        <Badge variant={change.candidate === 'deny' ? 'destructive' : 'secondary'}>
                          {change.candidate}
                        </Badge>
                      </Td>
                      <Td className="font-mono text-xs">{change.candidate_reason_code}</Td>
                      <Td className="font-mono text-xs wrap-anywhere">{change.decision_id}</Td>
                    </Tr>
                  ))}
                </TableBody>
              </Table>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
