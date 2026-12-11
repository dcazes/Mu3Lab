import { describe, expect, it } from 'vitest';
import type { MachineSummary, ServiceConfigResponse } from '../../api';
import { service } from '../../test/fixtures';
import { awayReason } from './AppMachine';
import { appsStatus } from './AppsPage';
import { startsFolded } from './AppStacks';
import { hiddenFields } from './ConfigurationForm';

describe('appsStatus', () => {
  it('counts each state on its own and names a machine that is away', () => {
    const status = appsStatus(
      [
        service('a', 'A', 'optional'),
        service('b', 'B', 'optional', { display_state: 'stopped' }),
        service('c', 'C', 'optional', { display_state: 'needs_attention' }),
        service('d', 'D', 'optional', { display_state: 'working' }),
      ],
      [{ id: 'small', name: 'Small PC', state: 'offline' } as MachineSummary],
      true,
    );
    expect(status.sentence).toBe(
      '1 of 4 apps running. 1 needs you. Small PC isn’t answering. Chat can’t use apps while the tool gateway is stopped.',
    );
    expect(status.tone).toBe('red');
    expect(status.groups.map((group) => `${group.label} ${group.apps.length}`)).toEqual([
      'Running 1',
      'Need you 1',
      'Busy 1',
      'Stopped 1',
    ]);
  });

  it('is grey when everything is stopped on purpose', () => {
    expect(appsStatus([service('b', 'B', 'optional', { display_state: 'stopped' })], []).tone).toBe('gray');
  });
});

describe('startsFolded', () => {
  it('folds a section only while none of its apps runs or needs someone', () => {
    const section = (state: 'stopped' | 'running' | 'needs_attention') => ({
      id: 'x',
      label: 'X',
      stack: false,
      foldedByDefault: false,
      apps: [
        service('b', 'B', 'optional', { display_state: 'stopped' }),
        service('c', 'C', 'optional', { display_state: state }),
      ],
    });
    expect(startsFolded(section('stopped'))).toBe(true);
    expect(startsFolded(section('running'))).toBe(false);
    expect(startsFolded(section('needs_attention'))).toBe(false);
  });
});

describe('hiddenFields', () => {
  it('hides the fields of the connection type not chosen', () => {
    const fields = [
      { key: 'vpn', type: 'boolean' },
      { key: 'vpn_type', type: 'enum', options: ['wireguard', 'openvpn'], default: 'wireguard' },
      { key: 'vpn_wireguard_private_key', type: 'secret' },
      { key: 'vpn_openvpn_user', type: 'string' },
    ] as ServiceConfigResponse['fields'];
    expect([...hiddenFields(fields, {})]).toEqual(['vpn_openvpn_user']);
    expect([...hiddenFields(fields, { vpn_type: 'openvpn' })]).toEqual(['vpn_wireguard_private_key']);
  });
});

describe('awayReason', () => {
  it('says why only while the app’s machine is away', () => {
    const away = service('r', 'Radarr', 'optional', { machine_state: 'offline', machine_name: 'Small PC' });
    expect(awayReason(away)).toBe('Small PC isn’t answering.');
    expect(awayReason(service('r', 'Radarr', 'optional', { machine_state: 'on' }))).toBe('');
  });
});
