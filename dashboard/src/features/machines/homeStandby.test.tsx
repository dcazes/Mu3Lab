import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { HomeStatus, MachineDetail, MachineView } from '../../api';
import { forgetApiAnswers } from '../../lib/useApi';
import { OfflineScreen, rememberAddresses } from '../../shell/StatusScreens';
import { dashboardData, renderWithDashboard, stubFetch } from '../../test/fixtures';
import { HandBackBanner, HomeStandbyPanel, StandInCard, WakeCard } from './HomeStandby';

afterEach(() => {
  cleanup();
  forgetApiAnswers();
  vi.unstubAllGlobals();
  window.localStorage.clear();
});

const view = (id: string, name: string, extra: Partial<MachineView> = {}): MachineView => ({
  id,
  name,
  icon: 'server',
  is_home: false,
  role: 'helper',
  power: 'sleeps',
  state: 'on',
  state_since: '',
  apps: 1,
  facts: {},
  idle_minutes: 60,
  wake_for_backups: false,
  ...extra,
});
const BIG = view('big', 'Big PC', { is_home: true, role: 'home', preferred_home: true });
const SMALL = view('small', 'Small PC', { can_stand_in: true });
const detail = (extra: Partial<MachineDetail> = {}): MachineDetail =>
  ({ ...view('small', 'Small PC'), tailnet_ip: '100.64.0.2', ...extra }) as MachineDetail;

const status = (extra: Partial<HomeStatus> = {}): HomeStatus => ({
  home: 'big',
  preferred_home: 'big',
  generation: 1,
  address_mode: 'swap',
  addresses: ['https://mu3lab.t.ts.net', 'https://small.t.ts.net'],
  stand_ins: [{ machine: 'small', copy_at: '', waiting: true }],
  settings: {
    copy_every: 'daily',
    hand_back: 'ask',
    stand_in_after_minutes: 30,
    stand_in_start: 'ask',
    move_before_turn_off: 'always',
  },
  ...extra,
});
const posts = (fetchMock: ReturnType<typeof stubFetch>) =>
  fetchMock.mock.calls
    .filter(([, init]) => ['POST', 'PATCH'].includes((init as RequestInit | undefined)?.method ?? ''))
    .map(([path, init]) => [path, JSON.parse(String((init as RequestInit).body ?? 'null'))]);

describe('Two machines that served apart', () => {
  const standIn = (extra: object) =>
    status({ stand_ins: [{ machine: 'small', copy_at: '', waiting: false, ...extra }] as HomeStatus['stand_ins'] });

  it('asks whose vault password to keep, and sends nothing until everyone has an answer', async () => {
    const people = [
      { email: 'ana@example.test', reason: 'password' },
      { email: 'ben@example.test', reason: 'accounts' },
    ];
    const fetchMock = stubFetch((path) =>
      path.endsWith('/sync-answers')
        ? { ok: true, job: { id: 'j1', state: 'queued' } }
        : path.startsWith('/api/v1/machines/home')
          ? standIn({ sync_state: 'needs_answer', sync_people: people })
          : undefined,
    );
    renderWithDashboard(<HomeStandbyPanel machines={[BIG, SMALL]} />, dashboardData([]));
    const combine = await screen.findByRole('button', { name: 'Combine them' });
    const small = screen.getAllByText('The one on Small PC');
    fireEvent.click(small[0]);
    expect(combine).toHaveProperty('disabled', true);
    fireEvent.click(small[1]);
    fireEvent.click(combine);
    await waitFor(() =>
      expect(posts(fetchMock)).toContainEqual([
        '/api/v1/machines/small/sync-answers',
        { answers: { 'ana@example.test': 'theirs', 'ben@example.test': 'theirs' } },
      ]),
    );
  });

  it('says what was decided where both had changed the same thing', async () => {
    const told = ["ana's password was different on the two computers. The newer one was kept."];
    stubFetch((path) =>
      path.startsWith('/api/v1/machines/home')
        ? standIn({ sync_state: 'done', sync_at: new Date().toISOString(), sync_told: told })
        : undefined,
    );
    renderWithDashboard(<HomeStandbyPanel machines={[BIG, SMALL]} />, dashboardData([]));
    fireEvent.click(await screen.findByRole('button', { name: /Home and standby/ }));
    expect(await screen.findByText(told[0])).toBeTruthy();
  });
});

