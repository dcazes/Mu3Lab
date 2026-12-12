import {
  CalendarDays,
  Home,
  LayoutGrid,
  type LucideIcon,
  MessageSquare,
  PanelLeftClose,
  PanelLeftOpen,
  Search,
  Settings,
  Users,
} from 'lucide-react';
import { useState, useSyncExternalStore } from 'react';
import { Dot } from '../components/Status';
import { MachineSwitcher } from '../features/machines/MachineSwitcher';
import { displayName, notAnswering, STATE } from '../features/machines/machineText';
import { useHomeNotices } from '../features/home/warnings';
import { Link, usePath } from '../lib/router';
import { needsAttention } from '../lib/services';
import type { ThemePreference } from '../lib/theme';
import { useDashboard, useMachine } from '../state/dashboard';
import { AlertsBell } from './AlertsBell';
import { UserMenu } from './UserMenu';

export const NAV: { label: string; to: string; icon: LucideIcon; match: (path: string) => boolean }[] = [
  { label: 'Home', to: '/', icon: Home, match: (path) => path === '/' },
  { label: 'Apps', to: '/apps', icon: LayoutGrid, match: (path) => path.startsWith('/apps') },
  { label: 'Calendar', to: '/calendar', icon: CalendarDays, match: (path) => path === '/calendar' },
  { label: 'People', to: '/people', icon: Users, match: (path) => path.startsWith('/people') },
  { label: 'Chat', to: '/chat', icon: MessageSquare, match: (path) => path.startsWith('/chat') },
  { label: 'Settings', to: '/settings/ai', icon: Settings, match: (path) => path.startsWith('/settings') },
];

const COLLAPSED_KEY = 'mu3lab.sidebarCollapsed';

/**
 * Whether the menu is folded to icons: as the person last left it (remembered on this browser),
 * except on Chat, where it folds by itself so the chat app's own menu has room. Opening it on
 * Chat lasts until they leave Chat.
 */
// A page can ask for the sidebar's width for a while (Home's edit panel); the person's own choice is kept.
let roomRequested = false;
// The person opened the sidebar while it was lent: do not fold it again until the next request.
let roomDeclined = false;
const roomListeners = new Set<() => void>();

/** Fold (or give back) the sidebar for a page; false when the person kept it open this time. */
export function requestSidebarRoom(on: boolean) {
  if (on && roomDeclined) return false;
  if (roomRequested !== on) {
    roomRequested = on;
    roomListeners.forEach((listener) => listener());
  }
  return true;
}

/** A new borrowing (Home's edit panel opening again) may fold the sidebar even if it was opened last time. */
export function resetSidebarRoom() {
  roomDeclined = false;
}

/** Called when the sidebar is folded or given back, so a page can lay itself out again. */
export function subscribeRoom(listener: () => void) {
  roomListeners.add(listener);
  return () => {
    roomListeners.delete(listener);
  };
}

export function useSidebarCollapsed(path: string) {
  const room = useSyncExternalStore(subscribeRoom, () => roomRequested);
  const [saved, setSaved] = useState(() => {
    try {
      return localStorage.getItem(COLLAPSED_KEY) === '1';
    } catch {
      return false;
    }
  });
  const onChat = path.startsWith('/chat');
  const [openOnChat, setOpenOnChat] = useState(false);
  // Leaving or entering Chat forgets an opening made there.
  const [wasOnChat, setWasOnChat] = useState(onChat);
  if (wasOnChat !== onChat) {
    setWasOnChat(onChat);
    setOpenOnChat(false);
  }
  const chosen = onChat ? !openOnChat : saved;
  const collapsed = chosen || room;
  const toggle = () => {
    // Folded only for a page that borrowed the room: opening it gives the room back, nothing saved.
    if (room && !chosen) {
      requestSidebarRoom(false);
      roomDeclined = true;
      return;
    }
    if (onChat) {
      setOpenOnChat(collapsed);
      return;
    }
    setSaved(!saved);
    try {
      localStorage.setItem(COLLAPSED_KEY, saved ? '0' : '1');
    } catch {
      // Storage can be unavailable; the choice lasts until the page reloads.
    }
  };
  return [collapsed, toggle] as const;
}

