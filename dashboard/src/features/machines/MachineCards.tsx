import { ChevronRight, MoreHorizontal } from 'lucide-react';
import { useState } from 'react';
import { type JobResponse, type MachineDetail, type MachineView, postJsonApi, type SystemResponse } from '../../api';
import { AppIcon } from '../../components/AppIcon';
import { Button } from '../../components/Button';
import { useConfirm } from '../../components/Dialog';
import { Menu } from '../../components/Menu';
import { Card, Facts } from '../../components/Layout';
import { ShowMore } from '../../components/ShowMore';
import { DriveBar, Meter } from '../../components/Viz';
import { bytes } from '../../lib/format';
import { navigate } from '../../lib/router';
import { stateLabel } from '../../lib/services';
import { useAction } from '../../lib/useAction';
import { useDashboard, useIsAdmin, useMachine } from '../../state/dashboard';
import { JobDialog } from '../activity/JobDialog';
import { cpuName, displayName, drivesOf, lastSeenText, notAnswering } from './machineText';
import { MoveAppDialog } from './MoveAppDialog';

/**
 * How full a machine is: memory, and one thin bar per drive. A machine that isn't on shows its last
 * report greyed out and labelled with when it was seen, never as if it were live.
 */
export function MachineGlance({ machine, system }: { machine: MachineView; system: SystemResponse | null }) {
  const stale = machine.state !== 'on';
  return (
    <div className={`machine-glance${stale ? ' is-stale' : ''}`}>
      {stale && <p className="muted">{lastSeenText(machine)}</p>}
      {system && (
        <div className="machine-meters">
          <Meter
            label="Memory"
            percent={system.memory.percent}
            detail={`${bytes(system.memory.used)} of ${bytes(system.memory.total)}`}
          />
        </div>
      )}
      {drivesOf(machine).map((drive) => (
        <DriveBar
          key={drive.mount}
          name={drive.name}
          total={drive.total}
          used={drive.used}
          free={drive.free}
          muted={stale}
        />
      ))}
    </div>
  );
}

/** The apps placed on this machine, with Move… for administrators and a way to install another here. */
export function AppsCard({ machine }: { machine: MachineDetail }) {
  const { data } = useDashboard();
  const isAdmin = useIsAdmin();
  const { select } = useMachine();
  const [moving, setMoving] = useState('');
  const apps = [...(machine.app_list ?? [])].sort((a, b) => a.name.localeCompare(b.name));
  const moved = data.services.services.find((service) => service.id === moving);
  const silent = notAnswering(machine);
  // Running apps (and any that need a look) first; the ones stopped on purpose fold away.
  const stopped = silent ? [] : apps.filter((app) => app.state === 'stopped');
  const shown = apps.filter((app) => !stopped.includes(app));
  const tile = (app: (typeof apps)[number]) => {
    const service = data.services.services.find((item) => item.id === app.id);
    return (
      <li className="machine-app" key={app.id}>
        <AppIcon id={app.id} size="md" />
        <span className="machine-app-text">
          <b>{app.name}</b>
          <small>
            {silent
              ? 'Unknown: machine not answering'
              : (stateLabel[app.state as keyof typeof stateLabel] ?? app.state)}
          </small>
        </span>
        {isAdmin && service && (
          <Menu
            label={`Actions for ${app.name}`}
            trigger={{ className: 'btn btn-ghost btn-sm btn-icon', children: <MoreHorizontal /> }}
            items={[{ label: 'Move…', onSelect: () => setMoving(app.id) }]}
          />
        )}
      </li>
    );
  };
  return (
    <Card
      title={`Apps on ${displayName(machine.name)}`}
      actions={
        isAdmin && (
          <Button
            size="sm"
            disabled={silent}
            title={
              silent
                ? `${displayName(machine.name)} isn’t answering, so nothing can be installed on it now.`
                : undefined
            }
            onClick={() => void select(machine.id).then(() => navigate('/apps/discover'))}
          >
            Install an app here
          </Button>
        )
      }
    >
      {apps.length === 0 && <p className="muted card-note">No apps here yet.</p>}
      <ul className="machine-app-grid">{shown.map(tile)}</ul>
      {stopped.length > 0 && (
        <div className="rows">
          <ShowMore
            count={stopped.length}
            label={`${stopped.length} stopped`}
            icons={stopped.slice(0, 8).map((app) => (
              <AppIcon key={app.id} id={app.id} size="sm" />
            ))}
          >
            <ul className="machine-app-grid">{stopped.map(tile)}</ul>
          </ShowMore>
        </div>
      )}
      {moved && <MoveAppDialog service={moved} onClose={() => setMoving('')} />}
    </Card>
  );
}

/** What the machine reported about its hardware; rows are left out when it didn't. */
export function HardwareCard({ machine }: { machine: MachineDetail }) {
  const { facts } = machine;
  const gpu =
    facts.gpu_kind !== 'cpu' && facts.gpu_name
      ? `${facts.gpu_name}${facts.gpu_memory_bytes ? ` ${bytes(facts.gpu_memory_bytes)}` : ''}`
      : '';
  const items = [
    { label: 'Processor', value: facts.cpu_model && cpuName(facts.cpu_model) },
    { label: 'Cores', value: facts.cores ? String(facts.cores) : '' },
    { label: 'Memory', value: facts.memory_bytes ? bytes(facts.memory_bytes) : '' },
    { label: 'Graphics card', value: gpu },
  ].filter((item) => item.value);
  if (!items.length) return null;
  return (
    <Card title="Hardware">
      <Facts items={items} />
    </Card>
  );
}

