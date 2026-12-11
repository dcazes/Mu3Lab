import { AlertTriangle, Loader2, type LucideIcon, Moon } from 'lucide-react';
import { useState } from 'react';
import { Button, LinkButton } from '../../components/Button';
import { Callout } from '../../components/Layout';
import { useIsAdmin, useMachine } from '../../state/dashboard';
import { HandBackBanner } from './HomeStandby';
import { useWake } from './wake';
import { displayName } from './machineText';

// Callout draws its icon without a class, so the spin is on this one.
export const Spinner = (({ className }: { className?: string }) => (
  <Loader2 className={`${className ?? ''} spin`} />
)) as unknown as LucideIcon;

/** On Home and Apps: the usual home is back (administrators), and the selected machine's state. */
export function MachineBanner() {
  return (
    <>
      <HandBackBanner />
      <MachineStateBanner />
    </>
  );
}

/** When the selected machine isn't on: why its apps can't be used, and what to do. */
function MachineStateBanner() {
  const { current: machine, many } = useMachine();
  const isAdmin = useIsAdmin();
  const wake = useWake();
  const [asked, setAsked] = useState(false);
  if (!many) return null;
  const { state } = machine;
  const name = displayName(machine.name);
  if (state === 'asleep' || state === 'going_to_sleep')
    return (
      <Callout
        tone="info"
        icon={Moon}
        title={`${name} is asleep`}
        action={
          isAdmin ? (
            <Button variant="primary" size="sm" onClick={() => void wake(machine)}>
              Wake
            </Button>
          ) : (
            <Button
              size="sm"
              disabled={asked}
              onClick={() => void wake(machine).then((sent) => sent && setAsked(true))}
            >
              {asked ? 'Asked' : 'Ask an administrator to wake it'}
            </Button>
          )
        }
      >
        Its apps are unavailable until it’s woken.
      </Callout>
    );
  if (state === 'waking')
    return (
      <Callout tone="info" icon={Spinner} title={`${name} is waking up`}>
        {machine.wake_seconds ? `Usually about ${machine.wake_seconds} s.` : undefined}
      </Callout>
    );
  if (state === 'offline')
    return (
      <Callout
        tone="warning"
        icon={AlertTriangle}
        title={`${name} isn’t answering.`}
        action={
          isAdmin && (
            <>
              <Button size="sm" onClick={() => void wake(machine)}>
                Try to wake
              </Button>
              <LinkButton to={`/settings/machine/${machine.id}`} size="sm" variant="ghost">
                Open machine settings
              </LinkButton>
            </>
          )
        }
      >
        It may be switched off or unplugged.
      </Callout>
    );
  return null;
}
