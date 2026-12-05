import { Alert, AlertDescription, AlertTitle } from '@stateway/ui/alert';
import { Badge } from '@stateway/ui/badge';
import { Button } from '@stateway/ui/button';
import { CodeBlock, CodeBlockContent } from '@stateway/ui/code-block';
import { Table, TableBody, TableEmpty, TableHead, Td, Th, Tr } from '@stateway/ui/table';
import { Fragment, useCallback, useEffect, useMemo, useState } from 'react';
import { PageHeader, Unavailable } from '../components/page.tsx';
import {
  type BuildResult,
  buildResult,
  needsApproval,
  type OfferedTool,
  type ToolReport,
  toolReport,
} from '../lib/authoring.ts';
import { Service } from '../lib/service.ts';
import { sessionToken } from '../lib/session.ts';

const STATE: Record<
  OfferedTool['state'],
  { label: string; variant: 'secondary' | 'destructive' | 'outline' }
> = {
  approved: { label: 'approved', variant: 'secondary' },
  changed: { label: 'changed since approval', variant: 'destructive' },
  unapproved: { label: 'not approved yet', variant: 'destructive' },
  available: { label: 'not enabled', variant: 'outline' },
};

/**
 * What each server offers now under `stateway dev`, against the manifest and the tool lock.
 * A description that changed since it was approved is shown before anyone approves it again.
 */
export default function Tools() {
  const service = useMemo(() => new Service({ token: sessionToken() }), []);
  const [report, setReport] = useState<ToolReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [open, setOpen] = useState<string | null>(null);
  const [built, setBuilt] = useState<BuildResult | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const reply = await service.get('/v1/dev/app/tools');
      const found = toolReport(reply);
      if (found === undefined) {
        setError('Tools are managed here only under `stateway dev`, with the link it prints.');
        return;
      }
      setError(null);
      setReport(found);
    } catch {
      setError('The service could not be reached.');
    } finally {
      setLoading(false);
    }
  }, [service]);

  useEffect(() => {
    void load();
  }, [load]);

  async function approve() {
    setLoading(true);
    setBuilt(null);
    try {
      setBuilt(buildResult(await service.post('/v1/dev/app/build', { update_lock: true })));
    } catch {
      setBuilt({ kind: 'failed', problems: ['The service could not be reached.'] });
    }
    await load();
  }

  if (error !== null) {
    return (
      <section aria-label="Tools" className="mx-auto w-full max-w-5xl">
        <PageHeader title="Tools" description="What each server offers, and what is approved." />
        <Unavailable message={error} />
      </section>
    );
  }

  const waiting = report !== null && needsApproval(report);
  return (
    <section aria-label="Tools" className="mx-auto w-full max-w-5xl overflow-y-auto">
      <PageHeader
        title="Tools"
        description="What each server offers now, against the manifest and the tool lock."
      >
        <Button size="sm" variant="outline" disabled={loading} onClick={() => void load()}>
          Ask the servers again
        </Button>
        <Button size="sm" disabled={loading || !waiting} onClick={() => void approve()}>
          Approve these descriptions and build
        </Button>
      </PageHeader>
      <div className="flex flex-col gap-3 pb-3">
        {waiting && (
          <Alert variant="warning">
            <AlertTitle>Descriptions wait for approval</AlertTitle>
            <AlertDescription>
              A tool's description is an instruction the model reads. Read each one marked below
              before approving. Approving rewrites stateway.lock; review that diff before you commit
              it.
            </AlertDescription>
          </Alert>
        )}
        {built?.kind === 'built' && (
          <Alert variant={built.reloaded ? 'success' : 'warning'}>
            <AlertTitle>
              {built.reloaded ? 'Approved, built and running' : 'Built, but not loaded'}
            </AlertTitle>
            <AlertDescription>
              <span className="font-mono text-xs wrap-anywhere">{built.digest}</span>
            </AlertDescription>
          </Alert>
        )}
        {built?.kind === 'failed' && <Problems title="The build failed" items={built.problems} />}
        {report !== null && report.problems.length > 0 && (
          <Problems title="Some servers could not be compared" items={report.problems} />
        )}
        {report !== null && report.missing.length > 0 && (
          <Problems
            title="Enabled tools their server does not offer"
            items={report.missing.map(({ server, name }) => `${name} on ${server}`)}
          />
        )}
      </div>
      <div className="rounded-2xl border border-border">
        <Table caption="Tools" scroll>
          <TableHead>
            <Tr>
              <Th>Tool</Th>
              <Th>Server</Th>
              <Th>State</Th>
              <Th>Description</Th>
            </Tr>
          </TableHead>
          <TableBody>
            {(report === null || report.tools.length === 0) && (
              <TableEmpty colSpan={4}>
                {report === null ? 'Asking the servers…' : 'No server offered a tool.'}
              </TableEmpty>
            )}
            {report?.tools.map((tool) => {
              const key = `${tool.server}/${tool.name}`;
              return (
                <Fragment key={key}>
                  <Tr>
                    <Td className="whitespace-nowrap">
                      <button
                        type="button"
                        className="font-mono text-xs underline-offset-4 hover:underline"
                        aria-expanded={open === key}
                        onClick={() => setOpen(open === key ? null : key)}
                      >
                        {tool.name}
                      </button>
                    </Td>
                    <Td className="font-mono text-xs">{tool.server}</Td>
                    <Td>
                      <Badge variant={STATE[tool.state].variant}>{STATE[tool.state].label}</Badge>
                    </Td>
                    <Td className="text-xs">{tool.description || 'No description.'}</Td>
                  </Tr>
                  {open === key && (
                    <Tr>
                      <Td colSpan={4} className="bg-muted/40">
                        <p className="pb-2 font-mono text-muted-foreground text-xs wrap-anywhere">
                          {tool.digest}
                        </p>
                        <CodeBlock size="sm">
                          <CodeBlockContent wrap className="max-h-64">
                            {JSON.stringify(tool.input_schema, null, 2)}
                          </CodeBlockContent>
                        </CodeBlock>
                      </Td>
                    </Tr>
                  )}
                </Fragment>
              );
            })}
          </TableBody>
        </Table>
      </div>
      <p className="pt-3 text-muted-foreground text-xs">
        To enable a tool, list it under its server in stateway.toml and declare it in the registry,
        on the App page.
      </p>
    </section>
  );
}

function Problems({ title, items }: { title: string; items: string[] }) {
  return (
    <Alert variant="destructive">
      <AlertTitle>{title}</AlertTitle>
      <AlertDescription>
        <ul className="list-disc pl-4">
          {items.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
      </AlertDescription>
    </Alert>
  );
}
