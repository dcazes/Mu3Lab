import { Moon, Power } from 'lucide-react';
import { Button } from '../../../components/Button';
import { Badge } from '../../../components/Status';
import { duration, relativeTime } from '../../../lib/format';
import { useMachineJob, useWake } from '../../machines/wake';
import { STATE } from '../../machines/machineText';
import { useMachineSystem } from '../../machines/useMachineSystem';
import { Meters } from './ResourcesWidget';
import type { WidgetProps } from './widgets';

/** The board's machine for administrators: how it is doing and, when it isn't on, a way to wake it. */
export function MachineWidget(_props: WidgetProps) {
  const { machine, system } = useMachineSystem();
  const wake = useWake();
  const job = useMachineJob();
  const state = STATE[machine.state] ?? { label: machine.state, tone: 'gray' as const };
  const on = machine.state === 'on';
  return (
    <div className="machine-widget">
      <div className="machine-widget-head">
        <b>{machine.name}</b>
        <Badge tone={state.tone}>{state.label}</Badge>
        {on && system?.ok && Boolean(system.uptime_seconds) && (
          <small className="muted">Up {duration(system.uptime_seconds ?? 0)}</small>
        )}
        {!on && machine.state_since && <small className="muted">Since {relativeTime(machine.state_since)}</small>}
        {on && !machine.is_home && machine.power === 'sleeps' && (
          <Button size="sm" icon={Moon} onClick={() => void job(machine, 'sleep')}>
            Sleep
          </Button>
        )}
        {!on && machine.state !== 'waking' && (
          <Button size="sm" icon={Power} onClick={() => void wake(machine)}>
            Wake
          </Button>
        )}
      </div>
      {system?.ok && <Meters system={system} />}
    </div>
  );
}
