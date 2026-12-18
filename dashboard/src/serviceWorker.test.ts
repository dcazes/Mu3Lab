import { readFileSync } from 'node:fs';
import { describe, expect, it, vi } from 'vitest';

/** Runs public/sw.js against a fake service worker scope and cache storage. */
function load(release: string, existing: string[], page = '<html></html>') {
  const listeners: Record<string, (event: unknown) => void> = {};
  const stores = new Map<string, Map<string, Response>>(existing.map((name) => [name, new Map()]));
  const caches = {
    keys: async () => [...stores.keys()],
    delete: async (name: string) => stores.delete(name),
    open: async (name: string) => {
      if (!stores.has(name)) stores.set(name, new Map());
      const store = stores.get(name)!;
      return {
        // The fake server answers '/' with the page and anything else with a stand-in file.
        addAll: async (paths: string[]) =>
          paths.forEach((path) => store.set(path, new Response(path === '/' ? page : 'file'))),
        match: async (path: string) => store.get(path)?.clone(),
        put: async (request: Request | string, response: Response) =>
          void store.set(typeof request === 'string' ? request : new URL(request.url).pathname, response),
      };
    },
    match: async () => undefined,
  };
  const scope = {
    location: new URL(`https://host.ts.net/sw.js?release=${release}`),
    addEventListener: (type: string, listener: (event: unknown) => void) => (listeners[type] = listener),
    skipWaiting: async () => undefined,
    clients: { claim: async () => undefined },
  };
  // Response.type is 'default' in Node; a same-origin browser response is 'basic'.
  const fetchMock = vi.fn(async () => Object.defineProperty(new Response('asset'), 'type', { value: 'basic' }));
  new Function('self', 'caches', 'fetch', readFileSync('public/sw.js', 'utf8'))(scope, caches, fetchMock);
  return { listeners, stores };
}

describe('service worker (review R24)', () => {
  it("each release has its own cache and activating it deletes the last release's", async () => {
    const { listeners, stores } = load('index-NEW.js', ['mu3lab-shell-v1', 'mu3lab-shell-index-OLD.js']);
    const pending: Promise<unknown>[] = [];
    listeners.install({ waitUntil: (work: Promise<unknown>) => pending.push(work) });
    listeners.activate({ waitUntil: (work: Promise<unknown>) => pending.push(work) });
    await Promise.all(pending);
    expect([...stores.keys()]).toEqual(['mu3lab-shell-index-NEW.js']);
  });

  it("keeps the page's own script and styles, so the offline screen can show before a second visit", async () => {
    const page =
      '<link rel="icon" href="/icons/icon.svg" /><script type="module" crossorigin src="/assets/index-AbC.js"></script>' +
      '<link rel="stylesheet" crossorigin href="/assets/index-DeF.css">';
    const { listeners, stores } = load('index-AbC.js', [], page);
    const pending: Promise<unknown>[] = [];
    listeners.install({ waitUntil: (work: Promise<unknown>) => pending.push(work) });
    await Promise.all(pending);
    expect([...stores.get('mu3lab-shell-index-AbC.js')!.keys()]).toEqual([
      '/',
      '/manifest.webmanifest',
      '/icons/icon.svg',
      '/icons/icon-192.png',
      '/assets/index-AbC.js',
      '/assets/index-DeF.css',
    ]);
  });

  it('keeps itself alive until a fetched asset is in the cache', async () => {
    const { listeners, stores } = load('index-NEW.js', []);
    const kept: Promise<unknown>[] = [];
    let answered: Promise<Response> | undefined;
    listeners.fetch({
      request: new Request('https://host.ts.net/assets/calendar-1a2b.js'),
      respondWith: (response: Promise<Response>) => (answered = response),
      waitUntil: (work: Promise<unknown>) => kept.push(work),
    });
    await answered;
    expect(kept).toHaveLength(1);
    await Promise.all(kept);
    expect([...stores.get('mu3lab-shell-index-NEW.js')!.keys()]).toEqual(['/assets/calendar-1a2b.js']);
  });
});

/** public/sw.js with a fake registration and window list, for its notification handlers. */
function loadPush(windows: { url: string; focus: () => Promise<unknown>; navigate: (url: string) => unknown }[]) {
  const listeners: Record<string, (event: unknown) => void> = {};
  const shown: { title: string; options: NotificationOptions }[] = [];
  const opened: string[] = [];
  const scope = {
    location: new URL('https://host.ts.net/sw.js?release=x'),
    addEventListener: (type: string, listener: (event: unknown) => void) => (listeners[type] = listener),
    registration: {
      showNotification: async (title: string, options: NotificationOptions) => void shown.push({ title, options }),
    },
    clients: {
      matchAll: async () => windows,
      openWindow: async (url: string) => void opened.push(url),
    },
  };
  new Function('self', 'caches', 'fetch', readFileSync('public/sw.js', 'utf8'))(scope, {}, vi.fn());
  return { listeners, shown, opened };
}

describe('service worker notifications', () => {
  it('shows an alert with its tag, so a newer one replaces it', async () => {
    const { listeners, shown } = loadPush([]);
    const pending: Promise<unknown>[] = [];
    const payload = { title: 'Storage is almost full', body: '5 GB left.', url: '/settings/storage', tag: 'storage:x' };
    listeners.push({ data: { json: () => payload }, waitUntil: (work: Promise<unknown>) => pending.push(work) });
    await Promise.all(pending);
    expect(shown).toEqual([
      {
        title: 'Storage is almost full',
        options: expect.objectContaining({ body: '5 GB left.', tag: 'storage:x', data: { url: '/settings/storage' } }),
      },
    ]);
  });

  it('opens the alert’s page in the Mu3Lab window already open, else a new one', async () => {
    const navigate = vi.fn();
    const focus = vi.fn(async () => undefined);
    const click = (url: string) => ({
      notification: { close: vi.fn(), data: { url } },
      waitUntil: (work: Promise<unknown>) => pending.push(work),
    });
    const pending: Promise<unknown>[] = [];
    const withWindow = loadPush([{ url: 'https://host.ts.net/apps', focus, navigate }]);
    withWindow.listeners.notificationclick(click('/settings/backups'));
    await Promise.all(pending);
    expect(focus).toHaveBeenCalled();
    expect(navigate).toHaveBeenCalledWith('https://host.ts.net/settings/backups');
    const outside = loadPush([]);
    outside.listeners.notificationclick(click('https://login.tailscale.com/admin/machines'));
    await Promise.all(pending);
    expect(outside.opened).toEqual(['https://login.tailscale.com/admin/machines']);
  });
});
