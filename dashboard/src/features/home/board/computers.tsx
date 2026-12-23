import { Globe, House, Moon } from 'lucide-react';
import { useMemo } from 'react';
import type { HomeWidget, HomeWidgetKind, MachineSummary } from '../../../api';
import { useDashboard, useMachine } from '../../../state/dashboard';
import { displayName, MachineGlyph, notAnswering } from '../../machines/machineText';

/** Where a widget's figures come from: one of the household's computers, or a service on the internet. */
export type Source = { online: true } | { online: false; machine: MachineSummary; tint: string };

// Each computer other than home has a colour of its own, on its widgets and its heading.
const TINTS = ['violet', 'teal', 'amber', 'pink', 'blue', 'green'];
// Mu3Lab's own widgets that read a public service, and those that show nothing from anywhere.
const ONLINE = new Set(['weather', 'stocks', 'movers', 'rss', 'convert']);
const NOWHERE = new Set(['clock', 'pomodoro', 'bookmarks', 'group', 'computer']);

/** A machine is on, or on its way: its widgets can expect new figures. */
export const isAwake = (machine: MachineSummary) => machine.state !== 'asleep' && !notAnswering(machine);

/** Tells where any widget runs; null when there is nothing to tell (one computer, or a clock). */
export function useSources() {
  const { data } = useDashboard();
  const { current } = useMachine();
  const { machines } = data;
  const { services } = data.services;
  return useMemo(() => {
    const all = machines ?? [];
    const home = all.find((machine) => machine.is_home);
    const away = all.filter((machine) => !machine.is_home);
    const of = (machine: MachineSummary): Source => ({
      online: false,
      machine,
      tint: machine.is_home ? '' : TINTS[away.indexOf(machine) % TINTS.length],
    });
    const byId = (id?: string) => all.find((machine) => machine.id === id);
    const source = (kind: string, details?: HomeWidgetKind, settings?: HomeWidget['settings']): Source | null => {
      if (ONLINE.has(kind)) return { online: true };
      // With one computer, naming it on every widget says nothing.
      if (NOWHERE.has(kind) || all.length < 2 || !home) return null;
      if (kind === 'resources' || kind === 'machine')
        return of(byId((settings as { machine?: string } | undefined)?.machine) ?? current);
      const app = details?.app_id ?? details?.uses_app;
      const service = app ? services.find((item) => item.id === app) : undefined;
      return of(byId(service?.machine ?? '') ?? home);
    };
    return { source, of, byId, many: all.length > 1 };
  }, [machines, services, current]);
}

/** A computer's (or the internet's) icon and name, in the computer's colour; a moon while it sleeps. */
export function SourceLabel({ source, iconOnly = false }: { source: Source; iconOnly?: boolean }) {
  const name = source.online ? 'Online' : displayName(source.machine.name);
  const asleep = !source.online && !isAwake(source.machine);
  const words = asleep ? `${name}, asleep` : name;
  return (
    <span
      className="widget-source"
      data-computer={(!source.online && source.tint) || undefined}
      title={source.online ? 'From a service on the internet' : `Runs on ${words}`}
    >
      {source.online ? (
        <Globe aria-hidden />
      ) : asleep ? (
        <Moon aria-hidden />
      ) : source.machine.is_home && source.machine.icon === 'server' ? (
        <House aria-hidden />
      ) : (
        <MachineGlyph icon={source.machine.icon as Parameters<typeof MachineGlyph>[0]['icon']} />
      )}
      <span className={iconOnly ? 'sr-only' : undefined}>{iconOnly ? words : name}</span>
      {asleep && !iconOnly && <span className="sr-only">, asleep</span>}
    </span>
  );
}
