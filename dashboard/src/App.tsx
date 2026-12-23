import { lazy, Suspense, useEffect, useLayoutEffect, useState } from 'react';
import { Toaster } from 'sonner';
import { ConfirmProvider } from './components/Dialog';
import { LifecycleProvider } from './features/apps/lifecycle';
import { AsleepPage } from './features/machines/AsleepPage';
import { WakeProvider } from './features/machines/wake';
import { EmptyState } from './components/Layout';
import { LinkButton } from './components/Button';
import { AppDetailPage } from './features/apps/AppDetailPage';
import { AppsPage } from './features/apps/AppsPage';
import { ChatPage } from './features/chat/ChatPage';
import { HomePage } from './features/home/HomePage';
import { navigate, usePath } from './lib/router';
import { refreshSubscription } from './lib/push';
import { loadAppearance, useAppearance, useTheme } from './lib/theme';
import { CommandPalette } from './shell/CommandPalette';
import { PageBoundary } from './shell/PageBoundary';
import { MakeHomeOverlay, useMoveWatch, useMoving } from './shell/MakeHomeOverlay';
import { PowerOverlay, useTurningOff } from './shell/PowerOverlay';
import { MobileBar, NAV, Sidebar, useSidebarCollapsed } from './shell/Sidebar';
import { LoadingScreen, OfflineScreen, ServerErrorScreen, SignedOutScreen } from './shell/StatusScreens';
import { DashboardProvider, useDashboard, useDashboardLoader } from './state/dashboard';

// The worker re-checks every five minutes while idle; older than the server's limit means it stopped.
const STATUS_STALE_MS = 10 * 60 * 1000;

// Heavier pages load after Home so it opens quickly; preloadPages fetches them soon after.
const loadCalendar = () => import('./features/calendar/CalendarPage');
const loadSettings = () => import('./features/settings/SettingsPage');
const loadPeople = () => import('./features/people/PeoplePage');
const CalendarPage = lazy(() => loadCalendar().then((m) => ({ default: m.CalendarPage })));
const SettingsPage = lazy(() => loadSettings().then((m) => ({ default: m.SettingsPage })));
const PeoplePage = lazy(() => loadPeople().then((m) => ({ default: m.PeoplePage })));

// Pages that moved: Sharing and Settings, People are now the one People page.
const MOVED: Record<string, string> = {
  '/sharing': '/people',
  '/sharing/send': '/people/send',
  '/settings/people': '/people',
};

function Moved({ to }: { to: string }) {
  useEffect(() => {
    navigate(to, { replace: true });
  }, [to]);
  return null;
}

/** Fetch the lazy pages' code in the background, so opening one never flashes an empty page. */
function preloadPages() {
  const timer = window.setTimeout(() => {
    void loadCalendar();
    void loadSettings();
    void loadPeople();
  }, 2000);
  return () => window.clearTimeout(timer);
}

/** The theme's backdrop behind a page, softened toward the page colour so text on it stays easy to read. */
function PageBackdrop() {
  const backdrop = useAppearance().resolved.theme.backdrop;
  if (!backdrop) return null;
  return (
    <div className="board-backdrop page-backdrop" aria-hidden>
      <div className={`board-backdrop-image is-${backdrop}`} />
      <div className="board-backdrop-dim" />
    </div>
  );
}

export function Routes() {
  const path = usePath();
  const { data } = useDashboard();
  if (path === '/') return <HomePage />;
  if (path === '/apps' || path === '/apps/discover') return <AppsPage discover={path === '/apps/discover'} />;
  const app = path.match(/^\/apps\/([^/]+)(?:\/([^/]+))?$/);
  if (app && data.services.services.some((service) => service.id === app[1]))
    return <AppDetailPage id={app[1]} tab={app[2] || 'overview'} />;
  if (path === '/chat') return <ChatPage />;
  if (path === '/calendar') return <CalendarPage />;
  if (path === '/people' || path === '/people/send') return <PeoplePage />;
  const asleep = path.match(/^\/asleep\/([^/]+)$/);
  if (asleep) return <AsleepPage id={decodeURIComponent(asleep[1])} />;
  if (MOVED[path]) return <Moved to={MOVED[path]} />;
  if (path === '/settings') return <SettingsPage />;
  const settings = path.match(/^\/settings\/([^/]+)(?:\/([^/]+))?$/);
  if (settings && (!settings[2] || settings[1] === 'machine'))
    return <SettingsPage section={settings[1]} id={settings[2]} />;
  return (
    <EmptyState page title="Page not found" action={<LinkButton to="/">Go home</LinkButton>}>
      This page doesn’t exist in Mu3Lab.
    </EmptyState>
  );
}

