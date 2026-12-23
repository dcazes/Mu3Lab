import { cleanup, fireEvent, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { McpServer } from '../../api';
import { dashboardData, renderWithDashboard, service, stubFetch } from '../../test/fixtures';
import { IntegrationsSettings } from './IntegrationsSettings';
import { highlights, WhatsNew } from './WhatsNew';
import { matches, settingsSectionsFor } from './sections';
import { knownValues } from './settingValues';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("What's new", () => {
  it('shows each release as plain lines, the installed one open', async () => {
    stubFetch((path) => {
      if (path === '/api/v1/system/update') return { ok: true, available: false, behind: 0, changes: [] };
      if (path === '/api/v1/system/changelog')
        return {
          ok: true,
          releases: [
            {
              version: '1.1.0',
              date: '2026-10-20',
              changes: ['feat(livekit): voice assistant app', 'fix(rules): skip account sync'],
              developments: [
                {
                  title: 'Livekit voice',
                  branch: 'feature/livekit-voice',
                  date: '2026-10-20',
                  changes: ['feat(livekit): voice assistant app'],
                },
                {
                  title: 'Stopped-app account sync',
                  branch: '',
                  date: '2026-10-18',
                  changes: ['fix(rules): skip account sync'],
                },
              ],
            },
            { version: '1.0.0', date: '2026-10-01', changes: ['first'], developments: [] },
          ],
        };
      return undefined;
    });
    renderWithDashboard(<WhatsNew />, dashboardData([]));
    const installed = await screen.findByRole('button', { name: /Version 1.1.0 \(installed\)/ });
    expect(installed).toHaveAttribute('aria-expanded', 'true');
    // Older releases stay folded until opened.
    const older = screen.getByRole('button', { name: /Version 1.0.0/ });
    expect(older).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('First')).not.toBeInTheDocument();
    // One plain line per development: no branch names, no commit prefixes.
    expect(screen.getByText('Livekit voice')).toBeInTheDocument();
    expect(screen.getByText('Stopped-app account sync')).toBeInTheDocument();
    expect(screen.queryByText(/feature\/livekit-voice/)).not.toBeInTheDocument();
    fireEvent.click(older);
    expect(screen.getByText('First')).toBeInTheDocument();
  });

  it('puts commit subjects in plain words and leaves out the behind-the-scenes ones', () => {
    expect(
      highlights([
        'fix(machines): turn off asks first',
        'test: more cases',
        'chore(deps): bump',
        'Bump vite from 7 to 8',
        'Plain one',
      ]),
    ).toEqual(['Turn off asks first', 'Plain one']);
  });
});

function connector(serviceId: string, name: string, overrides: Partial<McpServer> = {}): McpServer {
  return {
    id: `${serviceId}-mcp`,
    service_id: serviceId,
    name,
    kind: 'official',
    transport: 'http',
    app_state: 'running',
    enabled: true,
    state: 'live',
    tools: [],
    auth: { auto_provision: true, configured: true, type: 'api_key' },
    ...overrides,
  } as McpServer;
}

describe('Chat integrations', () => {
  it('shows each app’s assistant in its own row, not in a card of its own', async () => {
    stubFetch((path) =>
      path === '/api/v1/mcp/servers'
        ? { ok: true, servers: [connector('grocy', 'Grocy'), connector('mealie', 'Mealie')], policy: '' }
        : undefined,
    );
    const data = dashboardData([service('grocy', 'Grocy', 'optional'), service('mealie', 'Mealie', 'optional')]);
    data.chat = {
      ...data.chat,
      assistants: [
        { id: 'grocy', name: 'Grocy', status: 'ready', detail: 'Available in chat.' },
        {
          id: 'mealie',
          name: 'Mealie',
          status: 'pending',
          detail: 'Adding to chat and checking it within five minutes.',
        },
      ],
    };
    renderWithDashboard(<IntegrationsSettings />, data);
    const automatic = await screen.findByRole('region', { name: 'Set up automatically' });
    expect(screen.queryByText('Assistants in chat')).not.toBeInTheDocument();
    // One sentence and one bar say how many apps chat can use; the tools link sits in the card below.
    expect(screen.getByText('2 of 2 apps can be used from chat.')).toBeInTheDocument();
    expect(screen.getByRole('img', { name: '2 reachable from chat' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Manage tools' })).toHaveAttribute('href', '/apps/contextforge');
    // Only an assistant that is not ready yet adds a line, to its own app.
    expect(
      within(automatic).getByText('Assistant: Adding to chat and checking it within five minutes.'),
    ).toBeInTheDocument();
    expect(within(automatic).queryByText(/Assistant: Available/)).not.toBeInTheDocument();
  });

  it('says once that the tool gateway is stopped, and calls cut-off apps connected but not reachable', async () => {
    stubFetch((path) =>
      path === '/api/v1/mcp/servers'
        ? {
            ok: true,
            servers: [connector('immich', 'Immich'), connector('grocy', 'Grocy', { state: 'stopped' })],
            policy: '',
          }
        : undefined,
    );
    const data = dashboardData([
      service('immich', 'Immich', 'optional'),
      service('grocy', 'Grocy', 'optional'),
      service('contextforge', 'ContextForge', 'core', { display_state: 'stopped' }),
    ]);
    renderWithDashboard(<IntegrationsSettings />, data);
    expect(await screen.findByText('Connected, not reachable')).toBeInTheDocument();
    expect(screen.getByText('Chat can’t reach Immich: the tool gateway is stopped.')).toBeInTheDocument();
    expect(screen.getByText(/1 can’t be reached: the tool gateway is stopped/)).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: 'Start it' })).toHaveLength(1);
    expect(screen.queryByText(/ContextForge/)).not.toBeInTheDocument();
  });
});

describe('Settings front page values', () => {
  it('says how each setting is now, amber only where someone should look', () => {
    const data = dashboardData([service('livekit', 'LiveKit', 'optional', { display_state: 'stopped' })]);
    data.backup_attention = [{} as never];
    const values = knownValues(data);
    expect(values.backups).toEqual({ tone: 'amber', text: 'Needs you' });
    expect(values.voice).toEqual({ tone: 'gray', text: 'Stopped' });
    expect(values.machines).toEqual({ text: 'This computer' });
  });

  it('finds a setting by other words people use for it', () => {
    const found = (search: string) => settingsSectionsFor(true).filter((item) => matches(item, search));
    expect(found('dark').map((item) => item.id)).toEqual(['appearance']);
    expect(found('api key').map((item) => item.id)).toEqual(['ai-providers']);
    expect(found('zebra')).toEqual([]);
  });
});
