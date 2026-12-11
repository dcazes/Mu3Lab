import { describe, expect, it } from 'vitest';
import { parseWhen } from './CalendarWidget';

describe('calendar dates', () => {
  it('reads an all-day date as that day here, and a time as given', () => {
    const day = parseWhen('2026-12-10');
    expect([day.getFullYear(), day.getMonth(), day.getDate(), day.getHours()]).toEqual([2026, 11, 10, 0]);
    expect(parseWhen('2026-12-10T15:00:00Z').toISOString()).toBe('2026-12-10T15:00:00.000Z');
  });
});
