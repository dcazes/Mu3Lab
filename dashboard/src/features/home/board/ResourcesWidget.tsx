import type { SystemResponse } from '../../../api';
import { driveFree, driveTone, meterTone } from '../../../components/Viz';
import { Link } from '../../../lib/router';
import { bytes } from '../../../lib/format';
import { useMachineSystem } from '../../machines/useMachineSystem';
import { useReport } from './boardData';
import { isAwake } from './computers';
import { FitList } from './size';
import type { WidgetProps } from './widgets';

interface Meter {
  key: string;
  label: string;
  percent: number;
  detail: string;
}

/**
 * A machine's processor, memory, graphics memory and drives, as bars: this board's machine unless the
 * widget names another. It shows figures the dashboard already keeps up to date (home's) or the last
 * report a machine sent, so it adds no checks of its own.
 */
export function ResourcesWidget({ widget }: WidgetProps) {
  const { machine, system, error, at } = useMachineSystem((widget.settings as { machine?: string }).machine);
  useReport({ at: system?.ok ? (isAwake(machine) ? at : Date.parse(machine.state_since) || 0) : 0, refreshing: false });
  if (!system?.ok) return <p className="muted">{error || 'Loading…'}</p>;
  return <Meters system={system} />;
}

export function Meters({ system }: { system: SystemResponse }) {
  const meters: Meter[] = [
    { key: 'cpu', label: 'Processor', percent: system.cpu_percent, detail: `${Math.round(system.cpu_percent)}%` },
    {
      key: 'ram',
      label: 'Memory',
      percent: system.memory.percent,
      detail: `${bytes(system.memory.used)} of ${bytes(system.memory.total)}`,
    },
  ];
  if (system.gpu && system.gpu.total > 0)
    meters.push({
      key: 'gpu',
      label: 'Graphics memory',
      percent: (system.gpu.used / system.gpu.total) * 100,
      detail: `${bytes(system.gpu.used)} of ${bytes(system.gpu.total)}`,
    });
  meters.push({
    key: 'disk',
    label: 'Main drive',
    percent: system.disk.percent,
    detail: `${bytes(driveFree(system.disk))} free`,
  });
  for (const drive of system.drives ?? [])
    meters.push({
      key: `drive-${drive.mount}`,
      label: drive.name || drive.mount,
      percent: drive.percent,
      detail: `${bytes(driveFree(drive))} free`,
    });
  return (
    <FitList
      className="resource-meters"
      label="Server resources"
      more={(hidden) => <Link to="/settings/system">+{hidden} more</Link>}
    >
      {meters.map((meter) => (
        <li key={meter.key}>
          <span className="resource-label">{meter.label}</span>
          <span className="resource-detail muted">{meter.detail}</span>
          <span
            className={`resource-bar tone-${(meter.key === 'disk' || meter.key.startsWith('drive-') ? driveTone : meterTone)(meter.percent)}`}
            role="meter"
            aria-label={meter.label}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(meter.percent)}
          >
            <i style={{ width: `${Math.min(100, Math.max(0, meter.percent))}%` }} />
          </span>
        </li>
      ))}
    </FitList>
  );
}
