import { Loader2, Moon, Power } from 'lucide-react';
import { Button } from '../../../components/Button';
import { relativeTime } from '../../../lib/format';
import { useDashboard, useIsAdmin } from '../../../state/dashboard';
import { displayName, MachineGlyph, STATE } from '../../machines/machineText';
import { useMachineJob, useWake } from '../../machines/wake';
import { isAwake, useSources } from './computers';
import type { WidgetProps } from './widgets';

/**
 * A heading over one computer's widgets: which computer, whether it is awake, and one button to wake
 * it (or put it to sleep), so the widgets under it need none of their own.
 */
export function ComputerWidget({ widget }: WidgetProps) {
  const { data } = useDashboard();
  const isAdmin = useIsAdmin();
  const wake = useWake();
  const job = useMachineJob();
  const { byId, of } = useSources();
  const machine =
    byId((widget.settings as { machine?: string }).machine) ?? data.machines?.find((item) => item.is_home);
  if (!machine) return <p className="muted">This computer is no longer part of Mu3Lab.</p>;
  const source = of(machine);
  const awake = isAwake(machine);
  const since = relativeTime(machine.state_since);
  const away = machine.state === 'asleep' ? ['Asleep', 'Fell asleep'] : ['Not answering', 'Stopped answering'];
  const how = awake
    ? machine.state !== 'on'
      ? (STATE[machine.state]?.label ?? machine.state)
      : machine.power === 'always_on'
        ? 'Always on'
        : 'On now, sleeps when nobody uses it'
    : `${since ? `${away[1]} ${since}` : away[0]} · showing its last figures`;
  return (
    <div className="computer" data-computer={(!source.online && source.tint) || undefined}>
      <span className="computer-icon">
        <MachineGlyph icon={machine.icon as Parameters<typeof MachineGlyph>[0]['icon']} />
      </span>
      <p>
        <strong>{displayName(machine.name)}</strong>
        <small>{how}</small>
      </p>
      {machine.state === 'waking' ? (
        <Button size="sm" disabled>
          <Loader2 className="spin" aria-hidden /> Waking up
        </Button>
      ) : !awake ? (
        <Button size="sm" icon={Power} onClick={() => void wake(machine)}>
          {isAdmin ? 'Wake it' : 'Ask to wake'}
        </Button>
      ) : (
        isAdmin &&
        machine.power === 'sleeps' && (
          <Button size="sm" variant="ghost" icon={Moon} onClick={() => void job(machine, 'sleep')}>
            Sleep
          </Button>
        )
      )}
    </div>
  );
}
