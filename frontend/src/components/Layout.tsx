import { useEffect } from 'react';
import { NavLink, Outlet, useLocation } from 'react-router';
import { usePulse } from '../state';
import { cx, ErrorState, focusRing, Icon, Loading, Page } from './ui';

const NAV = [
  { to: '/', label: 'Weekly Pulse', icon: 'article' },
  { to: '/themes', label: 'Themes', icon: 'category' },
  { to: '/history', label: 'History', icon: 'history' },
  { to: '/pipeline', label: 'Pipeline', icon: 'account_tree' },
  { to: '/settings', label: 'Settings', icon: 'settings' },
] as const;

export function Layout() {
  const { list, error, link, job } = usePulse();
  const { pathname } = useLocation();
  useEffect(() => {
    window.scrollTo(0, 0);
  }, [pathname]);
  return (
    <div className="min-h-screen flex flex-col md:flex-row">
      <aside className="md:w-60 shrink-0 bg-surface-page border-b md:border-b-0 md:border-r border-outline-variant flex flex-col justify-between md:sticky md:top-0 md:h-screen p-4 md:p-5">
        <div className="flex flex-col gap-4 md:gap-6">
          <div className="flex items-center gap-3 px-2">
            <div className="w-8 h-8 rounded-sm bg-groww-green flex items-center justify-center shrink-0" aria-hidden="true">
              <Icon name="monitoring" className="text-on-primary-container text-headline-sm" />
            </div>
            <div>
              <div className="font-headline text-title-md text-on-surface">Groww Weekly Pulse</div>
              <div className="font-label text-label-sm text-on-surface-muted">Play Store Digest</div>
            </div>
          </div>
          <nav aria-label="Primary" className="flex md:flex-col gap-1 overflow-x-auto">
            {NAV.map((item) => (
              <NavLink
                key={item.to}
                to={link(item.to)}
                end={item.to === '/'}
                className={({ isActive }) =>
                  cx(
                    'flex items-center gap-3 px-3 py-2.5 rounded-sm font-label text-label-lg whitespace-nowrap transition-colors duration-state-change',
                    focusRing,
                    isActive
                      ? 'bg-surface text-on-surface shadow-card ring-1 ring-tray-line'
                      : 'text-on-surface-variant hover:bg-tray hover:text-on-surface',
                  )
                }
              >
                <Icon name={item.icon} className="text-headline-sm" />
                <span>{item.label}</span>
                {item.to === '/pipeline' && job?.state === 'running' && (
                  <span className="ml-auto w-2 h-2 rounded-full bg-groww-green" aria-label="Pipeline running" />
                )}
              </NavLink>
            ))}
          </nav>
        </div>
        <div className="hidden md:flex bg-tray rounded-sm px-3 py-2.5 items-center gap-2.5">
          <Icon name="schedule" className="text-body-lg text-on-surface-variant" />
          <span className="font-label text-label-md text-on-surface-variant">
            {list?.scheduler ? 'Schedule' : 'Planned schedule'}: {list?.schedule ?? 'Monday 09:00 IST'}
          </span>
        </div>
      </aside>
      {list ? (
        <Outlet />
      ) : (
        <Page title="Groww Weekly Pulse">{error ? <ErrorState message={error} /> : <Loading />}</Page>
      )}
    </div>
  );
}
