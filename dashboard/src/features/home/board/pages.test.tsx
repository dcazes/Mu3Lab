import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { HomeWidget, HomeWidgetData, HomeWidgetKind, MachineSummary } from '../../../api';
import { dashboardData, renderWithDashboard, service, stubFetch } from '../../../test/fixtures';
import { HomePage } from '../HomePage';
import { ageText } from './age';
import { halves } from './PhoneStack';
import { halfOnPhone, sizesOf } from './sizes';
import { phoneOrder, resized } from './useBoard';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const machine = (id: string, name: string, rest: Partial<MachineSummary> = {}): MachineSummary => ({
  id,
  name,
  icon: 'server',
  is_home: false,
  role: 'helper',
  power: 'sleeps',
  state: 'on',
  state_since: new Date(Date.now() - 2 * 3_600_000).toISOString(),
  apps: 1,
  ...rest,
});
const HOME = machine('mini', 'Mini', { is_home: true, role: 'home', power: 'always_on' });
const kind = (name: string, rest: Partial<HomeWidgetKind> = {}): HomeWidgetKind => ({
  kind: name,
  min_w: 2,
  min_h: 2,
  max_w: 12,
  max_h: 10,
  w: 4,
  h: 4,
  view: 'figures',
  ...rest,
});
const widget = (id: string, name: string, rest: Partial<HomeWidget> = {}): HomeWidget =>
  ({ id, kind: name, x: 0, y: 0, w: 4, h: 4, settings: {}, ...rest }) as HomeWidget;

const FILMS = {
  ok: true,
  state: 'stopped',
  saved: true,
  detail: 'The computer Films runs on is asleep.',
  app_id: 'films',
  app_name: 'Films',
  updated_at: Date.now() / 1000 - 5 * 3600,
  stats: [{ label: 'Films', value: '412' }],
  items: [],
} as HomeWidgetData;

function show(machines: MachineSummary[], films: Partial<HomeWidgetData> = {}) {
  const awake = machines.find((item) => item.id === 'pc')?.state === 'on';
  const fetchMock = stubFetch((path) => {
    if (path === '/api/v1/home/board')
      return {
        ok: true,
        tab: 'home',
        tabs: [{ id: 'home', name: 'Today' }],
        columns: 12,
        column_choices: [6, 12, 24],
        base_columns: 12,
        placement: 'free',
        customized: false,
        kinds: [
          kind('clock'),
          kind('computer', { min_h: 1, max_h: 1, h: 1, w: 12 }),
          kind('films:library', { app_id: 'films', app_name: 'Films', title: 'Library', reads: true }),
        ],
        widgets: [
          widget('head', 'computer', { h: 1, w: 12, settings: { machine: 'pc' } }),
          widget('films', 'films:library', { y: 1 }),
          widget('clock', 'clock', { x: 4, y: 1 }),
        ],
      };
    if (path.startsWith('/api/v1/home/board/data')) return { ok: true, widgets: { films: { ...FILMS, ...films } } };
    return {};
  });
  renderWithDashboard(
    <HomePage />,
    dashboardData(
      [
        service('films', 'Films', 'optional', {
          machine: 'pc',
          machine_name: 'Big PC',
          display_state: awake ? 'running' : 'asleep',
        }),
      ],
      { machines },
    ),
  );
  return fetchMock;
}

