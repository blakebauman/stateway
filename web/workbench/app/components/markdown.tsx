import { cn } from '@stateway/ui/lib/utils';
import type { ComponentProps } from 'react';
import remarkBreaks from 'remark-breaks';
import {
  defaultRehypePlugins,
  defaultRemarkPlugins,
  Streamdown,
  type StreamdownProps,
} from 'streamdown';

type Components = NonNullable<StreamdownProps['components']>;
type Tagged<Tag extends 'a' | 'img' | 'ul' | 'ol' | 'li' | 'h1' | 'h2' | 'h3'> =
  ComponentProps<Tag> & { node?: unknown };

/**
 * GitHub-flavoured Markdown, plus a hard break for a single newline: a model that sends a bare
 * newline (an address, a list of names) means it. `remarkPlugins` replaces the renderer's own list
 * rather than adding to it, so its defaults are kept explicitly.
 */
const REMARK = [...Object.values(defaultRemarkPlugins), remarkBreaks];

/**
 * The renderer's own rehype plugins without `raw`. The text is the model's, and a reply can be
 * steered by what a tool returned, so HTML in it is never parsed into markup: it shows as the
 * text it is. The sanitizer and link hardening still run over everything else.
 */
const REHYPE = Object.entries(defaultRehypePlugins)
  .filter(([name]) => name !== 'raw')
  .map(([, plugin]) => plugin);

const LIST = 'list-outside pl-6 [li>&]:mt-1';

/**
 * An image in a reply is never loaded: fetching it would send its host whatever its address
 * carries, which a reply steered by a tool's output could fill with the conversation. It is shown
 * as a link the person can choose to open.
 */
function ReplyImage({ src, alt, node: _node }: Tagged<'img'>) {
  const address = typeof src === 'string' ? src : '';
  let host = '';
  try {
    host = new URL(address).host;
  } catch {}
  if (host === '') return alt ? <span>{alt}</span> : null;
  return (
    <a href={address} target="_blank" rel="noreferrer noopener">
      {alt ? `${alt} (image on ${host})` : `Image on ${host}`}
    </a>
  );
}

const COMPONENTS: Components = {
  img: ReplyImage,
  a: ({ node: _node, className, ...props }: Tagged<'a'>) => (
    <a
      {...props}
      target="_blank"
      rel="noreferrer noopener"
      className={cn('underline underline-offset-2 wrap-anywhere', className)}
    />
  ),
  // Headings stay near body size: a model's `# Summary` should not outshout the page.
  h1: ({ node: _node, className, ...props }: Tagged<'h1'>) => (
    <h1 className={cn('mt-4 mb-1.5 text-base font-semibold first:mt-0', className)} {...props} />
  ),
  h2: ({ node: _node, className, ...props }: Tagged<'h2'>) => (
    <h2 className={cn('mt-4 mb-1.5 text-sm font-semibold first:mt-0', className)} {...props} />
  ),
  h3: ({ node: _node, className, ...props }: Tagged<'h3'>) => (
    <h3
      className={cn('mt-3 mb-1 text-sm font-semibold text-muted-foreground first:mt-0', className)}
      {...props}
    />
  ),
  ul: ({ node: _node, className, ...props }: Tagged<'ul'>) => (
    <ul className={cn(LIST, 'list-disc', className)} {...props} />
  ),
  ol: ({ node: _node, className, ...props }: Tagged<'ol'>) => (
    <ol className={cn(LIST, 'list-decimal', className)} {...props} />
  ),
  li: ({ node: _node, className, ...props }: Tagged<'li'>) => (
    <li className={cn('py-0.5 [&>p]:inline', className)} {...props} />
  ),
};

/**
 * An agent's reply, as Markdown. `streaming` marks a reply still arriving: the renderer then
 * tolerates half-written syntax and ends the text with a caret.
 */
export function Markdown({
  children,
  className,
  streaming = false,
}: {
  children: string;
  className?: string;
  streaming?: boolean;
}) {
  return (
    <Streamdown
      className={cn('max-w-none text-sm wrap-break-word', className)}
      components={COMPONENTS}
      remarkPlugins={REMARK}
      rehypePlugins={REHYPE}
      skipHtml
      isAnimating={streaming}
      caret="block"
    >
      {children}
    </Streamdown>
  );
}