/** The agent as people know it: the date it was built when the version carries one, else its short code. */
const agentText = (version: string) => {
  const date = version.match(/\d{4}-\d{2}-\d{2}/)?.[0];
  return date ? `Version from ${new Date(date).toLocaleDateString([], { dateStyle: 'medium' })}` : version.slice(0, 7);
};

/** The home address and Wake-on-LAN up front; the network's own details and the agent fold under Advanced. */
export function NetworkCard({ machine }: { machine: MachineDetail }) {
  const wol = machine.facts.wol;
  const items = [
    { label: 'Private name', value: machine.dns_name },
    { label: 'Home address', value: machine.lan_ip },
    { label: 'Wake-on-LAN', value: machine.is_home || !wol ? '' : wol === 'enabled' ? 'Enabled' : 'Not available' },
  ].filter((item) => item.value);
  const advanced = [
    { label: 'Tailscale address', value: machine.tailnet_ip },
    { label: 'Home network', value: machine.lan_cidr },
    { label: 'Mu3Lab agent', value: machine.agent_version && agentText(machine.agent_version) },
  ].filter((item) => item.value);
  if (!items.length && !advanced.length) return null;
  return (
    <Card title="Network">
      {items.length > 0 && <Facts items={items} />}
      {advanced.length > 0 && (
        <details className="machine-advanced">
          <summary>
            <ChevronRight aria-hidden="true" />
            Advanced
          </summary>
          <Facts items={advanced} />
        </details>
      )}
    </Card>
  );
}

/** What moves left on this machine, with Delete for administrators (the same confirm as an app's old copy). */
export function OldCopiesCard({ machine, onChange }: { machine: MachineDetail; onChange: () => void }) {
  const confirm = useConfirm();
  const isAdmin = useIsAdmin();
  const { data, refresh } = useDashboard();
  const { pending, run } = useAction();
  const [jobId, setJobId] = useState<string | null>(null);
  const copies = machine.old_copies ?? [];
  if (!copies.length) return null;
  const remove = async (id: string, name: string, size: number) => {
    const home = id === 'home';
    if (
      !(await confirm({
        title: home ? 'Delete Mu3Lab’s old settings?' : `Delete the old copy of ${name}?`,
        description: home
          ? `The old settings on ${displayName(machine.name)} (${bytes(size)}) are deleted for good. Mu3Lab itself runs from the home machine now.`
          : `The copy on ${displayName(machine.name)} (${bytes(size)}) is deleted for good. ${name} itself keeps running where it was moved.`,
        confirmLabel: home ? 'Delete old settings' : 'Delete old copy',
        tone: 'danger',
      }))
    )
      return;
    const started = await run(`delete-${id}`, () =>
      postJsonApi<JobResponse>(
        home
          ? `/api/v1/machines/${encodeURIComponent(machine.id)}/previous-home/delete`
          : `/api/v1/services/${encodeURIComponent(id)}/old-copy/delete`,
        {},
      ),
    );
    if (started) setJobId(started.job.id);
  };
  const sorted = [...copies].sort((x, y) => (y.bytes ?? 0) - (x.bytes ?? 0));
  const total = sorted.reduce((sum, copy) => sum + (copy.bytes ?? 0), 0);
  const largest = Math.max(sorted[0]?.bytes ?? 0, 1);
  return (
    <Card
      title="Old copies"
      description={`${copies.length} old ${copies.length === 1 ? 'copy' : 'copies'} · ${bytes(total)}. Each goes by itself two weeks after its move, once its data is backed up again.`}
      collapsible
      defaultOpen={false}
    >
      <div className="rows">
        {sorted.map((copy) => {
          const home = copy.kind === 'home';
          const id = home ? 'home' : copy.app;
          const name = home
            ? 'Mu3Lab’s old settings'
            : (data.services.services.find((item) => item.id === copy.app)?.name ?? copy.app);
          const moved = copy.moved_at ? new Date(copy.moved_at) : null;
          const date =
            moved && !Number.isNaN(moved.getTime()) ? moved.toLocaleDateString([], { dateStyle: 'medium' }) : '';
          return (
            <div className="row" key={id}>
              <span className="row-text">
                <b>{name}</b>
                <small>
                  {[bytes(copy.bytes ?? 0), date && `${home ? 'kept' : 'moved'} ${date}`].filter(Boolean).join(' · ')}
                </small>
              </span>
              <span className="copy-bar" aria-hidden="true">
                <i style={{ width: `${((copy.bytes ?? 0) / largest) * 100}%` }} />
              </span>
              {isAdmin && (
                <Button
                  size="sm"
                  variant="ghost"
                  aria-label={home ? 'Delete Mu3Lab’s old settings' : `Delete the old copy of ${name}`}
                  loading={pending === `delete-${id}`}
                  onClick={() => void remove(id, name, copy.bytes ?? 0)}
                >
                  Delete
                </Button>
              )}
            </div>
          );
        })}
      </div>
      <JobDialog
        jobId={jobId}
        onClose={() => {
          setJobId(null);
          void refresh();
          onChange();
        }}
      />
    </Card>
  );
}
