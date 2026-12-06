import { Badge } from '@stateway/ui/badge';
import { Bubble, BubbleContent } from '@stateway/ui/bubble';
import { Button } from '@stateway/ui/button';
import { CodeBlock, CodeBlockContent } from '@stateway/ui/code-block';
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from '@stateway/ui/empty';
import { Input } from '@stateway/ui/input';
import {
  InputGroup,
  InputGroupAddon,
  InputGroupButton,
  InputGroupText,
  InputGroupTextarea,
} from '@stateway/ui/input-group';
import { Item, ItemContent, ItemDescription, ItemMedia, ItemTitle } from '@stateway/ui/item';
import { Message, MessageContent } from '@stateway/ui/message';
import {
  MessageScroller,
  MessageScrollerButton,
  MessageScrollerContent,
  MessageScrollerItem,
  MessageScrollerProvider,
  MessageScrollerViewport,
} from '@stateway/ui/message-scroller';
import {
  Trace,
  TraceCollapsible,
  TraceCollapsibleContent,
  TraceCollapsibleTrigger,
  TraceDescription,
  TraceIcon,
  TraceLine,
  TraceTitle,
} from '@stateway/ui/trace';
import { ArrowUp, MessageCircleQuestion, Square, Wrench } from 'lucide-react';
import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { Markdown } from '../components/markdown.tsx';
import { SaveCase } from '../components/save-case.tsx';
import { evalState } from '../lib/authoring.ts';
import { type IntentCandidate, RunsClient } from '../lib/runs.ts';
import { Service } from '../lib/service.ts';
import { sessionToken } from '../lib/session.ts';
import { applyEvent, caseDraft, type Entry, history } from '../lib/transcript.ts';

interface Pending {
  input: string;
  suggested: string | null;
  candidates: IntentCandidate[];
}

const REFUSALS: Record<string, string> = {
  agent_not_permitted: 'You may not run this agent.',
  agent_revoked: 'This agent is revoked.',
  intent_refused: 'No intent of this agent fits the request.',
  intent_mismatch: 'Your token is bound to a different intent.',
  model_not_configured: "The service has no endpoint for this agent's model.",
  http_401: 'The service did not accept your identity. Open the link from `stateway dev` again.',
  forbidden: 'Your access does not include starting runs. It needs a caller grant.',
  http_404: 'Hosted runs are not turned on for this service.',
};

/**
 * Try an agent under an intent and see the policy decision for each tool call. The conversation
 * is held in this component's state only, so it is gone on reload.
 */
