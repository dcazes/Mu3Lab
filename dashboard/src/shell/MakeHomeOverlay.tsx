import { House } from 'lucide-react';
import { useEffect, useState, useSyncExternalStore } from 'react';
import { api, type MakeHomeStatus } from '../api';
import { Button } from '../components/Button';
import { QrCode } from '../components/QrCode';

const POLL_MS = 2000;
const WATCH_MS = 5000;

// Kept outside any component, as the power overlay's flag is: while the home moves, sign-in stops
// and the dashboard's own screens (signed out, offline) must not replace this one.
let moving = false;
const listeners = new Set<() => void>();
const set = (value: boolean) => {
  moving = value;
  listeners.forEach((listener) => listener());
};

/** Show the moving view from now until it is closed or the page reloads. */
export const showMoving = () => set(true);

export function useMoving(): boolean {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    () => moving,
  );
}

/** Everyone's screen follows a move that someone started: look now and then while signed in. */
export function useMoveWatch(online: boolean) {
  useEffect(() => {
    if (!online) return;
    const look = () =>
      api<MakeHomeStatus>('/api/v1/machines/make-home').then(
        (status) => status.state === 'running' && showMoving(),
        () => undefined,
      );
    void look();
    const timer = window.setInterval(() => void look(), WATCH_MS);
    return () => window.clearInterval(timer);
  }, [online]);
}

/** The JSON a page answers, or null when something else (sign-in, an error page, nothing) does. */
async function json<T>(path: string): Promise<T | null> {
  try {
    const response = await fetch(path, { cache: 'no-store', redirect: 'manual' });
    if (!response.headers.get('content-type')?.startsWith('application/json')) return null;
    return (await response.json()) as T;
  } catch {
    return null;
  }
}

// What the wake page answers on /api/v1/power while the home moves (ctl/power_wake.py MOVE_KEYS).
type Moving = Pick<MakeHomeStatus, 'step' | 'detail' | 'target_name' | 'minutes' | 'address' | 'error' | 'steps'> & {
  state: string;
  wake?: boolean;
};

const sameAddress = (address: string) => !address || new URL(address).host === window.location.host;

/**
 * Covers the dashboard while Mu3Lab's home moves to another machine.
 *
 * While this dashboard answers it follows the job; once the wake page takes over (it answers
 * `/api/v1/power` as "moving") it follows that. When the move is done at this same address, the page
 * reloads onto the new home; at a new address it offers that address, as a button and a code to scan.
 */
export function MakeHomeOverlay() {
  const [status, setStatus] = useState<MakeHomeStatus>({ state: 'running', detail: 'Getting ready to move.' });
  const [reachable, setReachable] = useState(false);
  useEffect(() => {
    let stopped = false;
    let sawWakePage = false;
    const tick = async () => {
      const job = await json<MakeHomeStatus>('/api/v1/machines/make-home');
      if (stopped) return;
      if (job && typeof job.state === 'string') {
        // No record at all after the wake page was seen: this is the new home, which never had one.
        if (job.state === 'done' || (sawWakePage && job.state === '')) {
          if (sameAddress(job.address ?? '')) return window.location.reload();
        }
        if (job.state !== '') setStatus(job);
        return;
      }
      const wake = await json<Moving>('/api/v1/power');
      if (stopped || wake?.state !== 'moving') return;
      sawWakePage = true;
      setStatus((before) => ({ ...before, ...wake, state: 'running' }));
      // At a new address, the new home answering there is how to tell it is ready.
      if (wake.address && !sameAddress(wake.address))
        fetch(`${wake.address}/api/v1/power`, { mode: 'no-cors', cache: 'no-store' }).then(
          () => !stopped && setReachable(true),
          () => undefined,
        );
    };
    void tick();
    const timer = window.setInterval(() => void tick(), POLL_MS);
    return () => {
      stopped = true;
      window.clearInterval(timer);
    };
  }, []);
  const target = status.target_name || 'another machine';
  const stopped = status.state === 'failed' || status.state === 'rolled_back';
  const ready =
    !stopped && Boolean(status.address) && !sameAddress(status.address ?? '') && (reachable || status.state === 'done');
  const title = ready
    ? `Mu3Lab now lives on ${target}`
    : stopped
      ? status.state === 'failed'
        ? 'The move stopped'
        : 'Mu3Lab did not move'
      : `Moving Mu3Lab to ${target}`;
  return (
    <div className="power-overlay" role="alertdialog" aria-modal="true" aria-labelledby="move-overlay-title">
      <div className="power-overlay-panel">
        <House className="power-overlay-icon" aria-hidden="true" />
        <h2 id="move-overlay-title">{title}</h2>
        {stopped ? (
          <p role="alert">{status.error || 'Something went wrong.'}</p>
        ) : ready ? (
          <p>Open it at the new address. Phone apps and bookmarks need the new address too.</p>
        ) : (
          <p aria-live="polite">{status.detail || 'Moving'}…</p>
        )}
        {!stopped && !ready && (
          <p className="power-overlay-note">
            Mu3Lab is unavailable for about {status.minutes || 5} minutes. This page opens the new home by itself. You
            can leave it open.
          </p>
        )}
        {!stopped && !ready && (status.steps?.length ?? 0) > 0 && (
          <ol className="machine-steps" aria-label="What to do in Tailscale">
            {status.steps?.map((step) => (
              <li key={step}>{step}</li>
            ))}
          </ol>
        )}
        {ready && (
          <>
            <p>
              <Button variant="primary" onClick={() => window.location.assign(status.address ?? '')}>
                Open {status.address}
              </Button>
            </p>
            <QrCode value={status.address ?? ''} label={`Code for ${status.address}`} />
          </>
        )}
        {stopped && (
          <p>
            <Button onClick={() => set(false)}>Close</Button>{' '}
            <Button onClick={() => window.location.reload()}>Reload</Button>
          </p>
        )}
      </div>
    </div>
  );
}
