import { fileURLToPath } from 'node:url';
import { reactRouter } from '@react-router/dev/vite';
import tailwindcss from '@tailwindcss/vite';
import { defineConfig } from 'vite';

/** Where `pnpm dev` sends API calls: a local `stateway dev`. */
const service = process.env.STATEWAY_URL ?? 'http://127.0.0.1:8080';
const port = Number(process.env.PORT) || 5173;

export default defineConfig({
  base: '/workbench/',
  server: { port, strictPort: true, proxy: { '/v1': service } },
  plugins: [tailwindcss(), reactRouter()],
  resolve: {
    // Never used: replies are not parsed as HTML (`app/lib/rehype-omitted.ts`).
    alias: { 'rehype-raw': fileURLToPath(new URL('./app/lib/rehype-omitted.ts', import.meta.url)) },
  },
});
