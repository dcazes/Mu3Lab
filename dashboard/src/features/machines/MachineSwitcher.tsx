import { ChevronDown, Home, Moon, Settings } from 'lucide-react';
import type { MachineSummary } from '../../api';
import { Menu } from '../../components/Menu';
import { Dot } from '../../components/Status';
import { navigate } from '../../lib/router';
import { useIsAdmin, useMachine } from '../../state/dashboard';
import { displayName, MACHINE_ICONS, MachineGlyph, STATE } from './machineText';

const iconOf = (machine: MachineSummary) => MACHINE_ICONS.find((item) => item.id === machine.icon)?.icon;

/** The green, grey-moon, blue or amber mark for how a machine is doing. */
export function MachineMark({ state }: { state: MachineSummary['state'] }) {
  const tone = STATE[state]?.tone ?? 'gray';
  return state === 'asleep' || state === 'going_to_sleep' ? (
    <Moon className="state-moon" size={12} aria-hidden="true" />
  ) : (
    <Dot tone={tone} />
  );
}

const kind = (machine: MachineSummary) =>
  machine.is_home
    ? 'Home machine'
    : machine.preferred_home
      ? 'Usual home'
      : machine.power === 'sleeps'
        ? 'Sleeps when idle'
        : 'Always on';

/**
 * Which machine's apps, board and figures the pages show. Every machine can be picked, asleep ones
 * too: the list comes from home's records, so it always works. Nothing shows with one machine.
 * ``compact``: the icon alone (a folded sidebar), the name in its hover hint.
 */
export function MachineSwitcher({ compact = false }: { compact?: boolean }) {
  const { machines, current, select, many } = useMachine();
  const isAdmin = useIsAdmin();
  if (!many) return null;
  return (
    <div className={`machine-switcher${compact ? ' is-compact' : ''}`}>
      <Menu
        label={`Machine: ${displayName(current.name)}`}
        trigger={{
          className: 'machine-switch',
          title: compact ? displayName(current.name) : undefined,
          children: (
            <>
              <MachineGlyph icon={current.icon} />
              {!compact && <span className="machine-switch-name">{displayName(current.name)}</span>}
              {current.is_home && <Home className="machine-home-mark" size={12} aria-label="Home machine" />}
              <MachineMark state={current.state} />
              {!compact && <ChevronDown aria-hidden="true" />}
            </>
          ),
        }}
        items={[
          ...machines.map((machine) => ({
            label: displayName(machine.name),
            icon: iconOf(machine),
            detail: `${kind(machine)} · ${STATE[machine.state]?.label ?? machine.state}`,
            onSelect: () => void select(machine.id),
          })),
          ...(isAdmin
            ? [
                {
                  label: 'Manage machines…',
                  icon: Settings,
                  divider: true,
                  onSelect: () => navigate('/settings/machines'),
                },
              ]
            : []),
        ]}
      />
    </div>
  );
}
