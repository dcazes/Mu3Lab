import { Server } from 'lucide-react';
import { Callout } from '../../components/Layout';
import { useMachine } from '../../state/dashboard';

/** Above a Settings page that only knows the home machine, while another machine is selected. */
export function HomeOnlyNote({ what }: { what: string }) {
  const { machines, current, many } = useMachine();
  if (!many || current.is_home) return null;
  const home = machines.find((machine) => machine.is_home);
  return (
    <Callout tone="info" icon={Server} title={`This is ${home?.name ?? 'the home machine'}’s ${what}`}>
      {current.name}’s {what} can’t be shown here yet.
    </Callout>
  );
}
