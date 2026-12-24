import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../api';
import { errorText } from './format';
import { clearMemory, keep, openMemory } from './memory';

export interface ApiState<T> {
  data: T | null;
  error: string;
  loading: boolean;
  /** When the server gave ``data`` (milliseconds); 0 while there is none. */
  at: number;
  reload: () => Promise<T | undefined>;
}

// The last answer for each path, so a page opened again (Home after Apps) draws at once from it
// and then refreshes quietly, instead of starting blank. What Home shows is written down too
// (memory.ts), so that holds after a reload. The oldest answers go first past the limit.
const remembered = new Map<string, { data: unknown; at: number }>();
const REMEMBER_LIMIT = 300;

export function remember(path: string, data: unknown) {
  const at = Date.now();
  remembered.delete(path);
  remembered.set(path, { data, at });
  if (remembered.size > REMEMBER_LIMIT) remembered.delete(remembered.keys().next().value as string);
  keep(path, data, at);
}

/** The last answer for a path, if there is one. */
export function recalled<T>(path: string | null): T | null {
  return ((path !== null && remembered.get(path)?.data) || null) as T | null;
}

const recalledAt = (path: string | null) => (path !== null && remembered.get(path)?.at) || 0;

/** Bring back what this device remembers for the person signed in; anything newer here already stays. */
export async function restoreApiAnswers(person: string) {
  for (const { path, data, at } of await openMemory(person))
    if (recalledAt(path) < at) remembered.set(path, { data, at });
}

/** Forget every remembered answer on this page (the session ended, and between tests). */
export function forgetApiAnswers() {
  remembered.clear();
}

/** Forget them on this device too (signing out). */
export async function eraseApiAnswers() {
  forgetApiAnswers();
  await clearMemory();
}

/**
 * An answer outside a component: the remembered one at once when there is one, with a fresh one asked
 * for behind it (``changed`` runs if it differs); otherwise the server's.
 */
export async function apiRemembered<T>(path: string, changed: () => void): Promise<T> {
  const last = recalled<T>(path);
  const ask = api<T>(path).then((data) => {
    remember(path, data);
    return data;
  });
  if (last === null) return ask;
  void ask.then((data) => JSON.stringify(data) !== JSON.stringify(last) && changed()).catch(() => undefined);
  return last;
}

// A timer leaves a request under way alone for this long. The server finishes work it was asked for even
// when the page stops waiting, so asking again sooner than it can answer would only pile work up there.
const STUCK_AFTER = 30_000;

interface Loaded<T> {
  path: string | null;
  data: T | null;
  error: string;
  loading: boolean;
  at: number;
}

/**
 * Fetch a JSON resource, and again whenever the tab comes back into view.
 *
 * ``interval`` re-polls while the tab is visible, once the last request was answered. Give a function to poll only
 * while something is in progress: it receives the latest data and returns the
 * delay, or 0 to stop until the data changes again.
 *
 * What it returns always belongs to the current path: switching from one app
 * to another never shows the first app's data as the second's, and a request
 * for a path no longer shown is aborted (review R22).
 *
 * A path asked for before starts from its last answer (``loading`` false) while
 * the fresh one is on its way, so coming back to a page never waits on it. ``fresh``: an answer
 * younger than this many milliseconds is not asked for again on opening.
 */
export function useApi<T>(
  path: string | null,
  { interval = 0, fresh = 0 }: { interval?: number | ((data: T | null) => number); fresh?: number } = {},
): ApiState<T> {
  const [loaded, setLoaded] = useState<Loaded<T>>(() => {
    const data = recalled<T>(path);
    return { path, data, error: '', loading: Boolean(path) && data === null, at: recalledAt(path) };
  });
  // Only the newest request may update state, so a slow old response never wins.
  const latest = useRef(0);
  const running = useRef<{ controller: AbortController; since: number } | null>(null);

  const reload = useCallback(async () => {
    if (!path) return;
    const request = ++latest.current;
    running.current?.controller.abort();
    const controller = new AbortController();
    running.current = { controller, since: Date.now() };
    try {
      const result = await api<T>(path, controller.signal);
      if (request !== latest.current) return;
      remember(path, result);
      setLoaded({ path, data: result, error: '', loading: false, at: Date.now() });
      return result;
    } catch (cause) {
      if (request === latest.current && !controller.signal.aborted)
        setLoaded((previous) => ({
          path,
          data: previous.path === path ? previous.data : recalled<T>(path),
          error: errorText(cause),
          loading: false,
          at: previous.path === path ? previous.at : recalledAt(path),
        }));
    } finally {
      if (request === latest.current) running.current = null;
    }
  }, [path]);

  useEffect(() => {
    if (!path) return;
    // Loading a resource is synchronization with an external system.
    if (!fresh || Date.now() - recalledAt(path) > fresh) void reload();
    // Coming back to the tab shows what changed meanwhile, without polling while it was hidden.
    const shown = () => {
      if (document.visibilityState === 'visible') void reload();
    };
    document.addEventListener('visibilitychange', shown);
    return () => {
      document.removeEventListener('visibilitychange', shown);
      // Whatever is still on its way belongs to a path no longer shown.
      latest.current += 1;
      running.current?.controller.abort();
      running.current = null;
    };
  }, [path, reload, fresh]);

  const current = loaded.path === path ? loaded.data : recalled<T>(path);
  const delay = typeof interval === 'function' ? interval(current) : interval;
  useEffect(() => {
    if (!path || !delay) return;
    const timer = window.setInterval(() => {
      if (running.current && Date.now() - running.current.since < STUCK_AFTER) return;
      if (document.visibilityState === 'visible') void reload();
    }, delay);
    return () => window.clearInterval(timer);
  }, [path, delay, reload]);

  if (loaded.path !== path) {
    const data = recalled<T>(path);
    return { data, error: '', loading: Boolean(path) && data === null, at: recalledAt(path), reload };
  }
  return { data: loaded.data, error: loaded.error, loading: loaded.loading, at: loaded.at, reload };
}
