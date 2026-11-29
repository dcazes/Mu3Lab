import { describe, expect, it } from 'vitest';
import type { SharingPerson } from '../../api';
import { shareMessage } from './message';

const person = (state: SharingPerson['state']): SharingPerson => ({
  id: 'p1',
  name: 'Sam',
  state,
  accepted_by: state === 'connected' ? 'sam@example.com' : '',
  invite_url: state === 'waiting' ? 'https://login.tailscale.com/admin/invite/abc' : '',
  days: 7,
  expires_at: '2026-12-05T14:00:00+00:00',
  created: '2026-11-28T14:00:00+00:00',
  links_from_you: 0,
});

const link = {
  name: 'Trip.zip',
  kind: 'file' as const,
  mode: 'download' as const,
  url: 'https://nc/s/x',
  expires: '2026-12-06',
};

describe('shareMessage', () => {
  it('walks someone new through Tailscale before the links', () => {
    const text = shareMessage(person('waiting'), [link]);
    expect(text).toContain('https://login.tailscale.com/admin/invite/abc');
    expect(text).toContain('Already use Tailscale?');
    expect(text).toContain('work account');
    expect(text.indexOf('invite')).toBeLessThan(text.indexOf('https://nc/s/x'));
  });

  it('sends only the links once they are connected', () => {
    const text = shareMessage(person('connected'), [link]);
    expect(text).not.toContain('First time only');
    expect(text).toContain('- Trip.zip: https://nc/s/x');
  });

  it('explains a folder that collects files', () => {
    const text = shareMessage(person('connected'), [{ ...link, name: 'Uploads', kind: 'folder', mode: 'collect' }]);
    expect(text).toContain('You can send me files');
    expect(text).toContain('you won’t see what’s already in it');
  });

  it('can send the invite alone', () => {
    const text = shareMessage(person('waiting'), []);
    expect(text).toContain('I’ll send the files');
  });
});
