import { cleanup, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { dashboardData, identity, renderWithDashboard, service, stubFetch } from '../../test/fixtures';
import { HomeDevicesSettings, thermostatReading } from './HomeDevicesSettings';
import { deviceType } from './NotificationsSettings';
import { SettingsPage } from './SettingsPage';
import { SignInSettings, signInSentence } from './SignInSettings';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('You pages', () => {
  it('words the sign-in summary plainly and says when apps are unavailable', () => {
    expect(signInSentence({ mu3lab: 1, own: 17, unavailable: 0 })).toBe(
      'Your Mu3Lab login opens 1 app; 17 keep their own, all saved to your vault.',
    );
    expect(signInSentence({ mu3lab: 3, own: 1, unavailable: 2 })).toContain('2 are unavailable right now.');
  });

  it('lists apps in the same three groups the sentence counts', () => {
    vi.stubGlobal('fetch', () => new Promise(() => {}));
    const app = (id: string, mode: string, state: string) =>
      service(id, id, 'optional', { identity: identity({ mode, state } as never) });
    renderWithDashboard(
      <SignInSettings />,
      dashboardData([
        app('a', 'native_oidc', 'ready'),
        app('b', 'vault', 'unsupported'),
        app('c', 'vault', 'degraded'),
      ]),
    );
    expect(screen.getByRole('button', { name: /Mu3Lab sign-in \(1\)/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Own login \(1\)/ })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Unavailable \(1\)/ })).toBeInTheDocument();
  });

  it('reads the thermostat like "21 °C, heating"', () => {
    expect(thermostatReading({ paired: true, current: 21, state: 'heating' })).toBe('21 °C, heating');
    expect(thermostatReading({ paired: true, current: 20, units: 'fahrenheit' })).toBe('68 °F, idle');
    expect(thermostatReading({ paired: true })).toBe('');
  });

  it('offers no pairing steps before the thermostat has answered', () => {
    vi.stubGlobal('fetch', () => new Promise(() => {}));
    renderWithDashboard(<HomeDevicesSettings />, dashboardData([]));
    expect(screen.queryByRole('button', { name: 'Find thermostats' })).toBeNull();
  });

  it('tells phones from computers by the device name', () => {
    expect(deviceType('Chrome on Android')).toBe('Phone');
    expect(deviceType('Firefox on Linux')).toBe('Computer');
  });

  it('shows the grouped index on a phone, and goes to the first page on desktop', () => {
    stubFetch(() => ({ ok: true }));
    const original = window.matchMedia;
    window.matchMedia = ((query: string) => ({ ...original(query), matches: true })) as typeof window.matchMedia;
    renderWithDashboard(<SettingsPage section="menu" />, dashboardData([]));
    expect(screen.getByRole('heading', { name: 'Household' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Sign-in & passwords' })).toHaveAttribute('href', '/settings/sign-in');
    cleanup();
    renderWithDashboard(<SettingsPage section="appearance" />, dashboardData([]));
    expect(screen.getByRole('link', { name: 'Settings' })).toHaveAttribute('href', '/settings/menu');
    expect(screen.queryByRole('navigation', { name: 'Settings' })).not.toBeInTheDocument();
    window.matchMedia = original;
  });
});
