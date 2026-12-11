import { AlertTriangle, Moon, Power } from 'lucide-react';
import { useState } from 'react';
import { type MachineDetail, patchJsonApi, postJsonApi } from '../../api';
import { Button } from '../../components/Button';
import { Callout, Card, EmptyState, PageHeader } from '../../components/Layout';
import { Picker } from '../../components/Picker';
import { Segmented } from '../../components/Segmented';
import { toastUndo } from '../../lib/undo';
import { errorText } from '../../lib/format';
import { useApi } from '../../lib/useApi';
import { DriveBar, Meter, Summary } from '../../components/Viz';
import { bytes } from '../../lib/format';
import { useDashboard, useIsAdmin } from '../../state/dashboard';
import { Mu3LabStopped, StandInCard, WakeCard } from './HomeStandby';
import { useMachineSystem } from './useMachineSystem';
import { LeaveMachineCard } from './LeaveMachine';
import { MakeHomeCard } from './MakeHomeDialog';
import { AppsCard, HardwareCard, NetworkCard, OldCopiesCard } from './MachineCards';
import { MachineSetupStatus } from './MachineSetup';
import { displayName, drivesOf, factsLine, lastSeenText, STATE, whenText } from './machineText';
import { useMachineJob, useWake } from './wake';

const LOOK_MS = 5000;

/** The "Keep awake" choices as the server takes them: a time, "always", or null to stop. */
function keepAwakeUntil(choice: string): string | null {
  if (choice === 'always') return 'always';
  if (choice === '1h') return new Date(Date.now() + 3600_000).toISOString();
  if (choice === 'tonight' || choice === 'tomorrow') {
    const end = new Date();
    end.setHours(23, 0, 0, 0);
    if (choice === 'tomorrow') end.setDate(end.getDate() + 1);
    return end.toISOString();
  }
  return null;
}

function keepAwakeChoice(until: string | null | undefined): string {
  if (until === 'always') return 'always';
  return until && Date.parse(until) > Date.now() ? 'until' : 'none';
}

/** After a failed wake or test: the likely causes, in the words of the plan (12.4). */
function DidntWake({ machine, home, onTest }: { machine: MachineDetail; home: string; onTest: () => void }) {
  return (
    <>
      <Callout
        tone="warning"
        icon={AlertTriangle}
        title={`${displayName(machine.name)} didn’t wake`}
        action={<Button onClick={onTest}>Test again</Button>}
      />
      <ol className="machine-steps">
        <li>
          In {displayName(machine.name)}’s startup settings (the screen before it starts, often opened with Del or F2),
          turn on waking by network: “Wake on LAN”, sometimes “Power On by PCI-E” or “Resume by LAN”.
        </li>
        <li>Keep it connected by cable to the same router as {home}.</li>
        <li>Some computers only wake from sleep, not when shut down: use Sleep.</li>
      </ol>
    </>
  );
}

