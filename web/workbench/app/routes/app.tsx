import { Alert, AlertDescription, AlertTitle } from '@stateway/ui/alert';
import { Badge } from '@stateway/ui/badge';
import { Button } from '@stateway/ui/button';
import { Checkbox } from '@stateway/ui/checkbox';
import { cn } from '@stateway/ui/lib/utils';
import { Textarea } from '@stateway/ui/textarea';
import { useCallback, useEffect, useId, useMemo, useState } from 'react';
import { PageHeader, Unavailable } from '../components/page.tsx';
import {
  type AppFile,
  appState,
  type BuildResult,
  buildResult,
  filePath,
  fileText,
} from '../lib/authoring.ts';
import { problem, Service } from '../lib/service.ts';
import { sessionToken } from '../lib/session.ts';

/**
 * Edit the app's files under `stateway dev`, see what `stateway check` says, and rebuild the
 * release the local service runs. It writes the files in the app directory; committing them is
 * the developer's step.
 */
export default function App() {
  const service = useMemo(() => new Service({ token: sessionToken() }), []);
  const [files, setFiles] = useState<AppFile[] | null>(null);
  const [problems, setProblems] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<AppFile | null>(null);
  const [saved, setSaved] = useState('');
  const [text, setText] = useState('');
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [updateLock, setUpdateLock] = useState(false);
  const [built, setBuilt] = useState<BuildResult | null>(null);
  const lockId = useId();

  const show = useCallback(
    async (file: AppFile) => {
      setNotice(null);
      try {
        const found = fileText(await service.get(filePath(file.path)));
        if (found === undefined) {
          setNotice(`${file.path} could not be read.`);
          return;
        }
        setOpen(file);
        setSaved(found);
        setText(found);
      } catch {
        setNotice('The service could not be reached.');
      }
    },
    [service],
  );

  useEffect(() => {
    service
      .get('/v1/dev/app')
      .then((reply) => {
        const state = appState(reply);
        if (state === undefined) {
          setError(
            reply.status === 403 || reply.status === 404
              ? 'Editing an app is available only under `stateway dev`, with the link it prints.'
              : problem(reply, 'author'),
          );
          return;
        }
        setFiles(state.files);
        setProblems(state.problems);
        const first = state.files[0];
        if (first !== undefined) void show(first);
      })
      .catch(() => setError('The service could not be reached.'));
  }, [service, show]);

  const dirty = open !== null && text !== saved;

  async function save() {
    if (open === null) return;
    setBusy(true);
    setNotice(null);
    try {
      const reply = await service.put(filePath(open.path), { text });
      const state = appState(reply);
      if (state === undefined) {
        setNotice(`${open.path} was not saved: the service answered ${reply.status}.`);
        return;
      }
      setSaved(text);
      setFiles(state.files);
      setProblems(state.problems);
      setBuilt(null);
    } catch {
      setNotice('The service could not be reached.');
    } finally {
      setBusy(false);
    }
  }

  async function build() {
    setBusy(true);
    setBuilt(null);
    try {
      const result = buildResult(
        await service.post('/v1/dev/app/build', { update_lock: updateLock }),
      );
      setBuilt(result);
      if (result.kind === 'built') {
        setUpdateLock(false);
        const state = appState(await service.get('/v1/dev/app'));
        if (state !== undefined) {
          setFiles(state.files);
          setProblems(state.problems);
        }
        // A build that approved tool descriptions rewrote the lock.
        if (open?.kind === 'lock') void show(open);
      }
    } catch {
      setBuilt({ kind: 'failed', problems: ['The service could not be reached.'] });
    } finally {
      setBusy(false);
    }
  }

  function choose(file: AppFile) {
    if (file.path === open?.path) return;
    if (dirty) {
      setNotice(`Save or revert ${open?.path} before opening another file.`);
      return;
    }
    void show(file);
  }

  if (error !== null) {
    return (
      <section aria-label="App" className="mx-auto w-full max-w-5xl">
        <PageHeader title="App" description="The app's manifest, registry and skills." />
        <Unavailable message={error} />
      </section>
    );
  }

  return (
    <section aria-label="App" className="mx-auto flex min-h-0 w-full max-w-6xl flex-1 flex-col">
      <PageHeader
        title="App"
        description="Edit the files in the app directory, then build to run them here. Commit them yourself."
      >
        <div className="flex items-center gap-2">
          <Checkbox
            id={lockId}
            checked={updateLock}
            onCheckedChange={(value) => setUpdateLock(value === true)}
          />
          <label htmlFor={lockId} className="text-muted-foreground text-xs">
            Approve the tool descriptions the servers offer now
          </label>
        </div>
        <Button size="sm" disabled={busy || dirty} onClick={() => void build()}>
          Build and reload
        </Button>
      </PageHeader>
      <div className="flex flex-col gap-3 pb-3">
        {built?.kind === 'built' && (
          <Alert variant={built.reloaded ? 'success' : 'warning'}>
            <AlertTitle>
              {built.reloaded ? 'Built and running' : 'Built, but the service did not load it'}
            </AlertTitle>
            <AlertDescription>
              <span className="font-mono text-xs wrap-anywhere">{built.digest}</span>
              {built.restartFor.length > 0 && (
                <span>
                  {' '}
                  Restart `stateway dev` to apply changes to: {built.restartFor.join(', ')}.
                </span>
              )}
            </AlertDescription>
          </Alert>
        )}
        {built?.kind === 'failed' && <Problems title="The build failed" items={built.problems} />}
        {built?.kind !== 'failed' && problems.length > 0 && (
          <Problems title="The app does not pass its check" items={problems} />
        )}
        {notice !== null && (
          <p role="alert" className="text-destructive text-sm">
            {notice}
          </p>
        )}
      </div>
      <div className="flex min-h-0 flex-1 gap-4">
        <nav aria-label="Files" className="flex w-60 shrink-0 flex-col gap-1 overflow-y-auto">
          {files === null && <p className="text-muted-foreground text-sm">Loading…</p>}
          {files?.map((file) => (
            <button
              key={file.path}
              type="button"
              aria-current={file.path === open?.path ? 'true' : undefined}
              className={cn(
                'flex items-center gap-2 rounded-lg px-2 py-1.5 text-left text-sm hover:bg-muted',
                file.path === open?.path && 'current-item',
              )}
              onClick={() => choose(file)}
            >
              <span className="min-w-0 flex-1 truncate font-mono text-xs">{file.path}</span>
              {!file.editable && <Badge variant="outline">read only</Badge>}
            </button>
          ))}
        </nav>
        <div className="flex min-w-0 flex-1 flex-col gap-2">
          <Textarea
            aria-label={open === null ? 'File' : open.path}
            className="min-h-0 flex-1 resize-none font-mono text-xs leading-5"
            spellCheck={false}
            readOnly={open === null || !open.editable}
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
          <div className="flex items-center gap-2">
            <Button size="sm" disabled={!dirty || busy} onClick={() => void save()}>
              Save
            </Button>
            <Button
              size="sm"
              variant="outline"
              disabled={!dirty || busy}
              onClick={() => setText(saved)}
            >
              Revert
            </Button>
            <span className="text-muted-foreground text-xs">
              {open === null
                ? ''
                : !open.editable
                  ? 'A build rewrites this file when you approve tool descriptions.'
                  : dirty
                    ? 'Unsaved changes'
                    : 'Saved'}
            </span>
          </div>
        </div>
      </div>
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
