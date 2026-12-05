import type { Config } from '@react-router/dev/config';

// Built to static files that `stateway serve` and `stateway dev` serve under /workbench.
// Nothing renders on a server at runtime.
export default { ssr: false, basename: '/workbench/' } satisfies Config;