describe('Which computer a widget runs on', () => {
  it('keeps showing what a sleeping computer last said, with its age, and wakes it from its heading', async () => {
    show([HOME, machine('pc', 'Big PC', { state: 'asleep' })]);
    const films = await screen.findByRole('article', { name: 'Library' });
    await waitFor(() => expect(films).toHaveTextContent('412'));
    expect(films).toHaveTextContent('Big PC');
    await waitFor(() => expect(films).toHaveTextContent('5 h ago')); // drawn a moment after the figures
    // One button for the computer, none on its widgets.
    expect(within(films).queryByRole('button', { name: /Wake/ })).not.toBeInTheDocument();
    const heading = screen.getByText('Big PC', { selector: 'strong' }).closest('article')!;
    expect(heading).toHaveTextContent('Fell asleep 2 hours ago');
    fireEvent.click(within(heading).getByRole('button', { name: 'Wake it' }));
    expect(await screen.findByRole('dialog', { name: 'Wake Big PC?' })).toBeInTheDocument();
    // A clock runs nowhere in particular.
    expect(screen.getByRole('article', { name: 'Clock' })).not.toHaveTextContent('Mini');
  });

  it('names no computer when there is only one', async () => {
    show([{ ...HOME, id: 'pc' }], { state: 'ok', saved: false, updated_at: Date.now() / 1000 });
    const films = await screen.findByRole('article', { name: 'Library' });
    await waitFor(() => expect(films).toHaveTextContent('just now'));
    expect(films).not.toHaveTextContent('Mini');
  });

  it('asks again soon while something is being read, and draws the placeholder until there are figures', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const fetchMock = show([HOME, machine('pc', 'Big PC')], {
        state: 'loading',
        saved: false,
        refreshing: true,
        stats: [],
      });
      const asked = () =>
        fetchMock.mock.calls.filter(([path]) => String(path).startsWith('/api/v1/home/board/data')).length;
      const films = await screen.findByRole('article', { name: 'Library' });
      await waitFor(() => expect(asked()).toBeGreaterThan(0));
      const before = asked();
      expect(films.querySelector('.appw-skeleton')).not.toBeNull();
      // Well before the usual 30 seconds.
      await vi.advanceTimersByTimeAsync(2_500);
      expect(asked()).toBeGreaterThan(before);
      expect(asked()).toBeLessThan(before + 6);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('Sizes and the phone order', () => {
  it('offers each size once, within what the widget allows', () => {
    const labels = (item: HomeWidgetKind) => sizesOf(item, 12, 12).map(({ label, w, h }) => `${label} ${w}x${h}`);
    expect(labels(kind('a'))).toEqual(['Small 3x2', 'Medium 4x4', 'Wide 8x4']);
    expect(labels(kind('b', { max_w: 4, w: 3, h: 2 }))).toEqual(['Medium 3x2', 'Wide 4x2']);
  });

  it('lines up what a bigger widget covers under it, and moves the rest down', () => {
    const row = ['a', 'b', 'c', 'd'].map((id, index) => widget(id, 'x', { x: index * 3, y: 1, w: 3 }));
    const below = widget('e', 'computer', { y: 5, w: 12, h: 1 });
    const spots = resized([...row, below], 'b', { w: 8, h: 4 }, 12).map(({ id, x, y, w }) => [id, x, y, w]);
    expect(spots).toEqual([
      ['a', 0, 1, 3],
      ['b', 3, 1, 8],
      ['c', 0, 5, 3],
      ['d', 3, 5, 3],
      ['e', 0, 9, 12],
    ]);
    // Too wide for its place: it moves left as far as it must.
    expect(resized([widget('z', 'x', { x: 9, w: 3 })], 'z', { w: 8, h: 4 }, 12)[0]).toMatchObject({ x: 4, w: 8 });
  });

  it("follows the computer's order until the person makes the phone's own; new widgets go last", () => {
    const list = [widget('b', 'x', { y: 2 }), widget('a', 'x', { y: 0 }), widget('c', 'x', { y: 5 })];
    expect(phoneOrder(list).map(({ id }) => id)).toEqual(['a', 'b', 'c']);
    const own = [{ ...list[0], phone_order: 0 }, { ...list[1], phone_order: 1 }, list[2]];
    expect(phoneOrder(own).map(({ id }) => id)).toEqual(['b', 'a', 'c']);
  });

  it('puts small widgets side by side, and one without a partner across', () => {
    const small = (id: string) => widget(id, 'x', { w: 3, h: 2 });
    expect(halfOnPhone(small('a'), 12)).toBe(true);
    expect(halfOnPhone({ ...small('a'), phone_half: false }, 12)).toBe(false);
    expect([...halves([small('a'), small('b'), small('c'), widget('d', 'x'), small('e')], 12)]).toEqual(['a', 'b']);
    expect([...halves([widget('d', 'x', { phone_half: true }), widget('e', 'x')], 12)]).toEqual(['d']);
  });

  it('says how old figures are, then their date', () => {
    const ago = (seconds: number) => ageText(Date.now() - seconds * 1000);
    expect([ago(5), ago(300), ago(7300)]).toEqual(['just now', '5 min ago', '2 h ago']);
    expect(ago(3 * 86_400)).toMatch(/\d/);
    expect(ago(3 * 86_400)).not.toContain('ago');
  });
});
