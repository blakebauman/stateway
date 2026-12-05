/**
 * What streamdown's `rehype-raw` import resolves to in the workbench (`vite.config.ts`).
 *
 * Streamdown imports `rehype-raw`, with the whole of the parse5 HTML parser, at the top of its
 * bundle for its default plugin list. The workbench never parses HTML in a reply
 * (`components/markdown.tsx` leaves that plugin out), so the parser would only be weight.
 * An attacher that returns no transformer is a no-op to unified.
 */
export default function rehypeOmitted(): void {}
