import { ChevronDown } from 'lucide-react';
import { useRef, useState } from 'react';
import { Dot } from '../../components/Status';
import { driveFree, driveTone, meterTone } from '../../components/Viz';
import { bytes } from '../../lib/format';
import type { Tone } from '../../lib/services';
import { usePopover } from '../../lib/usePopover';
import { useDashboard, useMachine } from '../../state/dashboard';
import { displayName } from '../machines/machineText';
import { useMachineSystem } from '../machines/useMachineSystem';
import { ResourceCharts } from './ResourceCharts';

const RANK: Record<Tone, number> = { green: 0, gray: 0, blue: 1, amber: 2, red: 3 };
/** Why a machine has no live figures; its last report would read as how it is now. */
const AWAY: Partial<Record<string, string>> = {
  asleep: 'asleep',
  going_to_sleep: 'asleep',
  waking: 'waking up',
  offline: 'not answering',
  joining: 'still joining',
};

/** One chip for the selected machine's memory, disk, CPU and (with an NVIDIA GPU) graphics memory; it opens the donuts and every app's share. */
export function SystemStatus() {
  const { data } = useDashboard();
  const { many } = useMachine();
  const { machine, system, error } = useMachineSystem();
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLElement>(null);
  usePopover(open, () => setOpen(false), root);
  if (!data.system.ok) return null;
  const name = many ? displayName(machine.name) : 'System';
  const missing = (!machine.is_home && AWAY[machine.state]) || (!system?.ok && (error ? 'not available' : 'reading…'));
  if (missing || !system)
    return (
      <section className="status-strip" aria-label="System status">
        <div className="status-chips">
          <p className="status-chip">
            <Dot tone="gray" />
            <span className="status-chip-name">{name}</span>
            <span className="status-chip-summary">No figures: {missing}</span>
          </p>
        </div>
      </section>
    );
  const ram = Math.round(system.memory.percent);
  const disk = Math.round(system.disk.percent);
  const cpu = Math.round(system.cpu_percent);
  // Graphics memory is not in the warning colour: a loaded model fills it on purpose.
  const gpu = system.gpu ? Math.round((system.gpu.used / (system.gpu.total || 1)) * 100) : null;
  // The same levels as every other meter (meterTone) and drive bar (driveTone).
  const tone = [
    ...[ram, cpu].map(meterTone),
    ...[system.disk, ...(system.drives ?? [])].map((drive) => driveTone(drive.percent)),
  ].reduce((worst, current) => (RANK[current] > RANK[worst] ? current : worst));
  return (
    <section className="status-strip" aria-label="System status" ref={root}>
      <div className="status-chips">
        <button
          type="button"
          className="status-chip"
          aria-expanded={open}
          aria-controls="status-panel-system"
          title={[
            `Memory ${bytes(system.memory.used)} of ${bytes(system.memory.total)}`,
            `Disk ${bytes(driveFree(system.disk))} free`,
            system.gpu ? `Graphics memory ${bytes(system.gpu.used)} of ${bytes(system.gpu.total)}` : '',
          ]
            .filter(Boolean)
            .join(' · ')}
          onClick={() => setOpen(!open)}
        >
          <Dot tone={tone} />
          <span className="status-chip-name">{name}</span>
          <span className="status-chip-summary">
            RAM {ram}% · Disk {disk}% · CPU {cpu}%{gpu !== null && ` · GPU ${gpu}%`}
          </span>
          <ChevronDown aria-hidden="true" />
        </button>
      </div>
      {open && (
        <div className="status-panel-system" id="status-panel-system" data-popover tabIndex={-1}>
          <ResourceCharts system={system} top={5} />
        </div>
      )}
    </section>
  );
}
