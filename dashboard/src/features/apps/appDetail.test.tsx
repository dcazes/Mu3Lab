import { cleanup, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { forgetApiAnswers } from '../../lib/useApi';
import { dashboardData, renderWithDashboard, service, stubFetch } from '../../test/fixtures';
import { AppDetailPage } from './AppDetailPage';

afterEach(() => {
  cleanup();
  forgetApiAnswers();
  vi.unstubAllGlobals();
});

const immich = service('immich', 'Immich', 'optional');

describe('app page', () => {
  it('never offers Install for an installed app, whatever the server lists', () => {
    stubFetch(() => undefined);
    const away = { ...immich, display_state: 'not_installed' as const, allowed_actions: ['install' as const] };
    renderWithDashboard(<AppDetailPage id="immich" tab="overview" />, dashboardData([away]));
    expect(screen.queryByRole('button', { name: 'Install' })).toBeNull();
  });

  it('doesn’t call a chat connection fine while the tool gateway is stopped', async () => {
    const connector = {
      id: 'immich-mcp',
      service_id: 'immich',
      name: 'Immich MCP',
      state: 'live',
      enabled: true,
      tools: [],
      auth: { type: 'none' },
      review: { status: 'accepted' },
    };
    stubFetch((path) => (path === '/api/v1/mcp/servers' ? { ok: true, servers: [connector] } : undefined));
    const gateway = service('contextforge', 'ContextForge', 'core', { display_state: 'stopped' });
    renderWithDashboard(<AppDetailPage id="immich" tab="chat" />, dashboardData([immich, gateway]));
    expect(await screen.findByText('Chat can’t reach it')).toBeInTheDocument();
    expect(screen.getByText('Connected, not reachable')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Open chat' })).toBeNull();
  });
});
