import '@fontsource-variable/inter/wght.css';
import '@fontsource/ibm-plex-mono/400.css';
import '@fontsource/ibm-plex-mono/500.css';
import './app.css';
import { isRouteErrorResponse, Links, Meta, Outlet, Scripts } from 'react-router';
import type { Route } from './+types/root';

export const meta: Route.MetaFunction = () => [{ title: 'stateway workbench' }];

/**
 * Sets `data-theme` from the stored choice before first paint, and follows the OS by default.
 * The service allows this script by its hash, so changing it changes the hash.
 */
const THEME_SCRIPT = `(function(){var d=document.documentElement,m=matchMedia('(prefers-color-scheme: dark)');function a(){var c='system';try{c=localStorage.getItem('stateway-theme')||'system'}catch(e){}d.dataset.theme=c==='system'?(m.matches?'dark':'light'):c}a();m.addEventListener('change',a)})()`;

export function Layout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" data-theme="light" suppressHydrationWarning>
      <head>
        <meta charSet="utf-8" />
        <meta name="viewport" content="width=device-width, initial-scale=1" />
        <script dangerouslySetInnerHTML={{ __html: THEME_SCRIPT }} />
        <Meta />
        <Links />
      </head>
      <body className="min-h-dvh bg-background text-foreground antialiased">
        {children}
        <Scripts />
      </body>
    </html>
  );
}

export function HydrateFallback() {
  return <p className="p-6 text-muted-foreground text-sm">Loading…</p>;
}

export default function Root() {
  return <Outlet />;
}

export function ErrorBoundary({ error }: Route.ErrorBoundaryProps) {
  const route = isRouteErrorResponse(error);
  const title = route && error.status === 404 ? 'Not found' : 'Something went wrong';
  const details =
    route && error.status === 404 ? 'That page does not exist.' : 'Reload to try again.';
  return (
    <main className="mx-auto max-w-2xl px-6 py-24">
      <h1 className="font-semibold text-3xl">{title}</h1>
      <p className="mt-2 text-muted-foreground">{details}</p>
    </main>
  );
}
