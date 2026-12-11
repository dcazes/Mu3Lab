import { describe, expect, it } from 'vitest';
import type { MachineView } from '../../api';
import { drivesOf, lastSeenText, notAnswering, whenText } from './machineText';

describe('machineText', () => {
  it('counts only an offline machine as not answering', () => {
    expect(notAnswering({ state: 'offline' })).toBe(true);
    for (const state of ['on', 'asleep', 'joining']) expect(notAnswering({ state })).toBe(false);
  });

  it('dates the last report, and says so when there is none', () => {
    expect(lastSeenText({ last_seen: '2020-01-02T03:04:00Z' })).toMatch(/^Last seen .*2020/);
    expect(lastSeenText({})).toBe('Last seen a while ago');
  });

  it('leaves the date out only for today', () => {
    expect(whenText(new Date())).not.toContain(String(new Date().getFullYear()));
    expect(whenText(new Date('2020-01-02T12:00:00Z'))).toContain('2020');
  });

  it('keeps a drive named like a Settings page distinct, and uses the measured free space', () => {
    const facts = {
      drives: [
        { mount: '/mnt/storage', name: 'Storage', total: 10 * 1024 ** 3, used: 4 * 1024 ** 3, free: 5 * 1024 ** 3 },
      ],
    } as MachineView['facts'];
    const [drive] = drivesOf({ facts });
    expect(drive.name).toBe('Storage drive');
    expect(drive.free).toBe(5 * 1024 ** 3);
  });
});
