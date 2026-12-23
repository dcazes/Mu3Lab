import type { MachineSummary, SystemResponse } from '../../api';
import { useApi } from '../../lib/useApi';
import { useDashboard, useMachine } from '../../state/dashboard';

/**
 * How a machine is doing: home's figures are the snapshot's own; another machine's are the last report
 * it sent. ``id``: that machine, else the selected one.
 */
export function useMachineSystem(id = ''): {
  machine: MachineSummary;
  system: SystemResponse | null;
  error: string;
  /** When the figures were read (milliseconds; 0 when not known). */
  at: number;
} {
  const { data } = useDashboard();
  const { current } = useMachine();
  const machine = (id && data.machines?.find((item) => item.id === id)) || current;
  const away = useApi<SystemResponse>(machine.is_home ? null : `/api/v1/machines/${machine.id}/system`, {
    interval: 30_000,
  });
  return machine.is_home
    ? { machine, system: data.system, error: '', at: Date.parse(data.services.observed_at || '') || 0 }
    : { machine, system: away.data, error: away.error, at: away.at };
}
