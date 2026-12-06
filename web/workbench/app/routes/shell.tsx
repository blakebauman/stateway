import { cn } from '@stateway/ui/lib/utils';
import {
  Activity,
  Boxes,
  FilePen,
  FlaskConical,
  History,
  ListChecks,
  MessagesSquare,
  UserCheck,
  Wrench,
} from 'lucide-react';
import { useEffect, useState } from 'react';
import { NavLink, Outlet } from 'react-router';
import { Service } from '../lib/service.ts';
import { sessionToken } from '../lib/session.ts';

const NAV = [
  { to: '/', label: 'Playground', icon: MessagesSquare },
  { to: '/approvals', label: 'Approvals', icon: UserCheck },
  { to: '/decisions', label: 'Decisions', icon: ListChecks },
  { to: '/runs', label: 'Runs', icon: Activity },
  { to: '/release', label: 'Release', icon: Boxes },
] as const;

const AUTHORING = [
  { to: '/app', label: 'App', icon: FilePen },
  { to: '/tools', label: 'Tools', icon: Wrench },
  { to: '/evals', label: 'Evals', icon: FlaskConical },
  { to: '/replay', label: 'Replay', icon: History },
] as const;

/** The workbench's pages, with navigation beside them. */
export default function Shell() {
  // Editing the app exists only under `stateway dev`, so its link appears only there.
  const [authoring, setAuthoring] = useState(false);
  useEffect(() => {
    new Service({ token: sessionToken() })
      .get('/v1/dev/app')
      .then((reply) => setAuthoring(reply.status === 200))
      .catch(() => setAuthoring(false));
  }, []);
  const nav = authoring ? [...NAV, ...AUTHORING] : NAV;

  return (
    <div className="flex h-dvh">
      <nav
        aria-label="Workbench"
        className="flex w-56 shrink-0 flex-col gap-1 border-border border-r p-3"
      >
        <div className="px-2 pt-1 pb-4">
          <p className="font-semibold text-sm">stateway</p>
          <p className="text-muted-foreground text-xs">Workbench</p>
        </div>
        {nav.map(({ to, label, icon: Icon }) => (
          <NavLink
            key={to}
            to={to}
            end
            className={({ isActive }) =>
              cn(
                'flex items-center gap-2 rounded-lg px-2 py-1.5 text-sm hover:bg-muted',
                isActive && 'current-item',
              )
            }
          >
            <Icon className="size-4" aria-hidden />
            {label}
          </NavLink>
        ))}
      </nav>
      <main className="flex min-w-0 flex-1 flex-col p-6">
        <Outlet />
      </main>
    </div>
  );
}
