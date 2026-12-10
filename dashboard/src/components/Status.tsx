import { Moon } from 'lucide-react';
import type { ReactNode } from 'react';
import { stateLabel, stateTone, statusText, type Tone } from '../lib/services';
import type { Service } from '../api';

export function Dot({ tone }: { tone: Tone }) {
  return <span className={`dot dot-${tone}`} aria-hidden="true" />;
}

export function Badge({ tone = 'gray', children }: { tone?: Tone; children: ReactNode }) {
  return <span className={`badge badge-${tone}`}>{children}</span>;
}

/** An app state's mark: a moon while its machine sleeps, so Asleep is never mistaken for Stopped; else a dot. */
export function StateMark({ state, tone }: { state: Service['display_state']; tone: Tone }) {
  return state === 'asleep' && tone === 'gray' ? (
    <Moon className="state-moon" size={11} strokeWidth={2.25} aria-hidden="true" />
  ) : (
    <Dot tone={tone} />
  );
}

/** An app's status; given the app itself, a busy one says what it is doing ("Stopping…"). */
export function StatusBadge({ state, service }: { state: Service['display_state']; service?: Service }) {
  const tone = service?.backing_up ? 'blue' : stateTone(state);
  return (
    <Badge tone={tone}>
      <StateMark state={state} tone={tone} />
      {service ? statusText(service) : stateLabel[state] || state}
    </Badge>
  );
}

// What people read for the states jobs, providers and connections report.
const STATE_WORDS: Record<string, string> = {
  succeeded: 'Done',
  failed: 'Failed',
  cancelled: 'Cancelled',
  queued: 'Waiting',
  running: 'Working on it',
  verified: 'Working',
  live: 'Working',
  ready: 'Ready',
  connected: 'Connected',
  degraded: 'Couldn’t check',
  verifying: 'Checking',
  starting: 'Starting',
  resetting: 'Resetting',
  removing: 'Removing',
  incompatible: 'Doesn’t fit',
  unsupported_legacy: 'Too old',
  authentication_expired: 'Sign in again',
};
const sentence = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);

/** Badge for job, provider, and integration states that are plain strings. */
export function StateBadge({ state, tone }: { state: string; tone?: Tone }) {
  const resolved =
    tone ||
    (['succeeded', 'verified', 'live', 'ready', 'connected'].includes(state)
      ? 'green'
      : ['failed', 'degraded', 'incompatible', 'unsupported_legacy', 'authentication_expired'].includes(state)
        ? 'red'
        : ['queued', 'running', 'verifying', 'starting', 'resetting', 'removing'].includes(state)
          ? 'blue'
          : 'gray');
  return (
    <Badge tone={resolved}>
      <Dot tone={resolved} />
      {STATE_WORDS[state] ?? sentence(state.replaceAll('_', ' '))}
    </Badge>
  );
}
