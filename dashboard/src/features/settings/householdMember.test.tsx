import { cleanup, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { aiModels, dashboardData, renderWithDashboard, stubFetch } from '../../test/fixtures';
import { AiSettings } from './AiSettings';
import { SettingsPage } from './SettingsPage';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const member = () => {
  const data = dashboardData([]);
  return { ...data, identity: { ...data.identity, is_admin: false, role: 'member' as const } };
};

describe('household member', () => {
  it('does not see the server’s own settings', () => {
    stubFetch(() => ({ ok: true, providers: [] }));
    renderWithDashboard(<SettingsPage />, member());
    expect(screen.queryByRole('link', { name: /Updates & power/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /People/ })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Chat & AI/ })).toBeInTheDocument();
    cleanup();
    renderWithDashboard(<SettingsPage section="system" />, member());
    expect(screen.getByText('Settings page not found')).toBeInTheDocument();
  });

  it('sees AI providers without being able to change them', async () => {
    stubFetch((path) =>
      path === '/api/v1/providers'
        ? {
            ok: true,
            providers: [
              {
                id: 'groq',
                name: 'Groq',
                label: 'Groq',
                state: 'verified',
                enabled: true,
                supported: true,
                model_samples: [],
                credential_indicator: '••••',
                updated_at: '',
              },
            ],
            setup: { complete: true },
          }
        : path === '/api/v1/ai/models'
          ? aiModels()
          : { ok: true, providers: [] },
    );
    renderWithDashboard(<AiSettings />, member());
    // Members see what the administrator chose, in a few lines, with nothing to change.
    expect(await screen.findByText('Chosen by your administrator')).toBeInTheDocument();
    expect(await screen.findByText('Groq')).toBeInTheDocument();
    expect(await screen.findByText(/^Through your outside providers/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Groq actions' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Save and apply' })).not.toBeInTheDocument();
  });
});