export default function Playground() {
  const client = useMemo(() => new RunsClient({ token: sessionToken() }), []);
  const [agent, setAgent] = useState('');
  const [intent, setIntent] = useState('');
  const [text, setText] = useState('');
  const [entries, setEntries] = useState<Entry[]>([]);
  const [running, setRunning] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const [pending, setPending] = useState<Pending | null>(null);
  const abort = useRef<AbortController | null>(null);
  const service = useMemo(() => new Service({ token: sessionToken() }), []);
  // Only `stateway dev` can write a case, and only it answers this route.
  const [authoring, setAuthoring] = useState(false);
  const [saving, setSaving] = useState(false);
  const agentId = useId();
  const intentId = useId();

  useEffect(() => () => abort.current?.abort(), []);
  useEffect(() => {
    const controller = new AbortController();
    service
      .get('/v1/dev/app/evals', controller.signal)
      .then((reply) => setAuthoring(evalState(reply) !== undefined))
      .catch(() => undefined);
    return () => controller.abort();
  }, [service]);

  const notice = (tone: 'quiet' | 'bad', message: string) =>
    setEntries((now) => [...now, { kind: 'notice', tone, text: message }]);

  async function follow(runId: string) {
    const controller = new AbortController();
    abort.current = controller;
    setRunning(runId);
    try {
      for await (const event of client.events(runId, 0, controller.signal)) {
        setEntries((now) => applyEvent(now, event));
      }
    } catch {
      if (!controller.signal.aborted) notice('bad', 'The connection to the run was lost.');
    } finally {
      setRunning(null);
    }
  }

  async function start(message: string, chosen: string) {
    setStarting(true);
    setPending(null);
    // A retry after choosing an intent has already shown the message.
    const shown = entries.at(-1);
    const repeat = shown?.kind === 'user' && shown.text === message;
    const earlier = repeat ? entries.slice(0, -1) : entries;
    if (!repeat) setEntries([...entries, { kind: 'user', text: message }]);
    try {
      const result = await client.start({
        agent: agent.trim(),
        ...(chosen === '' ? {} : { intent: chosen }),
        input: message,
        history: history(earlier),
      });
      if (result.kind === 'started') void follow(result.runId);
      else if (result.kind === 'confirm_intent') setPending({ input: message, ...result });
      else notice('bad', REFUSALS[result.error] ?? `The service refused the run: ${result.error}`);
    } catch {
      notice('bad', 'The service could not be reached.');
    } finally {
      setStarting(false);
    }
  }

  const busy = starting || running !== null;
  const ready = agent.trim() !== '' && text.trim() !== '' && !busy;
  const send = () => {
    if (!ready) return;
    const message = text.trim();
    setText('');
    void start(message, intent.trim());
  };
  const last = entries.at(-1);
  const waiting = busy && last?.kind !== 'assistant';
  const draft = authoring && !busy && pending === null ? caseDraft(entries) : null;

  return (
    <section
      aria-label="Playground"
      className="mx-auto flex min-h-0 w-full max-w-3xl flex-1 flex-col rounded-2xl border border-border"
    >
      <header className="flex flex-wrap items-center gap-x-3 gap-y-2 border-border border-b px-4 py-2">
        <h1 className="mr-auto font-medium text-sm">Playground</h1>
        <label htmlFor={agentId} className="text-muted-foreground text-xs">
          Agent
        </label>
        <Input
          id={agentId}
          className="h-8 w-40"
          value={agent}
          onChange={(e) => setAgent(e.target.value)}
          placeholder="docs-assistant"
          spellCheck={false}
        />
        <label htmlFor={intentId} className="text-muted-foreground text-xs">
          Intent
        </label>
        <Input
          id={intentId}
          className="h-8 w-40"
          value={intent}
          onChange={(e) => setIntent(e.target.value)}
          placeholder="Chosen by the rules"
          spellCheck={false}
        />
        <Badge variant={running === null ? 'outline' : 'secondary'}>
          {running === null ? 'Idle' : 'Running'}
        </Badge>
        {authoring && (
          <Button
            size="xs"
            variant="outline"
            disabled={draft === null}
            onClick={() => setSaving(true)}
          >
            Save as eval case
          </Button>
        )}
        <Button
          size="xs"
          variant="outline"
          disabled={busy || entries.length === 0}
          onClick={() => {
            setEntries([]);
            setPending(null);
          }}
        >
          Clear
        </Button>
      </header>
      <MessageScrollerProvider autoScroll>
        <MessageScroller className="min-h-0 flex-1">
          <MessageScrollerViewport>
            <MessageScrollerContent className="gap-4 p-4">
              {entries.length === 0 && (
                <Empty className="my-auto border-0">
                  <EmptyHeader>
                    <EmptyTitle>No messages yet</EmptyTitle>
                    <EmptyDescription>
                      Name an agent and write a message. Each tool call shows the policy decision
                      that allowed or denied it. The conversation stays in this page.
                    </EmptyDescription>
                  </EmptyHeader>
                </Empty>
              )}
              {entries.map((entry, i) => (
                <MessageScrollerItem
                  key={i}
                  messageId={String(i)}
                  scrollAnchor={entry.kind === 'user'}
                >
                  <Line entry={entry} streaming={running !== null && i === entries.length - 1} />
                </MessageScrollerItem>
              ))}
              {pending !== null && (
                <MessageScrollerItem>
                  <IntentChoice
                    pending={pending}
                    onChoose={(name) => void start(pending.input, name)}
                  />
                </MessageScrollerItem>
              )}
              {waiting && (
                <MessageScrollerItem>
                  <Trace>
                    <TraceLine status="running">
                      <TraceTitle>Working…</TraceTitle>
                    </TraceLine>
                  </Trace>
                </MessageScrollerItem>
              )}
            </MessageScrollerContent>
          </MessageScrollerViewport>
          <MessageScrollerButton />
        </MessageScroller>
      </MessageScrollerProvider>
      {saving && draft !== null && (
        <SaveCase
          service={service}
          draft={draft}
          onClose={() => setSaving(false)}
          onSaved={(message) => {
            setSaving(false);
            notice('quiet', message);
          }}
        />
      )}
      <form
        className="border-border border-t p-3"
        onSubmit={(e) => {
          e.preventDefault();
          send();
        }}
      >
        <InputGroup>
          <InputGroupTextarea
            aria-label="Message"
            placeholder="Write a message"
            rows={2}
            maxLength={32_000}
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                send();
              }
            }}
            className="max-h-40 px-3"
          />
          <InputGroupAddon align="block-end">
            <InputGroupText className="hidden font-normal text-xs md:fine:inline">
              Enter sends. Shift+Enter adds a line.
            </InputGroupText>
            {running === null ? (
              <InputGroupButton
                type="submit"
                size="icon-sm"
                variant="default"
                className="ml-auto rounded-full"
                disabled={!ready}
                aria-label="Send"
              >
                <ArrowUp aria-hidden />
              </InputGroupButton>
            ) : (
              <InputGroupButton
                type="button"
                size="icon-sm"
                variant="outline"
                className="ml-auto rounded-full"
                onClick={() => void client.cancel(running)}
                aria-label="Stop the run"
              >
                <Square aria-hidden />
              </InputGroupButton>
            )}
          </InputGroupAddon>
        </InputGroup>
      </form>
    </section>
  );
}

