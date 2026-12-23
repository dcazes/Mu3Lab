import { type AnchorHTMLAttributes, type MouseEvent, useSyncExternalStore } from 'react';

const REDIRECTS: Record<string, string> = {
  '/connections': '/settings/ai',
  '/connections/providers': '/settings/ai-providers',
  '/connections/mcp': '/settings/integrations',
  '/security': '/settings/backups',
  '/security/identity': '/settings/sign-in',
  '/security/backups': '/settings/backups',
  // Security & backups became Backups (2026-11-27); its audit log is on Activity.
  '/settings/security': '/settings/backups',
  '/system': '/settings/system',
  '/system/diagnostics': '/settings/system',
  // The phone's own index until 2026-12-23; now the front page on every screen.
  '/settings/menu': '/settings',
};

// One page at a time may hold the way out (Home while its board has unsaved changes): it returns
// false to stay, and navigates itself later if the person agrees.
let leaveGuard: ((to: string) => boolean) | null = null;
let current = window.location.pathname;

export function setLeaveGuard(guard: ((to: string) => boolean) | null) {
  leaveGuard = guard;
}

// Registered when this module loads, before any page listens, so a refused Back reaches no page.
window.addEventListener('popstate', (event) => {
  const to = window.location.pathname;
  if (to !== current && leaveGuard && !leaveGuard(resolvePath(to))) {
    event.stopImmediatePropagation();
    window.history.pushState(window.history.state, '', current);
    return;
  }
  current = to;
});

function subscribe(onChange: () => void) {
  window.addEventListener('popstate', onChange);
  return () => window.removeEventListener('popstate', onChange);
}

export function navigate(path: string, { replace = false } = {}) {
  if (leaveGuard && resolvePath(path) !== resolvePath(window.location.pathname) && !leaveGuard(resolvePath(path)))
    return;
  current = path;
  // Each page remembers the page it was opened from, so its way back can lead there.
  if (replace) window.history.replaceState(window.history.state, '', path);
  else window.history.pushState({ from: resolvePath(window.location.pathname) }, '', path);
  window.dispatchEvent(new PopStateEvent('popstate'));
  window.scrollTo({ top: 0 });
}

export function resolvePath(path: string): string {
  const trimmed = path.length > 1 ? path.replace(/\/+$/, '') : path;
  return REDIRECTS[trimmed] || trimmed;
}

/** The page this one was opened from inside the dashboard; empty when it was opened directly. */
export function cameFrom(): string {
  const state: unknown = window.history.state;
  return state && typeof state === 'object' && 'from' in state && typeof state.from === 'string' ? state.from : '';
}

export function usePath(): string {
  const path = useSyncExternalStore(subscribe, () => window.location.pathname);
  return resolvePath(path);
}

export function Link({ to, onClick, ...props }: AnchorHTMLAttributes<HTMLAnchorElement> & { to: string }) {
  const handle = (event: MouseEvent<HTMLAnchorElement>) => {
    onClick?.(event);
    if (event.defaultPrevented || event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
    event.preventDefault();
    navigate(to);
  };
  return <a href={to} onClick={handle} {...props} />;
}