function PowerCard({
  machine,
  home,
  failed,
  onChange,
}: {
  machine: MachineDetail;
  home: string;
  failed: boolean;
  onChange: () => void;
}) {
  const job = useMachineJob();
  const [error, setError] = useState('');
  const sleeps = machine.power === 'sleeps';
  const on = machine.state === 'on';
  const path = `/api/v1/machines/${encodeURIComponent(machine.id)}`;
  // Each change saves at once; Undo puts back what it was.
  const attempt = async (work: () => Promise<unknown>, undo: () => Promise<unknown>) => {
    setError('');
    try {
      await work();
      onChange();
      toastUndo(
        'Saved',
        () => void undo().then(onChange, (cause) => setError(errorText(cause))),
        `machine-${machine.id}`,
      );
    } catch (cause) {
      setError(errorText(cause));
    }
  };
  const patch = (changes: Record<string, unknown>, before: Record<string, unknown>) =>
    attempt(
      () => patchJsonApi(path, changes),
      () => patchJsonApi(path, before),
    );
  const saveMinutes = (value: string) => {
    const minutes = Number(value);
    if (minutes === machine.idle_minutes) return;
    if (!Number.isInteger(minutes) || minutes < 10 || minutes > 1440) return setError('Pick a number from 10 to 1440.');
    void patch({ idle_minutes: minutes }, { idle_minutes: machine.idle_minutes });
  };
  const keepAwake = (choice: string) =>
    attempt(
      () => postJsonApi(`${path}/keep-awake`, { until: keepAwakeUntil(choice) }),
      () => postJsonApi(`${path}/keep-awake`, { until: machine.keep_awake_until ?? null }),
    );
  const kept = keepAwakeChoice(machine.keep_awake_until);
  const tonight = new Date().getHours() < 23;
  return (
    <Card title="Power">
      <div className="form">
        <div className="field">
          <span>How it runs</span>
          <Segmented
            label="How it runs"
            value={machine.power}
            options={[
              { value: 'sleeps', label: 'Sleeps when idle' },
              { value: 'always_on', label: 'Always on' },
            ]}
            onChange={(power) => void patch({ power }, { power: machine.power })}
          />
        </div>
        {error && (
          <p className="error-text" role="alert">
            {error}
          </p>
        )}
        {sleeps && (
          <>
            <label className="field">
              <span>Sleep after (minutes without use, 10 to 1440)</span>
              <input
                type="number"
                min={10}
                max={1440}
                key={machine.idle_minutes}
                defaultValue={machine.idle_minutes}
                onBlur={(event) => saveMinutes(event.target.value)}
                onKeyDown={(event) => event.key === 'Enter' && event.currentTarget.blur()}
              />
            </label>
            <label className="switch-field">
              <span className="switch-label">Wake it for the weekly backup</span>
              <input
                type="checkbox"
                role="switch"
                aria-label="Wake it for the weekly backup"
                checked={machine.wake_for_backups}
                onChange={(event) =>
                  void patch({ wake_for_backups: event.target.checked }, { wake_for_backups: machine.wake_for_backups })
                }
              />
            </label>
            <Picker
              label="Keep awake"
              value={kept}
              options={[
                { value: 'none', label: 'Not now' },
                { value: '1h', label: '1 hour' },
                tonight
                  ? { value: 'tonight', label: 'Until tonight 23:00' }
                  : { value: 'tomorrow', label: 'Until tomorrow 23:00' },
                ...(kept === 'until'
                  ? [{ value: 'until', label: `Until ${whenText(new Date(machine.keep_awake_until ?? ''))}` }]
                  : []),
                { value: 'always', label: 'Always' },
              ]}
              onChange={(choice) => void keepAwake(choice)}
            />
            <div className="machine-actions">
              <Button icon={Moon} disabled={!on} onClick={() => void job(machine, 'sleep')}>
                Put to sleep now
              </Button>
              <Button disabled={!on} onClick={() => void job(machine, 'test-wake')}>
                Test sleep and wake
              </Button>
            </div>
            {machine.wake_seconds ? <p className="muted">Last woke in {machine.wake_seconds} s.</p> : null}
          </>
        )}
        {failed && (
          <DidntWake machine={machine} home={home} onTest={() => void job(machine, on ? 'test-wake' : 'wake')} />
        )}
      </div>
    </Card>
  );
}

/** When an asleep or offline machine went quiet: the page's one time for it. Offline is dated by its last answer. */
function quietSince(machine: MachineDetail): string {
  if (machine.state === 'offline') return machine.last_seen || machine.state_since || '';
  return machine.state === 'asleep' ? (machine.state_since ?? '') : '';
}

/** The strip of meters and one bar per drive: how full this machine is, before any setting. Greyed and dated when it isn't on. */
function MachinePicture({ machine }: { machine: MachineDetail }) {
  const { system } = useMachineSystem(machine.id);
  const drives = drivesOf(machine);
  const stale = machine.state !== 'on';
  return (
    <div className={`machine-picture${stale ? ' machine-glance is-stale' : ''}`}>
      {stale && !quietSince(machine) && <p className="muted">{lastSeenText(machine)}</p>}
      {system && (
        <div className="machine-meters machine-meters-strip">
          <Meter
            label="Memory"
            percent={system.memory.percent}
            detail={`${bytes(system.memory.used)} of ${bytes(system.memory.total)}`}
          />
          {system.gpu && system.gpu.total > 0 && (
            <Meter
              label="Graphics memory"
              percent={(system.gpu.used / system.gpu.total) * 100}
              detail={`${bytes(system.gpu.used)} of ${bytes(system.gpu.total)}`}
            />
          )}
          {!stale && (
            <Meter label="Processor" percent={system.cpu_percent} detail={`${Math.round(system.cpu_percent)}%`} />
          )}
        </div>
      )}
      {drives.map((drive) => (
        <DriveBar
          key={drive.mount}
          name={<span title={drive.mount}>{drive.name}</span>}
          total={drive.total}
          used={drive.used}
          free={drive.free}
          muted={stale}
        />
      ))}
    </div>
  );
}

