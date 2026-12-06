import { Badge } from '@stateway/ui/badge';
import { Table, TableBody, TableEmpty, TableHead, Td, Th, Tr } from '@stateway/ui/table';
import { useEffect, useMemo, useState } from 'react';
import { PageHeader, Unavailable } from '../components/page.tsx';
import { type Release, release } from '../lib/audit.ts';
import { problem, Service } from '../lib/service.ts';
import { sessionToken } from '../lib/session.ts';

/** What the service has loaded: the policy bundle, its agents and intents, and the tools. */
export default function Loaded() {
  const service = useMemo(() => new Service({ token: sessionToken() }), []);
  const [loaded, setLoaded] = useState<Release | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    service
      .get('/v1/audit/release', controller.signal)
      .then((reply) => {
        const found = release(reply);
        if (found === undefined) setError(problem(reply, 'viewer'));
        else setLoaded(found);
      })
      .catch(() => {
        if (!controller.signal.aborted) setError('The service could not be reached.');
      });
    return () => controller.abort();
  }, [service]);

  return (
    <section aria-label="Release" className="mx-auto w-full max-w-5xl overflow-y-auto">
      <PageHeader
        title="Release"
        description="What this service has loaded and decides against right now."
      />
      {error !== null ? (
        <Unavailable message={error} />
      ) : loaded === null ? (
        <p className="text-muted-foreground text-sm">Loading…</p>
      ) : (
        <div className="flex flex-col gap-6">
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
            <dt className="text-muted-foreground">Tenant</dt>
            <dd className="font-mono">{loaded.tenant_id}</dd>
            <dt className="text-muted-foreground">Policy bundle</dt>
            <dd className="font-mono wrap-anywhere">
              {loaded.policy_bundle.version} · {loaded.policy_bundle.digest}
            </dd>
            <dt className="text-muted-foreground">Skills</dt>
            <dd className="font-mono wrap-anywhere">{loaded.skills?.digest ?? 'none'}</dd>
          </dl>
          <div className="rounded-2xl border border-border">
            <Table caption="Agents" scroll>
              <TableHead>
                <Tr>
                  <Th>Agent</Th>
                  <Th>Version</Th>
                  <Th>Model</Th>
                  <Th>Risk</Th>
                  <Th>Intents and the tools each allows</Th>
                </Tr>
              </TableHead>
              <TableBody>
                {loaded.agents.length === 0 && (
                  <TableEmpty colSpan={5}>No agents are registered.</TableEmpty>
                )}
                {loaded.agents.map((agent) => (
                  <Tr key={agent.agent_id}>
                    <Td className="font-mono text-xs">
                      {agent.agent_id}{' '}
                      {agent.revoked && <Badge variant="destructive">revoked</Badge>}
                    </Td>
                    <Td className="font-mono text-xs">{agent.version}</Td>
                    <Td className="font-mono text-xs">{agent.model}</Td>
                    <Td>{agent.risk_tier}</Td>
                    <Td>
                      <ul className="flex flex-col gap-1 text-xs">
                        {agent.intents.map((intent) => (
                          <li key={intent.name}>
                            <span className="font-mono">{intent.name}</span>
                            <span className="text-muted-foreground">
                              {': '}
                              {intent.actions.join(', ') || 'no tools'}
                            </span>
                          </li>
                        ))}
                      </ul>
                    </Td>
                  </Tr>
                ))}
              </TableBody>
            </Table>
          </div>
          {loaded.knowledge.length > 0 && (
            <div className="rounded-2xl border border-border">
              <Table caption="Knowledge sources" scroll>
                <TableHead>
                  <Tr>
                    <Th>Source</Th>
                    <Th>Searched with</Th>
                    <Th>Server</Th>
                    <Th>Told who is asking</Th>
                    <Th>State</Th>
                  </Tr>
                </TableHead>
                <TableBody>
                  {loaded.knowledge.map((source) => (
                    <Tr key={source.tool}>
                      <Td className="font-mono text-xs">{source.source}</Td>
                      <Td className="font-mono text-xs">{source.tool}</Td>
                      <Td className="font-mono text-xs">{source.server}</Td>
                      <Td>{source.passes_user ? 'yes' : 'no'}</Td>
                      <Td>
                        {source.usable ? (
                          <Badge variant="secondary">searchable</Badge>
                        ) : (
                          <Badge variant="outline">not searchable</Badge>
                        )}
                      </Td>
                    </Tr>
                  ))}
                </TableBody>
              </Table>
            </div>
          )}
          <div className="rounded-2xl border border-border">
            <Table caption="Tools" scroll>
              <TableHead>
                <Tr>
                  <Th>Tool</Th>
                  <Th>Server</Th>
                  <Th>State</Th>
                </Tr>
              </TableHead>
              <TableBody>
                {loaded.tools.length === 0 && (
                  <TableEmpty colSpan={3}>The catalog has no tools.</TableEmpty>
                )}
                {loaded.tools.map((tool) => (
                  <Tr key={tool.name}>
                    <Td className="font-mono text-xs">{tool.name}</Td>
                    <Td className="font-mono text-xs">{tool.server}</Td>
                    <Td>
                      {tool.revoked ? (
                        <Badge variant="destructive">revoked</Badge>
                      ) : tool.usable ? (
                        <Badge variant="secondary">approved</Badge>
                      ) : (
                        <Badge variant="outline">not approved</Badge>
                      )}
                    </Td>
                  </Tr>
                ))}
              </TableBody>
            </Table>
          </div>
        </div>
      )}
    </section>
  );
}
