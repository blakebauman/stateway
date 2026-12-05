import { index, layout, type RouteConfig } from '@react-router/dev/routes';

export default [layout('routes/shell.tsx', [index('routes/playground.tsx')])] satisfies RouteConfig;
