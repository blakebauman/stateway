import { index, layout, type RouteConfig, route } from '@react-router/dev/routes';

export default [
  layout('routes/shell.tsx', [
    index('routes/playground.tsx'),
    route('approvals', 'routes/approvals.tsx'),
    route('decisions', 'routes/decisions.tsx'),
    route('runs', 'routes/runs.tsx'),
    route('release', 'routes/release.tsx'),
    route('app', 'routes/app.tsx'),
    route('tools', 'routes/tools.tsx'),
    route('evals', 'routes/evals.tsx'),
    route('replay', 'routes/replay.tsx'),
  ]),
] satisfies RouteConfig;
