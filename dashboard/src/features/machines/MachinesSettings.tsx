import { ChevronRight, Moon, Plus, Server } from 'lucide-react';
import { useState } from 'react';
import type { MachineView, MachinesResponse } from '../../api';
import { Button } from '../../components/Button';
import { AppIcon } from '../../components/AppIcon';
import { EmptyState, PageHeader } from '../../components/Layout';
import { Badge, Dot } from '../../components/Status';
import { Meter, Summary } from '../../components/Viz';
import { bytes } from '../../lib/format';
import { Link } from '../../lib/router';
import { useDashboard } from '../../state/dashboard';
import { useMachineSystem } from './useMachineSystem';
import { jobActive, JOB_POLL_MS } from '../../lib/jobs';
import { useApi } from '../../lib/useApi';
import { AddMachineDialog } from './AddMachineDialog';
import { HandBackBanner, HomeStandbyPanel } from './HomeStandby';
import { MachineSetupStatus } from './MachineSetup';
import { displayName, drivesOf, MachineGlyph, STATE } from './machineText';

const POWER = { always_on: 'Always on', sleeps: 'Sleeps when idle' } as const;
const ICONS_SHOWN = 10;

/** One machine on the map: the whole tile opens its page; the apps on it as icons; how full its memory and disk are. */
function MachineTile({ machine, onChange }: { machine: MachineView; onChange: () => void }) {
  const { data } = useDashboard();
  const { system } = useMachineSystem(machine.id);
  const state = STATE[machine.state];
  const settingUp = machine.state === 'joining';
  const apps = data.services.services.filter(
    (service) => service.installed && (service.machine ? service.machine === machine.id : machine.is_home),
  );
  const drive = drivesOf(machine).find((item) => item.mount === '/') ?? drivesOf(machine)[0];
  return (
    <div className={`machine-tile${machine.is_home ? ' is-home' : ''}`}>
      <div className="machine-head">
        <span className="machine-icon">
          <MachineGlyph icon={machine.icon} />
        </span>
        <div className="machine-title">
          <h2>
            <Link to={`/settings/machine/${encodeURIComponent(machine.id)}`} className="machine-tile-link">
              {displayName(machine.name)}
            </Link>
          </h2>
          <p className="muted">
            {machine.is_home
              ? `Home machine${machine.preferred_home ? '' : ' for now'}`
              : machine.preferred_home
                ? `Usual home · ${POWER[machine.power]}`
                : POWER[machine.power]}
          </p>
        </div>
        <Badge tone={state.tone}>
          {machine.state === 'asleep' ? (
            <Moon className="state-moon" size={11} strokeWidth={2.25} aria-hidden="true" />
          ) : (
            <Dot tone={state.tone} />
          )}
          {state.label}
        </Badge>
        <ChevronRight className="machine-chevron" aria-hidden="true" />
      </div>
      {!settingUp && (
        <>
          <div className="machine-apps">
            <span className="machine-app-icons">
              {apps.slice(0, ICONS_SHOWN).map((service) => (
                <span key={service.id} title={service.name}>
                  <AppIcon id={service.id} size="sm" />
                </span>
              ))}
              {apps.length > ICONS_SHOWN && <span className="machine-more">+{apps.length - ICONS_SHOWN}</span>}
            </span>
            <span className="muted">{machine.apps === 1 ? '1 app' : `${machine.apps} apps`}</span>
          </div>
          <div className="machine-meters">
            {system && (
              <Meter
                label="Memory"
                percent={system.memory.percent}
                detail={`${bytes(system.memory.used)} of ${bytes(system.memory.total)}`}
              />
            )}
            {drive && (
              <Meter
                label="Disk"
                percent={(drive.used / Math.max(drive.total, 1)) * 100}
                detail={`${bytes(Math.max(0, drive.total - drive.used))} free of ${bytes(drive.total)}`}
              />
            )}
          </div>
        </>
      )}
      <div className="machine-tile-setup">
        <MachineSetupStatus machine={machine} onChange={onChange} />
      </div>
    </div>
  );
}

/** "2 machines on · 33 apps at home, 7 on Dak MS 7B48": what is true now, before any machine's details. */
function summaryLine(machines: MachineView[]) {
  const on = machines.filter((m) => m.state === 'on').length;
  const apps = machines
    .filter((m) => m.state !== 'joining')
    .map((m) =>
      m.is_home ? `${m.apps} ${m.apps === 1 ? 'app' : 'apps'} at home` : `${m.apps} on ${displayName(m.name)}`,
    );
  const first =
    machines.length === 1
      ? '1 machine'
      : on === machines.length
        ? `${on} machines on`
        : `${on} of ${machines.length} machines on`;
  return [first, apps.join(', ')].filter(Boolean).join(' · ');
}

/** Settings > Machines: the computers Mu3Lab runs on (docs/multi-machine-plan.md 8.8). */
export function MachinesSettings() {
  const list = useApi<MachinesResponse>('/api/v1/machines', {
    interval: (latest) =>
      latest?.machines.some((m) => m.state === 'joining' || (m.setup && jobActive(m.setup.state))) ? JOB_POLL_MS : 0,
  });
  const [adding, setAdding] = useState(false);
  const machines = [...(list.data?.machines ?? [])].sort(
    (a, b) => Number(b.is_home) - Number(a.is_home) || a.name.localeCompare(b.name),
  );
  const add = (
    <Button variant="primary" icon={Plus} onClick={() => setAdding(true)}>
      Add a machine
    </Button>
  );
  return (
    <>
      <PageHeader
        title="Machines"
        description="The computers Mu3Lab runs on. The home machine keeps sign-in, passwords and this dashboard; other machines run apps and can sleep when idle."
        actions={add}
      />
      {list.error && !list.data && <p className="error-text">{list.error}</p>}
      <HandBackBanner />
      <HomeStandbyPanel machines={machines} />
      {machines.length > 0 && (
        <Summary tone={machines.every((m) => m.state === 'on') ? 'green' : 'amber'}>{summaryLine(machines)}</Summary>
      )}
      <div className="machine-map">
        {machines.slice(0, 1).map((machine) => (
          <MachineTile key={machine.id} machine={machine} onChange={() => void list.reload()} />
        ))}
        {machines.length > 1 && (
          <div className="machine-others">
            {machines.slice(1).map((machine) => (
              <MachineTile key={machine.id} machine={machine} onChange={() => void list.reload()} />
            ))}
          </div>
        )}
      </div>
      {list.data && machines.length <= 1 && (
        <EmptyState icon={Server} title="Only this computer so far" action={add}>
          Add a computer to run heavy apps that don't need to be on all the time, like local AI models, or to spread
          apps over two computers.
        </EmptyState>
      )}
      <AddMachineDialog
        open={adding}
        home={machines.find((m) => m.is_home)}
        onClose={() => {
          setAdding(false);
          void list.reload();
        }}
      />
    </>
  );
}
