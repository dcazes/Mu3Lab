import { Check, Moon } from 'lucide-react';
import { useEffect, useState } from 'react';
import { Button, LinkButton } from '../../components/Button';
import { EmptyState } from '../../components/Layout';
import { isRunning, launchTarget, statusText } from '../../lib/services';
import { useDashboard, useIsAdmin } from '../../state/dashboard';
import { StartApp } from '../settings/StartApp';
import { Spinner } from './MachineBanner';
import { useWake } from './wake';

/** How often the page looks again, and how long it waits before opening the app. */
const LOOK_MS = 3000;
const OPEN_AFTER_MS = 2000;

/** Where the page may send the browser: Mu3Lab's own https address, never someone else's. Empty when it may not. */
export function safeReturn(raw: string, hosts: string[]): string {
  try {
    const url = new URL(raw);
    const known = hosts.filter(Boolean).map((host) => host.toLowerCase());
    return url.protocol === 'https:' && !url.username && known.includes(url.hostname) ? url.href : '';
  } catch {
    return '';
  }
}

/** Seam for tests: leaving the page can't be watched in jsdom. */
export const leave = { to: (url: string) => window.location.assign(url) };

/**
 * Where a person lands when an app's machine is asleep (`/asleep/<machine>?app=&return=`): an
 * administrator wakes it, anyone else asks, and once the machine is on and the app runs they go on to it.
 */
export function AsleepPage({ id }: { id: string }) {
  const { data, refresh } = useDashboard();
  const isAdmin = useIsAdmin();
  const wake = useWake();
  const [asked, setAsked] = useState(false);
  const query = new URLSearchParams(window.location.search);
  const appId = query.get('app') ?? '';
  const machine = data.machines?.find((item) => item.id === id);
  const app = data.services.services.find((service) => service.id === appId);
  const target = app ? launchTarget(app) : null;
  const hosts = [window.location.hostname, data.services.tailnet_dns_name ?? ''];
  const destination = safeReturn(query.get('return') ?? '', hosts) || target?.url || '';
  const ready = machine?.state === 'on' && Boolean(app && isRunning(app));

  // The snapshot is looked at again every few seconds while this page is open.
  useEffect(() => {
    const timer = window.setInterval(() => void refresh(), LOOK_MS);
    return () => window.clearInterval(timer);
  }, [refresh]);

  useEffect(() => {
    if (!ready || !destination) return;
    const timer = window.setTimeout(() => leave.to(destination), OPEN_AFTER_MS);
    return () => window.clearTimeout(timer);
  }, [ready, destination]);

  if (!machine)
    return (
      <EmptyState title="Machine not found" action={<LinkButton to="/">Go home</LinkButton>}>
        There is no such machine.
      </EmptyState>
    );
  const { name, state } = machine;
  const what = app ? `${app.name} runs on ${name}` : name;

  if (state === 'on') {
    if (ready)
      return (
        <EmptyState
          icon={Check}
          title={`${app?.name} is ready`}
          action={destination && <Button onClick={() => leave.to(destination)}>Open {app?.name} now</Button>}
        >
          Opening it in {OPEN_AFTER_MS / 1000} seconds.
        </EmptyState>
      );
    const home = <LinkButton to="/">Go home</LinkButton>;
    if (!app) return <EmptyState title={`${name} is on`} action={home} />;
    // Only these end by themselves; "asleep" is the report from before the machine woke.
    if (['working', 'checking', 'asleep', 'running'].includes(app.display_state))
      return (
        <EmptyState icon={Spinner} title={`${name} is on`} action={home}>
          Waiting for {app.name} to start.
        </EmptyState>
      );
    const page = <LinkButton to={`/apps/${app.id}`}>Open its page</LinkButton>;
    if (!app.installed)
      return (
        <EmptyState title={`${app.name} isn’t installed`} action={page}>
          Install it from its page.
        </EmptyState>
      );
    if (app.display_state === 'stopped')
      return (
        <EmptyState title={`${app.name} is stopped`} action={<StartApp id={app.id} label={`Start ${app.name}`} />}>
          {name} is on, but {app.name} isn’t running.
        </EmptyState>
      );
    return (
      <EmptyState title={`${app.name}: ${statusText(app).toLowerCase()}`} action={page}>
        Its page says what to do.
      </EmptyState>
    );
  }
  if (state === 'waking')
    return (
      <EmptyState icon={Spinner} title={`${name} is waking up`}>
        {machine.wake_seconds ? `Usually about ${machine.wake_seconds} s.` : 'This page updates by itself.'}
      </EmptyState>
    );
  if (state !== 'asleep' && state !== 'going_to_sleep' && state !== 'offline')
    return <EmptyState title={`${name} isn’t available`}>It is {state.replace('_', ' ')}.</EmptyState>;
  return (
    <EmptyState
      icon={Moon}
      title={state === 'offline' ? `${name} isn’t answering` : app ? `${app.name} is asleep` : `${name} is asleep`}
      action={
        isAdmin ? (
          <Button variant="primary" onClick={() => void wake(machine)}>
            Wake {name}
          </Button>
        ) : (
          <Button disabled={asked} onClick={() => void wake(machine, app).then((sent) => sent && setAsked(true))}>
            {asked ? 'Asked' : 'Ask an administrator to wake it'}
          </Button>
        )
      }
    >
      {state === 'offline' ? 'It may be switched off or unplugged.' : `${what}, which is asleep to save power.`}
    </EmptyState>
  );
}