export function Sidebar({
  openSearch,
  theme,
  setTheme,
  collapsed,
  toggle,
}: {
  openSearch: () => void;
  theme: ThemePreference;
  setTheme: (theme: ThemePreference) => void;
  collapsed: boolean;
  toggle: () => void;
}) {
  const path = usePath();
  const { data } = useDashboard();
  const issues = data.services.services.filter(needsAttention).length;
  // The same warnings Home lists, so this never says "normal" while Home shows a problem.
  const warnings = useHomeNotices().count;
  // Folded, each label stays for screen readers and shows on hover.
  const label = (text: string) => <span className={collapsed ? 'sr-only' : undefined}>{text}</span>;
  const hint = (text: string) => (collapsed ? text : undefined);
  // The warning count covers every machine; with several, the selected one's own state shows too.
  const { current, many } = useMachine();
  const silent = (data.machines ?? []).find(notAnswering);
  const away = many && current.state !== 'on';
  // Asleep on purpose is grey (the Tone Rule); a warning or a machine that stopped answering is amber.
  const resting = away && (current.state === 'asleep' || current.state === 'going_to_sleep');
  const health = warnings
    ? `${warnings} ${warnings === 1 ? 'thing needs' : 'things need'} attention`
    : silent
      ? `${displayName(silent.name)} not answering`
      : away
        ? `${displayName(current.name)}: ${(STATE[current.state]?.label ?? current.state).toLowerCase()}`
        : 'All systems normal';
  const healthTo = warnings ? '/' : silent ? `/settings/machine/${encodeURIComponent(silent.id)}` : '/settings/system';
  return (
    <aside className={`sidebar${collapsed ? ' is-collapsed' : ''}`}>
      <div className="sidebar-top">
        <Link to="/" className="brand" title={hint('Home')}>
          <span className="brand-mark" aria-hidden={collapsed}>
            μ
          </span>
          {collapsed ? (
            <span className="sr-only">Mu3Lab</span>
          ) : (
            <span className="brand-text">
              <b>Mu3Lab</b>
              <small>{data.system.tailnet_dns_name || 'Private cloud'}</small>
            </span>
          )}
        </Link>
        <button
          type="button"
          className="btn btn-ghost btn-sm btn-icon sidebar-toggle"
          aria-label={collapsed ? 'Expand menu' : 'Collapse menu'}
          aria-expanded={!collapsed}
          title={collapsed ? 'Expand menu' : 'Collapse menu'}
          onClick={toggle}
        >
          {collapsed ? <PanelLeftOpen /> : <PanelLeftClose />}
        </button>
      </div>
      <MachineSwitcher compact={collapsed} />
      <button type="button" className="search-trigger" onClick={openSearch} title={hint('Search')}>
        <Search />
        {label('Search')}
        {!collapsed && <kbd>{navigator.platform?.toLowerCase().includes('mac') ? '⌘K' : 'Ctrl K'}</kbd>}
      </button>
      <nav className="nav" aria-label="Main">
        {NAV.map(({ label: name, to, icon: Icon, match }) => (
          <Link
            key={to}
            to={to}
            className={match(path) ? 'active' : ''}
            aria-current={match(path) ? 'page' : undefined}
            title={hint(name)}
          >
            <Icon />
            {label(name)}
            {name === 'Apps' && issues > 0 && (
              <span className="nav-count" aria-label={`${issues} need attention`}>
                {issues}
              </span>
            )}
          </Link>
        ))}
      </nav>
      <div className="sidebar-footer">
        <div className="sidebar-status">
          <Link to={healthTo} className="system-pill" title={hint(health)}>
            <Dot tone={warnings || silent || (away && !resting) ? 'amber' : resting ? 'gray' : 'green'} />
            {label(health)}
          </Link>
          <AlertsBell placement="up" />
        </div>
        <UserMenu theme={theme} setTheme={setTheme} compact={collapsed} />
      </div>
    </aside>
  );
}

export function MobileBar({
  openSearch,
  theme,
  setTheme,
}: {
  openSearch: () => void;
  theme: ThemePreference;
  setTheme: (theme: ThemePreference) => void;
}) {
  const path = usePath();
  return (
    <>
      <header className="mobile-top">
        <Link to="/" className="brand" aria-label="Mu3Lab home">
          <span className="brand-mark">μ</span>
          <b>Mu3Lab</b>
        </Link>
        <MachineSwitcher compact={false} />
        <span className="mobile-top-actions">
          <AlertsBell placement="down" />
          <button type="button" className="btn btn-ghost btn-md btn-icon" aria-label="Search" onClick={openSearch}>
            <Search />
          </button>
          <UserMenu theme={theme} setTheme={setTheme} compact />
        </span>
      </header>
      <nav className="mobile-tabs" aria-label="Main">
        {NAV.map(({ label, to, icon: Icon, match }) => (
          <Link
            key={to}
            // On a phone, Settings opens its grouped index (SettingsPage's SETTINGS_INDEX), not one page.
            to={to.startsWith('/settings') ? '/settings/menu' : to}
            className={match(path) ? 'active' : ''}
            aria-current={match(path) ? 'page' : undefined}
          >
            <Icon />
            <span>{label}</span>
          </Link>
        ))}
      </nav>
    </>
  );
}