/** One computer's page: its state, how it sleeps and wakes, and its set-up. Hardware, apps and the rest come with later phases. */
export function MachinePage({ id }: { id?: string }) {
  const machine = useApi<MachineDetail>(id ? `/api/v1/machines/${encodeURIComponent(id)}` : null, {
    interval: LOOK_MS,
  });
  const wake = useWake();
  const { data } = useDashboard();
  const isAdmin = useIsAdmin();
  const breadcrumb = { label: 'Machines', to: '/settings/machines' };
  if (!machine.data)
    return (
      <>
        <PageHeader title="Machine" breadcrumb={breadcrumb} />
        {machine.error ? (
          <EmptyState title="Machine not found">{machine.error}</EmptyState>
        ) : (
          <div className="machine-skeleton" aria-busy="true" aria-label="Loading the machine">
            <i />
            <i />
            <i />
          </div>
        )}
      </>
    );
  const detail = machine.data;
  const homeMachine = data.machines?.find((item) => item.is_home);
  const home = homeMachine ? displayName(homeMachine.name) : 'the home machine';
  // shortcut: job rows have no machine id, so a failed wake is matched by its sentence starting with the machine's name; upgrade when Job carries the machine.
  const lastWake = data.jobs.jobs.find(
    (job) => job.service_id === 'system:machines' && (job.action === 'wake' || job.action === 'test-wake'),
  );
  const failed =
    detail.state !== 'on' &&
    lastWake?.state === 'failed' &&
    lastWake.error_code === 'wake_failed' &&
    lastWake.detail.startsWith(detail.name);
  const from = quietSince(detail) || (detail.state === 'on' ? '' : detail.state_since);
  const state = `${STATE[detail.state]?.label ?? detail.state}${from ? ` since ${whenText(new Date(from))}` : ''}`;
  const wakeable = ['asleep', 'offline'].includes(detail.state);
  // A wake is a network message: it only works when one of the machine's wake switches is on.
  const wakeBlocked =
    detail.facts.wol !== 'enabled' && detail.facts.wowlan !== 'enabled'
      ? `${displayName(detail.name)} can't be woken from the network yet. Press its power button; once it's on, turn on waking under "Waking over the network" here.`
      : '';
  const dangerous = isAdmin && !detail.is_home && detail.state !== 'joining';
  const apps = detail.apps === 1 ? '1 app' : `${detail.apps} apps`;
  return (
    <>
      <PageHeader
        title={displayName(detail.name)}
        description={factsLine(detail, { withDrives: false })}
        breadcrumb={breadcrumb}
        actions={
          wakeable && (
            <Button icon={Power} disabled={Boolean(wakeBlocked)} title={wakeBlocked} onClick={() => void wake(detail)}>
              Wake
            </Button>
          )
        }
        help={
          <>
            <p>This page shows how one computer is doing and how Mu3Lab treats it.</p>
            <p>
              Power decides whether it sleeps when idle or stays on; changes save at once. The apps listed run on this
              computer, and Move… sends one to another.
            </p>
            <p>
              Remove deletes Mu3Lab from the machine; Forget drops it from the list when it is gone for good. Moving the
              home here is only offered while it is on.
            </p>
          </>
        }
      />
      {wakeable && wakeBlocked && <p className="muted">{wakeBlocked}</p>}
      <MachineSetupStatus machine={detail} onChange={() => void machine.reload()} />
      <Mu3LabStopped machine={detail} onChange={() => void machine.reload()} />
      {detail.state !== 'joining' && (
        <Summary tone={STATE[detail.state]?.tone ?? 'gray'} picture={<MachinePicture machine={detail} />}>
          {[state, apps].join(' · ')}
        </Summary>
      )}
      {!detail.is_home && detail.state !== 'joining' && (
        <PowerCard machine={detail} home={home} failed={failed} onChange={() => void machine.reload()} />
      )}
      {detail.state !== 'joining' && (
        <>
          <AppsCard machine={detail} />
          <OldCopiesCard machine={detail} onChange={() => void machine.reload()} />
          <HardwareCard machine={detail} />
          <NetworkCard machine={detail} />
          <StandInCard machine={detail} onChange={() => void machine.reload()} />
          <WakeCard machine={detail} onChange={() => void machine.reload()} />
          {dangerous && (
            <section className="danger-zone" aria-labelledby="danger-zone-title">
              <h2 id="danger-zone-title">Danger zone</h2>
              <MakeHomeCard machine={detail} />
              <LeaveMachineCard machine={detail} />
            </section>
          )}
        </>
      )}
    </>
  );
}