function Shell() {
  const { data, connection, errorStatus, failedSources, refresh } = useDashboard();
  useEffect(preloadPages, []);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 30000);
    return () => window.clearInterval(timer);
  }, []);
  const observed = Date.parse(data.services.observed_at || '');
  // While nobody is busy the worker checks every five minutes, so only older than that is out of date.
  const statusStale = !Number.isFinite(observed) || now - observed > STATUS_STALE_MS;
  const { preference, setPreference } = useTheme();
  const [searchOpen, setSearchOpen] = useState(false);
  const path = usePath();
  // A name for every route; a page's own header makes it more precise (it runs after this).
  useLayoutEffect(() => {
    const page = NAV.find((item) => item.match(path));
    document.title = page ? `${page.label} · Mu3Lab` : 'Mu3Lab';
  }, [path]);
  const [collapsed, toggleSidebar] = useSidebarCollapsed(path);
  const turningOff = useTurningOff();
  const moving = useMoving();
  useMoveWatch(connection === 'online');
  // The person's look, saved with them, once someone is signed in.
  useEffect(() => {
    if (connection !== 'online') return;
    loadAppearance();
    // A browser may have renewed its notification address since last time.
    void refreshSubscription();
  }, [connection]);
  if (turningOff) return <PowerOverlay />;
  if (moving) return <MakeHomeOverlay />;
  if (connection === 'connecting') return <LoadingScreen />;
  if (connection === 'offline') return <OfflineScreen retry={() => void refresh()} />;
  if (connection === 'server_error') return <ServerErrorScreen status={errorStatus} retry={() => void refresh()} />;
  if (connection === 'signed_out') return <SignedOutScreen />;
  return (
    <div className={`shell${collapsed ? ' sidebar-collapsed' : ''}`}>
      <a
        href="#main"
        className="skip-link"
        onClick={(event) => {
          event.preventDefault();
          document.getElementById('main')?.focus();
        }}
      >
        Skip to content
      </a>
      <Sidebar
        openSearch={() => setSearchOpen(true)}
        theme={preference}
        setTheme={setPreference}
        collapsed={collapsed}
        toggle={toggleSidebar}
      />
      <MobileBar openSearch={() => setSearchOpen(true)} theme={preference} setTheme={setPreference} />
      {/* Home draws its own board's backdrop; chat fills the window. */}
      {path !== '/' && path !== '/chat' && <PageBackdrop />}
      {/* Chat fills the window edge to edge; Home's board fills its width. */}
      <main
        id="main"
        tabIndex={-1}
        className={path === '/chat' ? 'main main-full' : path === '/' ? 'main main-wide' : 'main'}
      >
        <div className="main-inner">
          {(statusStale || Boolean(failedSources?.length)) && (
            <p className="stale-note" role="status">
              {statusStale
                ? 'Status may be out of date.'
                : 'Some information could not be refreshed and may be out of date.'}{' '}
              <button type="button" className="link-button" onClick={() => void refresh()}>
                Try again
              </button>
            </p>
          )}
          {/* A page that fails shows its own problem screen; the sidebar and search keep working. */}
          <PageBoundary path={path}>
            <Suspense fallback={null}>
              <Routes />
            </Suspense>
          </PageBoundary>
        </div>
      </main>
      <CommandPalette open={searchOpen} setOpen={setSearchOpen} setTheme={setPreference} />
      {/* On a phone, toasts sit above the tab bar. */}
      <Toaster position="bottom-right" closeButton duration={4000} theme={preference} mobileOffset={{ bottom: 76 }} />
    </div>
  );
}

export default function App() {
  const dashboard = useDashboardLoader();
  return (
    <DashboardProvider value={dashboard}>
      <ConfirmProvider>
        <LifecycleProvider>
          <WakeProvider>
            <Shell />
          </WakeProvider>
        </LifecycleProvider>
      </ConfirmProvider>
    </DashboardProvider>
  );
}