describe('Home and standby', () => {
  it('changes a setting, and says the copy waits for a machine that is off', async () => {
    const fetchMock = stubFetch((path) => (path.startsWith('/api/v1/machines/home') ? status() : undefined));
    renderWithDashboard(<HomeStandbyPanel machines={[BIG, SMALL]} />, dashboardData([]));
    // Folded to one line until opened.
    expect(await screen.findByText('Home: Big PC · copies once a day · asks before moving back')).toBeInTheDocument();
    expect(screen.queryByRole('combobox')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /Home and standby/ }));
    expect(screen.getByText(/changes wait for it to be on/)).toBeInTheDocument();
    expect(screen.getByText(/this address follows it/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /Copy sign-in, passwords and settings/ }));
    fireEvent.click(screen.getByRole('option', { name: 'Every hour' }));
    await waitFor(() =>
      expect(posts(fetchMock)).toContainEqual(['/api/v1/machines/home-settings', { copy_every: 'hourly' }]),
    );
  });

  it('lets the stand-in take over by itself, and says when the address can’t follow', async () => {
    const auto = { ...status().settings!, stand_in_start: 'auto' as const };
    let answer = status();
    const fetchMock = stubFetch((path) => (path.startsWith('/api/v1/machines/home') ? answer : undefined));
    renderWithDashboard(<HomeStandbyPanel machines={[BIG, SMALL]} />, dashboardData([]));
    fireEvent.click(await screen.findByRole('button', { name: /Home and standby/ }));
    expect(screen.getByText('Offer to stand in once the home has been silent for')).toBeInTheDocument();
    answer = status({ settings: auto, address_mode: 'own' });
    fireEvent.click(screen.getByRole('radio', { name: 'Take over by itself' }));
    await waitFor(() =>
      expect(posts(fetchMock)).toContainEqual(['/api/v1/machines/home-settings', { stand_in_start: 'auto' }]),
    );
    expect(await screen.findByText('Take over once the home has been off for')).toBeInTheDocument();
    expect(screen.getByText(/can’t happen until Mu3Lab may rename machines/)).toBeInTheDocument();
  });

  it('warns, with a check, when Mu3Lab may not rename machines', async () => {
    stubFetch((path) => (path.startsWith('/api/v1/machines/home') ? status({ address_mode: 'own' }) : undefined));
    renderWithDashboard(<HomeStandbyPanel machines={[BIG, SMALL]} />, dashboardData([]));
    expect(await screen.findByText('The address changes when home moves')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Check rename permission' })).toBeInTheDocument();
  });

  it('asks administrators to move home back once the usual home is back, and Not now snoozes it', async () => {
    const fetchMock = stubFetch((path) =>
      path === '/api/v1/machines/home' || path === '/api/v1/machines/hand-back/snooze'
        ? status({ home: 'small', hand_back_offer: 'big' })
        : undefined,
    );
    renderWithDashboard(<HandBackBanner />, dashboardData([], { machines: [BIG, SMALL] }));
    expect(await screen.findByText('Big PC is back. Move home back to it?')).toBeInTheDocument();
    // Moving back pauses everyone's sign-in, so it asks first.
    fireEvent.click(screen.getByRole('button', { name: 'Move home back' }));
    expect(await screen.findByText(/pause for about a minute/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(posts(fetchMock).map(([path]) => path)).not.toContain('/api/v1/machines/big/make-home');
    fireEvent.click(screen.getByRole('button', { name: 'Not now' }));
    await waitFor(() => expect(posts(fetchMock).map(([path]) => path)).toContain('/api/v1/machines/hand-back/snooze'));
  });
});

describe('standing in', () => {
  it('needs the passphrase twice, then sets the machine up', async () => {
    const fetchMock = stubFetch((path) =>
      path === '/api/v1/machines/small/stand-in'
        ? { ok: true, job: { id: 'j1' } }
        : path === '/api/v1/jobs/j1'
          ? {
              job: {
                id: 'j1',
                service_id: 'system:machines',
                action: 'stand-in-setup',
                state: 'failed',
                detail: 'No SSH.',
              },
              events: [],
            }
          : undefined,
    );
    renderWithDashboard(<StandInCard machine={detail()} onChange={vi.fn()} />, dashboardData([]));
    fireEvent.click(screen.getByRole('button', { name: 'Set up standing in' }));
    const setUp = screen.getByRole('button', { name: 'Set up' });
    fireEvent.change(screen.getByLabelText(/Takeover passphrase/), { target: { value: 'correct horse battery' } });
    fireEvent.change(screen.getByLabelText('Type it again'), { target: { value: 'correct horse' } });
    expect(screen.getByText('The two don’t match.')).toBeInTheDocument();
    expect(setUp).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Type it again'), { target: { value: 'correct horse battery' } });
    fireEvent.click(setUp);
    await waitFor(() =>
      expect(posts(fetchMock)).toContainEqual([
        '/api/v1/machines/small/stand-in',
        { enabled: true, passphrase: 'correct horse battery' },
      ]),
    );
    // The job's window opens, so a failure is never silent.
    expect(await screen.findByText('No SSH.')).toBeInTheDocument();
  });

  it('shows a running set-up instead of the button, and why the last one stopped', () => {
    stubFetch(() => undefined);
    const job = { job_id: 'j1', action: 'stand-in-setup', state: 'running', detail: 'Setting up.' } as const;
    const { unmount } = renderWithDashboard(
      <StandInCard machine={detail({ stand_in_job: job })} onChange={vi.fn()} />,
      dashboardData([]),
    );
    expect(screen.getByRole('button', { name: 'See progress' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Set up standing in' })).toBeNull();
    unmount();
    renderWithDashboard(
      <StandInCard
        machine={detail({ stand_in_job: { ...job, state: 'failed', detail: 'Small PC didn’t answer.' } })}
        onChange={vi.fn()}
      />,
      dashboardData([]),
    );
    expect(screen.getByRole('alert')).toHaveTextContent('Small PC didn’t answer.');
    expect(screen.getByRole('button', { name: 'Set up standing in' })).toBeInTheDocument();
  });

  it('names the page to open on a machine that is set up', () => {
    stubFetch(() => undefined);
    renderWithDashboard(
      <StandInCard machine={detail({ can_stand_in: true, standby_copy_at: '' })} onChange={vi.fn()} />,
      dashboardData([]),
    );
    expect(screen.getByText(/http:\/\/100\.64\.0\.2:7731\/stand-in/)).toBeInTheDocument();
  });
});

describe('the wake switches', () => {
  it('greys what the hardware can’t do, with how to fix it, and switches what it can', async () => {
    const fetchMock = stubFetch((path) => (path === '/api/v1/machines/small/wake-switch' ? detail() : undefined));
    renderWithDashboard(
      <WakeCard
        machine={detail({ facts: { wol: 'none', wowlan: 'supported', wake_switch: true } })}
        onChange={vi.fn()}
      />,
      dashboardData([]),
    );
    expect(screen.getByRole('switch', { name: /network cable/ })).toBeDisabled();
    expect(screen.getByText(/startup settings/)).toBeInTheDocument();
    expect(screen.getByText(/“Wake on LAN”/)).toBeInTheDocument();
    expect(screen.getByText(/never shut down/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('switch', { name: 'Wake by Wi-Fi' }));
    await waitFor(() =>
      expect(posts(fetchMock)).toContainEqual(['/api/v1/machines/small/wake-switch', { kind: 'wifi', on: true }]),
    );
  });

  it('says to run the installer when the switches aren’t allowed yet', () => {
    stubFetch(() => undefined);
    renderWithDashboard(
      <WakeCard machine={detail({ facts: { wol: 'supported' } })} onChange={vi.fn()} />,
      dashboardData([]),
    );
    expect(screen.getByRole('switch', { name: /network cable/ })).toBeDisabled();
    expect(screen.getByText(/run Mu3Lab’s installer/)).toBeInTheDocument();
    expect(screen.getByText('./install.sh')).toBeInTheDocument();
  });
});

describe('the offline screen', () => {
  it('tries the other addresses it remembers and opens the first that answers', async () => {
    rememberAddresses(['https://mu3lab.t.ts.net', 'https://small.t.ts.net']);
    const assign = vi.fn();
    vi.stubGlobal('location', { ...window.location, origin: 'https://mu3lab.t.ts.net', assign });
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        if (url.startsWith('https://small.t.ts.net')) return new Response('');
        throw new TypeError('Failed to fetch');
      }),
    );
    const retry = vi.fn();
    render(<OfflineScreen retry={retry} />);
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith('https://small.t.ts.net'));
    expect(retry).not.toHaveBeenCalled();
  });

  it('only retries with nothing else remembered', () => {
    const retry = vi.fn();
    render(<OfflineScreen retry={retry} />);
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(retry).toHaveBeenCalled();
  });
});
