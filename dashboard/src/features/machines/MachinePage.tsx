import type { MachineDetail } from '../../api';
import { EmptyState, PageHeader } from '../../components/Layout';
import { useApi } from '../../lib/useApi';
import { MachineSetupStatus } from './MachineSetup';
import { factsLine } from './machineText';

/** One computer's page. Only its name, hardware and set-up state for now; the rest comes with later phases. */
export function MachinePage({ id }: { id?: string }) {
  const machine = useApi<MachineDetail>(id ? `/api/v1/machines/${encodeURIComponent(id)}` : null);
  const breadcrumb = { label: 'Machines', to: '/settings/machines' };
  if (!machine.data)
    return (
      <>
        <PageHeader title="Machine" breadcrumb={breadcrumb} />
        {machine.error ? <EmptyState title="Machine not found">{machine.error}</EmptyState> : null}
      </>
    );
  return (
    <>
      <PageHeader title={machine.data.name} description={factsLine(machine.data)} breadcrumb={breadcrumb} />
      <MachineSetupStatus machine={machine.data} onChange={() => void machine.reload()} />
    </>
  );
}
