import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { Toaster } from 'sonner';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import App from './App';
import { AppDetailPage } from './features/apps/AppDetailPage';
import { AppsPage } from './features/apps/AppsPage';
import { AppStacks } from './features/apps/AppStacks';
import { CalendarPage } from './features/calendar/CalendarPage';
import { HomePage } from './features/home/HomePage';
import { IntegrationsSettings } from './features/settings/IntegrationsSettings';
import { BackupsSettings } from './features/settings/BackupsSettings';
import { SystemSettings } from './features/settings/SystemSettings';
import { resolvePath } from './lib/router';
import { dashboardData, identity, readyUi, renderWithDashboard, service, stubFetch } from './test/fixtures';

beforeEach(() => {
  window.history.pushState({}, '', '/');
  sessionStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const BOARD = {
  ok: true,
  customized: false,
  columns: 12,
  column_choices: [4, 6, 8, 12, 16, 24],
  base_columns: 12,
  placement: 'free',
  widgets: [
    { id: 'weather', kind: 'weather', x: 0, y: 0, w: 6, h: 2, settings: { units: 'celsius' } },
    { id: 'apps', kind: 'apps', x: 6, y: 0, w: 6, h: 2, settings: {} },
  ],
  kinds: ['apps', 'weather', 'calendar', 'stocks', 'ask'].map((kind) => ({
    kind,
    min_w: 3,
    min_h: 2,
    max_w: 12,
    max_h: 8,
    w: 6,
    h: kind === 'ask' ? 4 : 2,
    // The server declares each kind's settings; Stocks has its tickers (ctl/home/home_board.py).
    fields:
      kind === 'stocks'
        ? [{ key: 'symbols', type: 'list' as const, label: 'Ticker symbol', upper: true, max_items: 12 }]
        : [],
  })),
};

describe('Home board', () => {
  const saves = (fetchMock: ReturnType<typeof stubFetch>) =>
    fetchMock.mock.calls
      .filter(([path, init]) => path === '/api/v1/home/board' && init?.method === 'PUT')
      .map(([, init]) => JSON.parse(String(init!.body)).widgets as { kind: string; w: number; h: number }[]);
  /** A server that keeps what is saved. */
  const keeping = (start = BOARD) => {
    let board = start;
    return stubFetch((path, init) => {
      if (path !== '/api/v1/home/board') return {};
      if (init?.method === 'PUT') board = { ...board, widgets: JSON.parse(String(init.body)).widgets };
      return board;
    });
  };

  it('shows the page, and adds a widget from the gallery in the size and with the settings chosen', async () => {
    const fetchMock = keeping();
    const immich = service('immich', 'Immich', 'optional', {
      identity: identity({ launch_url: 'https://host/immich' }),
    });
    renderWithDashboard(<HomePage />, dashboardData([immich]));
    // The Apps widget counts running apps and opens the running everyday ones.
    const apps = await screen.findByRole('article', { name: 'Apps' });
    expect(apps).toHaveTextContent('1 of 1 app running');
    expect(within(apps).getByRole('link', { name: 'Open Immich' })).toHaveAttribute('href', 'https://host/immich');
    // Weather with no place asks for one.
    expect(
      within(screen.getByRole('article', { name: 'Weather' })).getByRole('button', { name: 'Choose a place' }),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Add a widget' }));
    const gallery = screen.getByRole('dialog', { name: 'Add a widget' });
    // Apps belongs on a page once.
    fireEvent.change(within(gallery).getByRole('searchbox'), { target: { value: 'apps' } });
    fireEvent.click(within(gallery).getByRole('button', { name: /^Apps/ }));
    expect(within(gallery).getByRole('button', { name: 'Already on this page' })).toBeDisabled();
    fireEvent.click(within(gallery).getByRole('button', { name: 'All widgets' }));
    fireEvent.change(within(gallery).getByRole('searchbox'), { target: { value: 'stocks' } });
    fireEvent.click(within(gallery).getByRole('button', { name: /^Stocks/ }));
    fireEvent.change(within(gallery).getByRole('textbox', { name: 'Ticker symbol' }), { target: { value: 'aapl' } });
    fireEvent.click(within(gallery).getByRole('button', { name: 'Add' }));
    fireEvent.click(within(gallery).getByRole('radio', { name: 'Wide' }));
    fireEvent.click(within(gallery).getByRole('button', { name: 'Add to this page' }));

    // It is on the page and saved at once: no edit mode, no Done.
    expect(await screen.findByRole('article', { name: 'Stocks' })).toBeInTheDocument();
    await waitFor(() => expect(saves(fetchMock)).toHaveLength(1));
    const [saved] = saves(fetchMock);
    expect(saved.map((widget) => widget.kind)).toEqual(['weather', 'apps', 'stocks']);
    // It takes the first free space: under the two across the top.
    expect(saved[2]).toMatchObject({ x: 0, y: 2, w: 12, h: 2, settings: { symbols: ['AAPL'] } });
  });

  it("removes a widget from its own menu, and Undo's board is the one from before", async () => {
    const fetchMock = keeping();
    renderWithDashboard(
      <>
        <HomePage />
        <Toaster />
      </>,
      dashboardData([]),
    );
    await screen.findByRole('article', { name: 'Weather' });
    fireEvent.click(screen.getByRole('button', { name: 'Weather actions' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Remove' }));
    await waitFor(() => expect(screen.queryByRole('article', { name: 'Weather' })).not.toBeInTheDocument());
    await waitFor(() => expect(saves(fetchMock).map((list) => list.map(({ kind }) => kind))).toEqual([['apps']]));
    fireEvent.click(await screen.findByRole('button', { name: 'Undo' }));
    expect(await screen.findByRole('article', { name: 'Weather' })).toBeInTheDocument();
    await waitFor(() =>
      expect(
        saves(fetchMock)
          .pop()
          ?.map(({ kind }) => kind),
      ).toEqual(['weather', 'apps']),
    );
  });

  it('puts the page back when a change could not be saved', async () => {
    const fetchMock = stubFetch((path, init) => {
      if (path !== '/api/v1/home/board') return {};
      if (init?.method === 'PUT') throw new Error('offline');
      return BOARD;
    });
    renderWithDashboard(<HomePage />, dashboardData([]));
    await screen.findByRole('article', { name: 'Weather' });
    fireEvent.click(screen.getByRole('button', { name: 'Weather actions' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Remove' }));
    expect(screen.queryByRole('article', { name: 'Weather' })).not.toBeInTheDocument();
    expect(await screen.findByRole('article', { name: 'Weather' })).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith('/api/v1/home/board', expect.objectContaining({ method: 'PUT' }));
  });

  it('drops a half-made arrangement on Cancel', async () => {
    const fetchMock = stubFetch((path) => (path === '/api/v1/home/board' ? BOARD : {}));
    renderWithDashboard(<HomePage />, dashboardData([]));
    fireEvent.click(await screen.findByRole('button', { name: 'Arrange' }));
    fireEvent.click(screen.getByRole('button', { name: 'Remove Weather' }));
    expect(screen.queryByRole('article', { name: 'Weather' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    // Something changed, so Cancel asks before throwing it away.
    fireEvent.click(await screen.findByRole('button', { name: 'Throw away changes' }));
    expect(await screen.findByRole('article', { name: 'Weather' })).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalledWith('/api/v1/home/board', expect.objectContaining({ method: 'PUT' }));
  });
});

describe('App stacks', () => {
  it('opens an app with one click, shows details from its menu, and keeps AI & system in one closed group', () => {
    stubFetch(() => ({}));
    const immich = service('immich', 'Immich', 'optional', {
      identity: identity({ launch_url: 'https://host.ts.net:8449/auth/login?autoLaunch=1' }),
      allowed_actions: ['stop', 'restart'],
    });
    const mealie = service('mealie', 'Mealie', 'optional', {
      display_state: 'stopped',
      identity: identity(),
      allowed_actions: ['start'],
    });
    const kopia = service('kopia-ui', 'Kopia backups', 'core', { category: 'system' });
    localStorage.removeItem('mu3lab.homeFolded');
    renderWithDashboard(<AppStacks services={[immich, mealie, kopia]} />, dashboardData([immich, mealie, kopia]));
    // The apps behind the scenes come last, closed.
    const behind = screen.getByRole('button', { name: /AI & system/ });
    expect(behind).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('Kopia backups')).not.toBeInTheDocument();
    fireEvent.click(behind);
    expect(screen.getByText('Kopia backups')).toBeInTheDocument();
    // Everyday apps stay open under their own section.
    expect(screen.getByRole('button', { name: /Productivity/ })).toHaveAttribute('aria-expanded', 'true');

    // A running app's tile is the way in.
    expect(screen.getByRole('link', { name: 'Open Immich' })).toHaveAttribute(
      'href',
      'https://host.ts.net:8449/auth/login?autoLaunch=1',
    );
    fireEvent.click(screen.getByRole('button', { name: 'Immich details' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    let card = screen.getByRole('complementary', { name: 'Immich details' });
    expect(within(card).getByRole('button', { name: 'Stop' })).toBeInTheDocument();
    expect(within(card).getByRole('link', { name: 'All details' })).toHaveAttribute('href', '/apps/immich');
    // The sign-in type is on the app's own page only.
    expect(within(card).queryByText('Sign-in')).not.toBeInTheDocument();

    // A stopped app has nothing to open, so its tile shows the details, with Start.
    fireEvent.click(screen.getByRole('button', { name: 'Mealie: Stopped' }));
    card = screen.getByRole('complementary', { name: 'Mealie details' });
    expect(within(card).queryByRole('link', { name: 'Open' })).not.toBeInTheDocument();
    expect(within(card).getByRole('button', { name: 'Start' })).toBeInTheDocument();
    fireEvent.click(within(card).getByRole('button', { name: 'Close' }));
    expect(screen.queryByRole('complementary')).not.toBeInTheDocument();
  });

  it('filters the Apps page by what needs a look, opening the closed group for what it finds', () => {
    localStorage.removeItem('mu3lab.homeFolded');
    stubFetch(() => ({}));
    const immich = service('immich', 'Immich', 'optional');
    const ollama = service('ollama', 'Ollama', 'core', { category: 'ai', display_state: 'needs_attention' });
    renderWithDashboard(<AppsPage discover={false} />, dashboardData([immich, ollama]));
    expect(screen.queryByText('Ollama')).not.toBeInTheDocument();
    const filter = screen.getByRole('button', { name: 'Need you 1' });
    fireEvent.click(filter);
    expect(filter).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByText('Ollama')).toBeInTheDocument();
    expect(screen.queryByText('Immich')).not.toBeInTheDocument();
    fireEvent.click(filter);
    expect(screen.getByText('Immich')).toBeInTheDocument();
  });

  it('groups a stack, counts what of it runs without naming the stopped apps, and marks chat assistants', () => {
    stubFetch(() => ({}));
    const jellyfin = service('jellyfin', 'Jellyfin', 'optional', { stack: 'torrenting', category: 'media' });
    const qbittorrent = service('qbittorrent', 'qBittorrent', 'optional', { stack: 'torrenting' });
    const radarr = service('radarr', 'Radarr', 'optional', {
      stack: 'torrenting',
      dependencies: ['qbittorrent'],
      display_state: 'stopped',
      allowed_actions: ['start'],
    });
    const immich = service('immich', 'Immich', 'optional', { category: 'media' });
    const data = dashboardData([jellyfin, qbittorrent, radarr, immich]);
    data.chat = {
      ...data.chat,
      assistants: [
        { id: 'immich', name: 'Immich', status: 'ready', detail: 'Available in chat.' },
        { id: 'jellyfin', name: 'Jellyfin', status: 'connector_down', detail: 'Its chat connector is stopped.' },
      ],
    };
    localStorage.removeItem('mu3lab.homeFolded');
    renderWithDashboard(<AppStacks services={[jellyfin, qbittorrent, radarr, immich]} />, data);
    const stack = screen.getByRole('region', { name: 'Torrenting' });
    expect(stack).toHaveTextContent('2 running');
    expect(stack).not.toHaveTextContent('Radarr stopped');
    // The app people open comes first, the helper the others need last.
    expect(
      within(stack)
        .getAllByRole('button', { name: / details$/ })
        .map((more) => more.getAttribute('aria-label')),
    ).toEqual(['Jellyfin details', 'Radarr details', 'qBittorrent details']);
    // A stopped tile is greyed and no taller: its state is a dot, not a line of text.
    const stopped = within(stack).getByRole('button', { name: 'Radarr: Stopped' });
    expect(stopped.parentElement).toHaveClass('is-off');
    expect(stopped).not.toHaveTextContent('Stopped');
    expect(within(stack).getByRole('button', { name: 'Start all' })).toBeInTheDocument();
    expect(screen.getByText('Chat can use this app')).toBeInTheDocument();
    // An assistant chat can't use is not marked on every tile.
    expect(within(stack).queryByText('Chat can use this app')).not.toBeInTheDocument();
  });

  it('opens one System chip on donuts and a sortable list of every app, with core part by part', () => {
    stubFetch(() => ({}));
    const GB = 1024 ** 3;
    const data = dashboardData([
      service('authentik', 'Authentik', 'foundation'),
      service('ollama', 'Ollama', 'core'),
      service('immich', 'Immich', 'optional'),
    ]);
    data.system = {
      ...data.system,
      cpu_percent: 12,
      worker_state: 'failed',
      memory_by_owner: { ollama: 3.5 * GB, immich: 0.5 * GB, core: 1 * GB },
      memory_by_core_part: { authentik: 0.75 * GB, mu3lab: 0.25 * GB },
      disk_usage: {
        measured_at: new Date().toISOString(),
        owners: {
          ollama: { data: 20 * GB, program: 2 * GB },
          immich: { data: 48 * GB, program: 2 * GB },
          unused: { data: 0, program: 4 * GB },
        },
        removed_data: [],
        core_parts: {},
      },
      memory: { total: 16 * GB, used: 10 * GB, percent: 62 },
      disk: { total: 100 * GB, used: 96 * GB, percent: 96 },
    };
    renderWithDashboard(<HomePage />, data);
    // The stopped worker is a Home warning, not a row in the panel; two warnings share one line until opened.
    fireEvent.click(screen.getByRole('button', { name: /things need you/ }));
    expect(screen.getByRole('link', { name: /background worker is failed/ })).toHaveAttribute(
      'href',
      '/settings/system',
    );
    const strip = screen.getByRole('region', { name: 'System status' });
    // Collapsed: one chip with the three figures, real sizes on hover.
    const chip = within(strip).getByRole('button');
    expect(chip).toHaveTextContent('SystemRAM 62% · Disk 96% · CPU 12%');
    expect(chip).toHaveAttribute('title', 'Memory 10.0 GB of 16.0 GB · Disk 4.0 GB free');

    fireEvent.click(chip);
    for (const name of ['Memory: 10.0 GB of 16.0 GB used', 'Disk: 96.0 GB of 100.0 GB used', 'CPU: 12% of 100% used'])
      expect(within(strip).getByRole('img', { name })).toBeInTheDocument();
    const legend = within(strip).getByRole('table');
    const names = () =>
      within(legend)
        .getAllByRole('rowheader')
        .map((cell) => cell.textContent);
    const row = (name: string) =>
      within(legend).getByRole('rowheader', { name }).closest('tr')!.textContent?.replace(/\s+/g, ' ');
    // Biggest memory first; what can be freed, the rest and free always come last.
    expect(names()).toEqual(['Ollama', 'Mu3Lab core', 'Immich', 'Old versions and data', 'Other (not Mu3Lab)', 'Free']);
    expect(row('Ollama')).toBe('Ollama3.5 GB22.0 GB');
    expect(within(legend).getByRole('link', { name: 'Ollama' })).toHaveAttribute('href', '/apps/ollama');
    expect(row('Old versions and data')).toBe('Old versions and data—4.0 GB');
    expect(row('Other (not Mu3Lab)')).toBe('Other (not Mu3Lab)5.0 GB20.0 GB');
    expect(row('Free')).toBe('Free6.0 GB4.0 GB');

    fireEvent.click(within(legend).getByRole('button', { name: 'Disk' }));
    expect(names().slice(0, 3)).toEqual(['Immich', 'Ollama', 'Mu3Lab core']);
    // The same header again: smallest first.
    fireEvent.click(within(legend).getByRole('button', { name: /Disk/ }));
    expect(names().slice(0, 3)).toEqual(['Mu3Lab core', 'Ollama', 'Immich']);

    // Core folds open to its parts, named after their apps.
    const core = within(legend).getByRole('button', { name: 'Mu3Lab core' });
    expect(core).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(core);
    expect(names()).toContain('Authentik');
    expect(names()).toContain('Mu3Lab dashboard and worker');
  });

  it('adds graphics memory to the chip, a donut and a column when the server has an NVIDIA GPU', () => {
    stubFetch(() => ({}));
    const GB = 1024 ** 3;
    const data = dashboardData([service('ollama', 'Ollama', 'core'), service('speaches', 'Speech', 'optional')]);
    data.system = {
      ...data.system,
      cpu_percent: 5,
      memory_by_owner: { ollama: 1 * GB },
      memory: { total: 16 * GB, used: 4 * GB, percent: 25 },
      disk: { total: 100 * GB, used: 50 * GB, percent: 50 },
      // Speech is on the GPU only; the desktop's share is not Mu3Lab's.
      gpu: {
        name: 'RTX 3060',
        total: 12 * GB,
        used: 3 * GB,
        by_owner: { ollama: 2 * GB, speaches: 0.5 * GB },
        by_core_part: {},
      },
    };
    renderWithDashboard(<HomePage />, data);
    const strip = screen.getByRole('region', { name: 'System status' });
    const chip = within(strip).getByRole('button');
    expect(chip).toHaveTextContent('RAM 25% · Disk 50% · CPU 5% · GPU 25%');
    expect(chip.getAttribute('title')).toContain('Graphics memory 3.0 GB of 12.0 GB');
    fireEvent.click(chip);
    expect(within(strip).getByRole('img', { name: 'Graphics memory: 3.0 GB of 12.0 GB used' })).toBeInTheDocument();
    const legend = within(strip).getByRole('table');
    const row = (name: string) =>
      within(legend).getByRole('rowheader', { name }).closest('tr')!.textContent?.replace(/\s+/g, ' ');
    expect(within(legend).getByRole('button', { name: 'Graphics' })).toBeInTheDocument();
    // The memory cell also holds the graphics figure, which shows only where the column doesn't fit.
    expect(row('Speech')).toBe('Speech—512.0 MB graphics—512.0 MB');
    expect(row('Other (not Mu3Lab)')).toContain('512.0 MB');
    expect(row('Free')).toContain('9.0 GB');
  });

  it('surfaces app problems in the attention strip', () => {
    renderWithDashboard(
      <HomePage />,
      dashboardData([service('paperless-ngx', 'Paperless-ngx', 'optional', { display_state: 'needs_attention' })]),
    );
    const strip = screen.getByRole('region', { name: 'Needs you' });
    expect(within(strip).getByText('Paperless-ngx needs attention')).toBeInTheDocument();
  });

  it('points to Updates & power when a setup step failed', () => {
    renderWithDashboard(
      <HomePage />,
      dashboardData([], {
        provisioning: { ok: true, available: true, complete: false, phases: [] },
        core: {
          ok: true,
          ready_to_run: true,
          services: [],
          missing_manifests: [],
          next_action: '',
          current_job: { state: 'failed' } as never,
        },
      }),
    );
    const strip = screen.getByRole('region', { name: 'Needs you' });
    expect(within(strip).getByRole('link', { name: 'Try again: A setup step didn’t finish' })).toHaveAttribute(
      'href',
      '/settings/system',
    );
  });

  it('asks for attention when backups fall behind, linking to Backups', () => {
    renderWithDashboard(
      <HomePage />,
      dashboardData([], {
        backup_attention: [{ key: 'backup-overdue', message: "Mu3Lab's last backup was 9 days ago." }],
      }),
    );
    const strip = screen.getByRole('region', { name: 'Needs you' });
    expect(within(strip).getByText("Mu3Lab's last backup was 9 days ago.")).toBeInTheDocument();
    expect(within(strip).getByRole('link', { name: /Open Backups/ })).toHaveAttribute('href', '/settings/backups');
  });
});

describe('App page', () => {
  it('makes Start the primary action for a stopped app without open or restart', () => {
    stubFetch(() => ({ ok: true, servers: [], summary: {}, policy: '' }));
    const nextcloud = service('nextcloud', 'Nextcloud', 'optional', {
      display_state: 'stopped',
      allowed_actions: ['start'],
      identity: identity(),
    });
    renderWithDashboard(<AppDetailPage id="nextcloud" tab="overview" />, dashboardData([nextcloud]));
    expect(screen.getByRole('button', { name: 'Start' })).toHaveClass('btn-primary');
    expect(screen.queryByRole('link', { name: /Open/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Nextcloud actions' })).not.toBeInTheDocument();
  });

  it('leads back to Home when it was opened from Home, and to Apps otherwise', () => {
    stubFetch(() => ({ ok: true, servers: [], summary: {}, policy: '' }));
    const nextcloud = service('nextcloud', 'Nextcloud', 'optional', { identity: identity() });
    window.history.pushState({ from: '/' }, '', '/apps/nextcloud');
    renderWithDashboard(<AppDetailPage id="nextcloud" tab="overview" />, dashboardData([nextcloud]));
    expect(screen.getByRole('link', { name: 'Home' })).toHaveAttribute('href', '/');
    cleanup();
    window.history.pushState({ from: '/chat' }, '', '/apps/nextcloud');
    renderWithDashboard(<AppDetailPage id="nextcloud" tab="overview" />, dashboardData([nextcloud]));
    expect(screen.getByRole('link', { name: 'Apps' })).toHaveAttribute('href', '/apps');
  });

  it('opens the Authentik-gated FreeLLMAPI dashboard alongside provider management', () => {
    stubFetch(() => ({ ok: true, servers: [], summary: {}, policy: '' }));
    const free = service('freellmapi', 'FreeLLMAPI', 'core', {
      identity: identity({ mode: 'proxy_gate', launch_url: 'https://host.ts.net:8455' }),
      ui: readyUi('https://host.ts.net:8455'),
    });
    renderWithDashboard(<AppDetailPage id="freellmapi" tab="overview" />, dashboardData([free]));
    expect(screen.getByRole('link', { name: /^Open/ })).toHaveAttribute('href', 'https://host.ts.net:8455');
    expect(screen.getByRole('link', { name: 'Manage providers' })).toHaveAttribute('href', '/settings/ai-providers');
  });

  it('links an app’s other private addresses beside its Open button', () => {
    stubFetch(() => ({ ok: true, servers: [], summary: {}, policy: '' }));
    const voice = service('voice', 'Voice', 'optional', {
      identity: identity({ mode: 'proxy_gate', launch_url: 'https://host.ts.net:8476' }),
      ui: readyUi('https://host.ts.net:8476'),
      links: [{ label: 'Admin dashboard', url: 'https://host.ts.net:8478' }],
    });
    renderWithDashboard(<AppDetailPage id="voice" tab="overview" />, dashboardData([voice]));
    expect(screen.getByRole('link', { name: 'Admin dashboard' })).toHaveAttribute('href', 'https://host.ts.net:8478');
    expect(screen.getByRole('link', { name: /^Open/ })).toHaveAttribute('href', 'https://host.ts.net:8476');
  });

  it('offers the GPU version after the compute mode changes, and switches only when asked', async () => {
    const fetchMock = stubFetch(() => ({ ok: true, servers: [], summary: {}, policy: '', job: { id: 'j' } }));
    const immich = service('immich', 'Immich', 'optional', { compute: { running: 'cpu', wanted: 'nvidia' } });
    renderWithDashboard(<AppDetailPage id="immich" tab="overview" />, dashboardData([immich]));
    expect(screen.getByText('A version for an NVIDIA graphics card is available')).toBeInTheDocument();
    expect(screen.getByText('Built for').nextSibling).toHaveTextContent('the processor (CPU)');
    fireEvent.click(screen.getByRole('button', { name: 'Switch to GPU version' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/services/immich/actions',
        expect.objectContaining({ method: 'POST', body: JSON.stringify({ action: 'switch_compute' }) }),
      ),
    );
  });

  it('asks for confirmation before stopping an app', async () => {
    const fetchMock = stubFetch(() => ({
      ok: true,
      servers: [],
      summary: {},
      policy: '',
      job: { id: 'j', state: 'queued' },
    }));
    const app = service('mealie', 'Mealie', 'optional', {
      allowed_actions: ['stop', 'restart'],
      identity: identity({ launch_url: 'https://host.ts.net:8450' }),
    });
    renderWithDashboard(<AppDetailPage id="mealie" tab="overview" />, dashboardData([app]));
    fireEvent.click(screen.getByRole('button', { name: 'Mealie actions' }));
    fireEvent.click(screen.getByRole('menuitem', { name: 'Stop' }));
    const dialog = await screen.findByRole('dialog', { name: 'Stop Mealie?' });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Stop Mealie' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/services/mealie/actions',
        expect.objectContaining({ method: 'POST', body: JSON.stringify({ action: 'stop' }) }),
      ),
    );
  });

  it('points a failed address at Retry setup instead of the logs', async () => {
    const fetchMock = stubFetch(() => ({ ok: true, job: { id: 'j', state: 'queued' } }));
    const app = service('mealie', 'Mealie', 'optional', {
      display_state: 'needs_attention',
      installed: true,
      blocking_check: 'route',
      detail: "Mealie's private route did not answer.",
      recommended_action: 'retry_setup',
      allowed_actions: ['retry_setup', 'stop'],
    });
    renderWithDashboard(<AppDetailPage id="mealie" tab="overview" />, dashboardData([app]));
    const callout = screen.getByText(/sets up its address again; its data is kept/).closest('div')!.parentElement!;
    expect(within(callout).queryByRole('link', { name: 'View logs' })).not.toBeInTheDocument();
    fireEvent.click(within(callout).getByRole('button', { name: 'Retry setup' }));
    const dialog = await screen.findByRole('dialog', { name: 'Retry setup Mealie?' });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Retry setup' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/services/mealie/actions',
        expect.objectContaining({ body: JSON.stringify({ action: 'retry_setup' }) }),
      ),
    );
  });

  it('uninstalls keeping data by default and deletes data only after the name is typed', async () => {
    const fetchMock = stubFetch(() => ({ ok: true, servers: [], summary: {}, policy: '', job: { id: 'j' } }));
    const app = service('mealie', 'Mealie', 'optional', {
      allowed_actions: ['stop', 'restart', 'uninstall'],
      identity: identity({ launch_url: 'https://host.ts.net:8450' }),
    });
    renderWithDashboard(<AppDetailPage id="mealie" tab="overview" />, dashboardData([app]));
    const open = async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Mealie actions' }));
      fireEvent.click(screen.getByRole('menuitem', { name: 'Uninstall…' }));
      return screen.findByRole('dialog', { name: 'Uninstall Mealie?' });
    };
    let dialog = await open();
    expect(within(dialog).getByRole('radio', { name: /Keep my data/ })).toBeChecked();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Uninstall' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/services/mealie/actions',
        expect.objectContaining({ body: JSON.stringify({ action: 'uninstall', confirm: '' }) }),
      ),
    );
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());

    dialog = await open();
    fireEvent.click(within(dialog).getByRole('radio', { name: /Delete everything/ }));
    const destroy = within(dialog).getByRole('button', { name: 'Uninstall and delete data' });
    expect(destroy).toBeDisabled();
    fireEvent.change(within(dialog).getByRole('textbox', { name: /to confirm/ }), { target: { value: 'wrong app' } });
    expect(destroy).toBeDisabled();
    fireEvent.change(within(dialog).getByRole('textbox', { name: /to confirm/ }), { target: { value: 'mEaLiE' } });
    expect(destroy).toBeEnabled();
    fireEvent.click(destroy);
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/services/mealie/actions',
        expect.objectContaining({ body: JSON.stringify({ action: 'uninstall_delete_data', confirm: 'mEaLiE' }) }),
      ),
    );
  });

  it('helps connect companion apps with the server address right on the overview', () => {
    stubFetch(() => ({ ok: true, servers: [], summary: {}, policy: '' }));
    const immich = service('immich', 'Immich', 'optional', {
      identity: identity(),
      ui: readyUi('https://host.ts.net:8449'),
      mobile: {
        primary: 'immich-mobile',
        clients: [
          {
            id: 'immich-mobile',
            name: 'Immich',
            kind: 'native',
            support: 'official',
            platforms: ['android'],
            install: { android: 'https://play.google.com/store/apps/details?id=app.alextran.immich' },
            setup: 'server_url',
            summary: '',
            steps: ['Paste the server URL.'],
            homepage: '',
            source: '',
            caveat: '',
            fallback: false,
          },
        ],
      },
    });
    renderWithDashboard(<AppDetailPage id="immich" tab="overview" />, dashboardData([immich]));
    expect(screen.queryByRole('link', { name: 'Devices' })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Apps' })).toHaveAttribute('href', '/apps');
    // Shown once, in the server address card, rather than again under About.
    expect(screen.getAllByText('https://host.ts.net:8449')).toHaveLength(1);
    expect(screen.getByRole('link', { name: /Google Play/ })).toHaveAttribute(
      'href',
      'https://play.google.com/store/apps/details?id=app.alextran.immich',
    );
  });
});

describe('Apps', () => {
  it('reconciles a completed reset when its response is lost', async () => {
    const batch = {
      id: 'batch',
      actor: 'operator',
      state: 'cancelled',
      current_ordinal: 0,
      created_at: '',
      updated_at: '',
      items: [
        {
          batch_id: 'batch',
          service_id: 'nextcloud',
          ordinal: 0,
          explicitly_selected: 1,
          state: 'failed',
          job_id: 'job',
          started_at: '',
          completed_at: '',
        },
      ],
    };
    let reads = 0;
    stubFetch((path) => {
      if (path === '/api/v1/service-install-batches') {
        reads += 1;
        return reads === 1 ? { ok: true, batch, current_job: null } : { ok: true, batch: null, current_job: null };
      }
      if (path === '/api/v1/service-install-batches/batch/reset') return new TypeError('Failed to fetch');
      return undefined;
    });
    renderWithDashboard(<AppsPage discover={false} />, dashboardData([service('nextcloud', 'Nextcloud', 'optional')]));
    fireEvent.click(await screen.findByRole('button', { name: 'Reset failed installation' }));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Reset' }));
    await waitFor(() =>
      expect(screen.queryByRole('region', { name: 'Installation progress' })).not.toBeInTheDocument(),
    );
    expect(reads).toBe(2);
  });

  it('installs several selected apps in one batch, smallest download first', async () => {
    const size = (needed: number) => ({
      download_bytes: needed,
      needed_bytes: needed,
      disk_bytes: needed * 4,
      needed_disk_bytes: needed * 4,
      updated_at: '',
      complete: true,
    });
    const fetchMock = stubFetch((path) =>
      path === '/api/v1/services/install-batch'
        ? { ok: true, batch: { id: 'b', state: 'queued', current_ordinal: 0, items: [] } }
        : path.startsWith('/api/v1/app-sizes')
          ? {
              ok: true,
              apps: { mealie: size(400 * 1024 ** 2), immich: size(100 * 1024 ** 2) },
              selection: size(500 * 1024 ** 2),
              measured: true,
              free_bytes: 100 * 1024 ** 3,
            }
          : { ok: true, batch: null },
    );
    const available = {
      display_state: 'not_installed' as const,
      installed: false,
      allowed_actions: ['install'] as Array<'install'>,
    };
    renderWithDashboard(
      <AppsPage discover />,
      dashboardData([
        service('mealie', 'Mealie', 'optional', available),
        service('immich', 'Immich', 'optional', available),
      ]),
    );
    fireEvent.click(screen.getByRole('button', { name: 'Select Mealie for installation' }));
    fireEvent.click(screen.getByRole('button', { name: 'Select Immich for installation' }));
    expect(await screen.findByText('400.0 MB download · about 1.6 GB on disk')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Install 2 apps' }));
    const dialog = within(await screen.findByRole('dialog'));
    expect(dialog.getAllByRole('listitem').map((item) => item.querySelector('b')?.textContent)).toEqual([
      'Immich',
      'Mealie',
    ]);
    fireEvent.click(dialog.getByRole('button', { name: 'Install 2 apps' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/services/install-batch',
        expect.objectContaining({
          // Two apps never download more than two at once.
          body: JSON.stringify({ service_ids: ['immich', 'mealie'], parallel_downloads: 2 }),
        }),
      ),
    );
  });

  it('disables queued app cards while allowing new selections to join the queue', async () => {
    const batch = {
      id: 'b',
      state: 'running',
      current_ordinal: 0,
      items: [
        {
          service_id: 'mealie',
          ordinal: 0,
          state: 'pending',
          download_state: 'downloading',
          explicitly_selected: true,
        },
      ],
    };
    const fetchMock = stubFetch((path) =>
      path === '/api/v1/services/install-batch'
        ? {
            ok: true,
            batch: {
              ...batch,
              items: [
                ...batch.items,
                { service_id: 'immich', ordinal: 1, state: 'pending', download_state: '', explicitly_selected: true },
              ],
            },
          }
        : { ok: true, batch },
    );
    const available = {
      display_state: 'not_installed' as const,
      installed: false,
      allowed_actions: ['install'] as Array<'install'>,
    };
    renderWithDashboard(
      <AppsPage discover />,
      dashboardData([
        service('mealie', 'Mealie', 'optional', available),
        service('immich', 'Immich', 'optional', available),
      ]),
    );
    expect(await screen.findByRole('button', { name: 'Downloading' })).toBeDisabled();
    expect(screen.queryByRole('button', { name: 'Select Mealie for installation' })).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Downloads at once')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Select Immich for installation' }));
    fireEvent.click(screen.getByRole('button', { name: 'Install Immich' }));
    // One app has nothing to download alongside it.
    expect(screen.queryByLabelText('Downloads at once')).not.toBeInTheDocument();
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Install Immich' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/services/install-batch',
        expect.objectContaining({ body: JSON.stringify({ service_ids: ['immich'], parallel_downloads: 1 }) }),
      ),
    );
    expect(await screen.findByRole('button', { name: 'Queued' })).toBeDisabled();
  });

  it('selects an app by clicking anywhere on its card except its name', () => {
    vi.spyOn(window, 'scrollTo').mockImplementation(() => undefined);
    stubFetch(() => ({ ok: true, batch: null }));
    const available = {
      display_state: 'not_installed' as const,
      installed: false,
      allowed_actions: ['install'] as Array<'install'>,
    };
    renderWithDashboard(<AppsPage discover />, dashboardData([service('mealie', 'Mealie', 'optional', available)]));
    const card = screen.getByRole('article');
    fireEvent.click(card);
    expect(screen.getByRole('button', { name: 'Deselect Mealie for installation' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    // The button toggles once, not once for itself and again for the card.
    fireEvent.click(screen.getByRole('button', { name: 'Deselect Mealie for installation' }));
    expect(screen.getByRole('button', { name: 'Select Mealie for installation' })).toBeInTheDocument();
    fireEvent.click(within(card).getByRole('link', { name: /Mealie/ }));
    expect(window.location.pathname).toBe('/apps/mealie');
    expect(screen.queryByRole('region', { name: 'Selected apps' })).not.toBeInTheDocument();
  });

  it('keeps the selection after visiting an app page and coming back', () => {
    stubFetch(() => ({ ok: true, batch: null }));
    const available = {
      display_state: 'not_installed' as const,
      installed: false,
      allowed_actions: ['install'] as Array<'install'>,
    };
    const data = dashboardData([
      service('mealie', 'Mealie', 'optional', available),
      service('immich', 'Immich', 'optional', available),
    ]);
    renderWithDashboard(<AppsPage discover />, data);
    fireEvent.click(screen.getByRole('button', { name: 'Select Mealie for installation' }));
    cleanup();
    renderWithDashboard(<AppsPage discover />, data);
    expect(screen.getByRole('button', { name: 'Deselect Mealie for installation' })).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Selected apps' })).toHaveTextContent('1 selected · Mealie');
  });

  it('will not start an install that cannot fit on the disk', async () => {
    const big = { download_bytes: 10, needed_bytes: 10, disk_bytes: 50 * 1024 ** 3, needed_disk_bytes: 50 * 1024 ** 3 };
    stubFetch((path) =>
      path.startsWith('/api/v1/app-sizes')
        ? {
            ok: true,
            apps: { mealie: { ...big, updated_at: '', complete: true } },
            selection: big,
            measured: true,
            free_bytes: 10 * 1024 ** 3,
          }
        : { ok: true, batch: null },
    );
    const available = {
      display_state: 'not_installed' as const,
      installed: false,
      allowed_actions: ['install'] as Array<'install'>,
    };
    renderWithDashboard(<AppsPage discover />, dashboardData([service('mealie', 'Mealie', 'optional', available)]));
    fireEvent.click(screen.getByRole('button', { name: 'Select Mealie for installation' }));
    fireEvent.click(screen.getByRole('button', { name: 'Install Mealie' }));
    const dialog = within(await screen.findByRole('dialog'));
    expect(await dialog.findByText('Not enough free disk space')).toBeInTheDocument();
    expect(dialog.getByRole('button', { name: 'Install Mealie' })).toBeDisabled();
  });
});

describe('Settings', () => {
  it('separates automatic chat integrations from ones needing a credential', async () => {
    const server = (overrides: Record<string, unknown>) => ({
      id: 'firecrawl-official',
      name: 'Firecrawl MCP',
      service_id: 'firecrawl',
      kind: 'official',
      transport: 'streamable-http',
      app_state: 'running',
      enabled: true,
      state: 'live',
      auth: { type: 'none', configured: true, auto_provision: false },
      configuration: [],
      tools: [],
      review: { status: 'accepted', repository: '', revision: '1', preferred: true },
      ...overrides,
    });
    stubFetch((path) =>
      path === '/api/v1/mcp/servers'
        ? {
            ok: true,
            policy: '',
            summary: {},
            servers: [
              server({}),
              server({
                id: 'actual',
                name: 'Actual Budget MCP',
                service_id: 'actual-budget',
                state: 'authentication_required',
                enabled: false,
                auth: { type: 'service-credential', configured: false, auto_provision: false },
              }),
            ],
          }
        : undefined,
    );
    const apps = [
      service('actual-budget', 'Actual Budget', 'optional', { group: 'apps' }),
      service('navidrome', 'Navidrome', 'optional', { group: 'apps' }),
      service('romm', 'RomM', 'optional', { group: 'apps', installed: false, display_state: 'not_installed' }),
    ];
    renderWithDashboard(<IntegrationsSettings />, dashboardData(apps));
    const automatic = await screen.findByRole('region', { name: 'Set up automatically' });
    // Every installed app is accounted for: those with no integration yet wait behind one row.
    fireEvent.click(within(automatic).getByRole('button', { name: /1 app has no chat integration yet/ }));
    expect(automatic).toHaveTextContent('Navidrome');
    expect(automatic).not.toHaveTextContent('Actual Budget');
    expect(automatic).not.toHaveTextContent('RomM');
    const manual = screen.getByRole('region', { name: 'Manual integration' });
    expect(automatic).toHaveTextContent('Firecrawl');
    // Rows carry the installed app's name, not the connector's.
    expect(manual).toHaveTextContent('Actual Budget');
    expect(manual).not.toHaveTextContent('Actual Budget MCP');
    expect(within(manual).getByRole('link', { name: 'Add credential' })).toHaveAttribute(
      'href',
      '/apps/actual-budget/chat',
    );
  });

  it('shows backups without temporary credential handoffs', () => {
    stubFetch(() => undefined);
    const kopia = service('kopia-ui', 'Kopia backups', 'optional', { group: 'infrastructure' });
    renderWithDashboard(<BackupsSettings />, dashboardData([kopia]));
    // Who is signed in is in the user menu, not repeated here while protection is verified.
    expect(screen.queryByText('Your access')).not.toBeInTheDocument();
    expect(screen.queryByText('Sign-in protection is not verified')).not.toBeInTheDocument();
    expect(screen.getByText(/Backups are not verified yet/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Export credentials' })).not.toBeInTheDocument();
  });

  it('tells a household member in one sentence when their files were last backed up', () => {
    stubFetch(() => undefined);
    const kopia = service('kopia-ui', 'Kopia backups', 'optional', { group: 'infrastructure' });
    const base = dashboardData([kopia]);
    renderWithDashboard(
      <BackupsSettings />,
      dashboardData([kopia], {
        identity: { ...base.identity, is_admin: false, role: 'member' },
        system: {
          ...base.system,
          backup: { ...base.system.backup, state: 'verified', newest_backup_at: '2026-12-06T08:30:00+00:00' },
        },
      }),
    );
    expect(screen.getByText(/Your files were last backed up/)).toBeInTheDocument();
    expect(screen.queryByText('Change')).not.toBeInTheDocument();
  });

  it('says backups are off until Kopia backups is installed', () => {
    const kopia = service('kopia-ui', 'Kopia backups', 'optional', {
      group: 'infrastructure',
      installed: false,
      display_state: 'not_installed',
    });
    renderWithDashboard(<BackupsSettings />, dashboardData([kopia]));
    // One folded card: the reason and the way to install it; the schedule waits inside.
    const toggle = screen.getByRole('button', { name: 'Backups' });
    expect(toggle).toHaveAccessibleDescription(/Backups are off: Kopia backups isn’t installed/);
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(screen.getByRole('link', { name: 'Install Kopia backups' })).toHaveAttribute('href', '/apps/kopia-ui');
    expect(screen.queryByText('Schedule')).not.toBeInTheDocument();
    expect(screen.queryByText('Mu3Lab itself')).not.toBeInTheDocument();
  });

  it('copies exactly the tailnet address', async () => {
    stubFetch(() => ({
      ok: true,
      compute_mode: 'auto',
      resolved_compute_mode: 'cpu',
      available_modes: ['auto', 'cpu'],
    }));
    const writeText = vi.fn(async () => undefined);
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
    renderWithDashboard(
      <SystemSettings />,
      dashboardData([], {
        system: {
          ...dashboardData([]).system,
          tailscale: {
            state: 'connected',
            backend_state: 'Running',
            online: true,
            dns_name: 'mu3lab.tail.ts.net',
            detail: '',
            serve: { state: 'available', ports: [443, 8443] },
          },
        },
      }),
    );
    fireEvent.click(screen.getByRole('button', { name: /Private network/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Copy tailnet address' }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('mu3lab.tail.ts.net'));
    expect(screen.getByText('2 private HTTPS routes')).toBeInTheDocument();
  });
});

// Mid-morning today, so a test event never runs past midnight and shows on two days.
const todayAt10 = () => {
  const date = new Date();
  date.setHours(10, 0, 0, 0);
  return date;
};

describe('Calendar', () => {
  it('shows the month view and opens the event editor', async () => {
    stubFetch((path) =>
      path.startsWith('/api/v1/calendar/events')
        ? {
            ok: true,
            state: 'connected',
            calendar: { id: 'personal', name: 'Personal' },
            events: [
              {
                id: 'e1',
                title: 'Planning',
                start: todayAt10().toISOString(),
                end: todayAt10().toISOString(),
                all_day: false,
                editable: true,
                revision: 'r',
              },
            ],
          }
        : undefined,
    );
    renderWithDashboard(<CalendarPage />, dashboardData([service('nextcloud', 'Nextcloud', 'optional')]));
    expect((await screen.findAllByText('Planning')).length).toBeGreaterThan(0);
    expect(screen.getByRole('heading', { name: 'Personal' })).toBeInTheDocument();
    // What's next sits beside the month.
    expect(screen.getByRole('complementary', { name: 'Coming up' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /New event/ }));
    expect(screen.getByRole('dialog', { name: 'New event' })).toBeInTheDocument();
  });
  it('opens calendar settings from the Calendar page, not Settings', async () => {
    stubFetch((path) =>
      path.startsWith('/api/v1/calendar/events')
        ? { ok: true, state: 'local', calendar: { id: 'local', name: 'Calendar' }, events: [] }
        : { ok: true, state: 'not_connected', calendars: [], selected_calendar_id: '' },
    );
    renderWithDashboard(<CalendarPage />, dashboardData([service('nextcloud', 'Nextcloud', 'optional')]));
    fireEvent.click(await screen.findByRole('button', { name: 'Connect Nextcloud' }));
    const panel = screen.getByRole('dialog', { name: 'Calendar settings' });
    expect(within(panel).getByText('Nextcloud calendar')).toBeInTheDocument();
  });
  it('works as a local calendar before Nextcloud is installed', async () => {
    const fetchMock = stubFetch((path) =>
      path.startsWith('/api/v1/calendar/events')
        ? { ok: true, state: 'local', calendar: { id: 'local', name: 'Calendar' }, events: [] }
        : { ok: true, id: 'local-1' },
    );
    renderWithDashboard(<CalendarPage />, dashboardData([]));
    // Where events are kept is said once, in the page's description.
    expect(await screen.findByText(/kept privately on Mu3Lab/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Install Nextcloud' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /New event/ }));
    const dialog = screen.getByRole('dialog', { name: 'New event' });
    fireEvent.change(within(dialog).getByLabelText('Title'), { target: { value: 'Dentist' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Add event' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/calendar/events',
        expect.objectContaining({ method: 'POST', body: expect.stringContaining('Dentist') }),
      ),
    );
    expect(fetchMock).not.toHaveBeenCalledWith('/api/v1/calendar/auto-connect', expect.anything());
  });
});

describe('Calendar sync', () => {
  const event = (overrides = {}) => ({
    id: 'local-1',
    title: 'Piano',
    start: todayAt10().toISOString(),
    end: new Date(todayAt10().getTime() + 3600000).toISOString(),
    all_day: false,
    editable: true,
    revision: 'r',
    local: true,
    ...overrides,
  });

  it('sends waiting events with an explicit sync, never by reading', async () => {
    let pending = true;
    const fetchMock = stubFetch((path, init) => {
      if (path === '/api/v1/calendar/sync' && init?.method === 'POST') {
        pending = false;
        return { ok: true, moved: 1, conflicts: [], kept: [] };
      }
      if (path.startsWith('/api/v1/calendar/events'))
        return { ok: true, state: 'connected', pending_upload: pending, events: pending ? [event()] : [] };
      return undefined;
    });
    renderWithDashboard(<CalendarPage />, dashboardData([service('nextcloud', 'Nextcloud', 'optional')]));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith('/api/v1/calendar/sync', expect.objectContaining({ method: 'POST' })),
    );
    const reads = fetchMock.mock.calls.filter(([path]) => String(path).startsWith('/api/v1/calendar/events'));
    expect(reads.every(([, init]) => !init?.method || init.method === 'GET')).toBe(true);
    await waitFor(() => expect(reads.length).toBeGreaterThanOrEqual(1));
  });

  it('offers both versions of an event that also changed in Nextcloud', async () => {
    const fetchMock = stubFetch((path) => {
      if (path.endsWith('/resolve')) return { ok: true };
      if (path.startsWith('/api/v1/calendar/events'))
        return {
          ok: true,
          state: 'connected',
          events: [event({ conflict: 'This event was also changed in Nextcloud. Choose which version to keep.' })],
        };
      return undefined;
    });
    renderWithDashboard(<CalendarPage />, dashboardData([service('nextcloud', 'Nextcloud', 'optional')]));
    // The month's event; "Coming up" lists it too when it is still ahead of today.
    fireEvent.click((await screen.findAllByText('⚠ Piano'))[0]);
    const dialog = screen.getByRole('dialog', { name: 'Edit event' });
    expect(within(dialog).getByText('Two versions of this event')).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Keep mine' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/calendar/events/local-1/resolve',
        expect.objectContaining({ method: 'POST', body: JSON.stringify({ keep: 'mine' }) }),
      ),
    );
  });
});

describe('Shell', () => {
  it('shows a clear offline screen when Mu3Lab is unreachable', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => Promise.reject(new TypeError('Failed to fetch'))),
    );
    render(<App />);
    expect(await screen.findByRole('heading', { name: 'Can’t reach Mu3Lab' })).toBeInTheDocument();
  });

  it('asks to sign in again when Authentik redirects the API', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({ type: 'opaqueredirect', status: 0, ok: false }) as Response),
    );
    render(<App />);
    expect(await screen.findByRole('heading', { name: 'Your session ended' })).toBeInTheDocument();
  });

  it('opens the command menu with Ctrl+K and switches theme', async () => {
    stubFetch((path) =>
      path === '/api/health'
        ? { ok: true }
        : path.startsWith('/api/v1/snapshot')
          ? dashboardData([service('immich', 'Immich', 'optional', { identity: identity() })])
          : {},
    );
    render(<App />);
    await screen.findByRole('heading', { name: /Good/ });
    act(() => {
      fireEvent.keyDown(window, { key: 'k', ctrlKey: true });
    });
    const menu = await screen.findByRole('dialog');
    // One row per app would bury the pages, so "Manage app" waits for a search.
    expect(within(menu).queryByText('Immich settings and status')).not.toBeInTheDocument();
    fireEvent.change(within(menu).getByRole('combobox'), { target: { value: 'immich' } });
    expect(within(menu).getByText('Immich settings and status')).toBeInTheDocument();
    fireEvent.change(within(menu).getByRole('combobox'), { target: { value: '' } });
    fireEvent.click(within(menu).getByText('Dark theme'));
    expect(document.documentElement.dataset.theme).toBe('dark');
  });

  it('redirects old dashboard paths to their new homes', () => {
    expect(resolvePath('/connections/providers')).toBe('/settings/ai-providers');
    expect(resolvePath('/connections/mcp')).toBe('/settings/integrations');
    expect(resolvePath('/system/')).toBe('/settings/system');
    expect(resolvePath('/apps/immich')).toBe('/apps/immich');
  });
});