/** The rules were not confident about the intent, so the person picks one. */
function IntentChoice(props: { pending: Pending; onChoose: (intent: string) => void }) {
  return (
    <Item role="group" aria-label="Choose an intent" variant="muted" size="sm">
      <ItemMedia variant="icon">
        <MessageCircleQuestion aria-hidden />
      </ItemMedia>
      <ItemContent>
        <ItemTitle>Which intent is this request?</ItemTitle>
        <div className="flex flex-wrap gap-2 pt-1">
          {props.pending.candidates.map(({ intent, probability }) => (
            <Button
              key={intent}
              size="sm"
              variant={intent === props.pending.suggested ? 'default' : 'outline'}
              onClick={() => props.onChoose(intent)}
            >
              <span className="font-mono">{intent}</span>
              <span className="opacity-70">{Math.round(probability * 100)}%</span>
            </Button>
          ))}
        </div>
        <ItemDescription>
          The app's rules could not choose with confidence. The run is held under the one you pick.
        </ItemDescription>
      </ItemContent>
    </Item>
  );
}

function Line({ entry, streaming }: { entry: Entry; streaming: boolean }) {
  switch (entry.kind) {
    case 'user':
      return (
        <Message align="end">
          <MessageContent>
            <Bubble align="end" variant="muted">
              <BubbleContent className="whitespace-pre-wrap">{entry.text}</BubbleContent>
            </Bubble>
          </MessageContent>
        </Message>
      );
    case 'assistant':
      return (
        <Message>
          <MessageContent>
            <Bubble variant="ghost">
              <BubbleContent>
                <Markdown streaming={streaming}>{entry.text}</Markdown>
              </BubbleContent>
            </Bubble>
          </MessageContent>
        </Message>
      );
    case 'notice':
      return (
        <p
          role={entry.tone === 'bad' ? 'alert' : undefined}
          className={
            entry.tone === 'bad' ? 'text-destructive text-sm' : 'text-muted-foreground text-sm'
          }
        >
          {entry.text}
        </p>
      );
    case 'tool':
      return <ToolCall entry={entry} />;
  }
}

function ToolCall({ entry }: { entry: Extract<Entry, { kind: 'tool' }> }) {
  const { decision } = entry;
  const stopped = decision !== undefined && (entry.executed === false || entry.isError === true);
  const summary =
    decision === undefined
      ? 'waiting for a decision'
      : `${decision.outcome} · ${decision.reason_code}${entry.isError === true ? ' · tool error' : ''}`;
  const content = entry.arguments != null || entry.result != null;
  return (
    <Trace>
      <TraceCollapsible>
        <TraceCollapsibleTrigger>
          <TraceLine status={decision === undefined ? 'running' : stopped ? 'error' : undefined}>
            <TraceIcon>
              <Wrench />
            </TraceIcon>
            <TraceTitle className="font-mono text-xs">{entry.tool}</TraceTitle>
            <TraceDescription>{summary}</TraceDescription>
          </TraceLine>
        </TraceCollapsibleTrigger>
        <TraceCollapsibleContent>
          <div className="flex flex-col gap-2">
            {decision !== undefined && (
              <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
                <dt className="text-muted-foreground">Decision</dt>
                <dd className="font-mono wrap-anywhere">{decision.decision_id}</dd>
                <dt className="text-muted-foreground">Policies</dt>
                <dd className="font-mono wrap-anywhere">
                  {decision.policy_ids.join(', ') || 'none (denied by default)'}
                </dd>
              </dl>
            )}
            {content ? (
              <>
                <CodeBlock size="sm">
                  <CodeBlockContent wrap className="max-h-64">
                    {shown(entry.arguments)}
                  </CodeBlockContent>
                </CodeBlock>
                {entry.result != null && (
                  <CodeBlock size="sm" variant={entry.isError === true ? 'destructive' : 'default'}>
                    <CodeBlockContent wrap className="max-h-64">
                      {shown(entry.result)}
                    </CodeBlockContent>
                  </CodeBlock>
                )}
              </>
            ) : (
              <p className="text-muted-foreground text-xs">
                Your access does not include tool arguments and results.
              </p>
            )}
          </div>
        </TraceCollapsibleContent>
      </TraceCollapsible>
    </Trace>
  );
}

function shown(value: unknown): string {
  if (value == null) return '';
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2);
}
