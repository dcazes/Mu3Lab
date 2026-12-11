import { CircleAlert, LogIn, type LucideIcon, RefreshCw, WifiOff } from 'lucide-react';
import { type ReactNode, useEffect, useState } from 'react';
import { Button } from '../components/Button';

/**
 * The one card for every full-screen state (also the wake page's, ctl/power_wake.py): a small
 * Mu3Lab mark with the state's icon, a title, one sentence, one action.
 */
export function StatusCard({
  icon: Icon,
  title,
  children,
  action,
  inPage = false,
}: {
  icon: LucideIcon;
  title: string;
  children?: ReactNode;
  action?: ReactNode;
  /** Inside the dashboard's own page (which has the <main>), rather than in place of it. */
  inPage?: boolean;
}) {
  const Card = inPage ? 'div' : 'main';
  return (
    <div className={`status-screen${inPage ? ' is-in-page' : ''}`}>
      <Card className="status-screen-card">
        <div className="status-screen-mark">
          <Icon aria-hidden="true" />
          Mu3Lab
        </div>
        <h1>{title}</h1>
        {children}
        {action}
      </Card>
    </div>
  );
}

const RELOADED_KEY = 'mu3lab.signInReloadedAt';
// One automatic retry per this long, so a sign-in that really ended never reloads in a loop.
const RELOAD_GAP_MS = 2 * 60 * 1000;

/**
 * The dashboard's gate token lasts a day, Authentik's sign-in a month. A plain reload renews the
 * first from the second without a password, so try that once before asking anyone to sign in.
 */
function useSilentSignIn() {
  useEffect(() => {
    let last: number;
    try {
      last = Number(window.sessionStorage.getItem(RELOADED_KEY) || 0);
    } catch {
      return; // Without storage we cannot tell a loop from a first try; the button is enough.
    }
    if (Date.now() - last < RELOAD_GAP_MS) return;
    const reload = () => {
      if (document.visibilityState !== 'visible') return;
      try {
        window.sessionStorage.setItem(RELOADED_KEY, String(Date.now()));
      } catch {
        return;
      }
      window.location.reload();
    };
    reload();
    // A tab in the background waits until it is looked at again.
    document.addEventListener('visibilitychange', reload);
    return () => document.removeEventListener('visibilitychange', reload);
  }, []);
}

const ADDRESSES_KEY = 'mu3lab.addresses';
const ANSWER_MS = 4000;
const SLOW_LOAD_MS = 8000;

/**
 * Every address the dashboard may be at, the home's first (docs/multi-machine-plan.md 16.8): when the
 * home is off and another machine serves at its own address, Try again finds it.
 */
export function rememberAddresses(addresses: readonly string[]) {
  try {
    const text = JSON.stringify(addresses.filter((address) => /^https:\/\/[a-z0-9.-]+$/i.test(address)));
    if (text !== '[]' && window.localStorage.getItem(ADDRESSES_KEY) !== text)
      window.localStorage.setItem(ADDRESSES_KEY, text);
  } catch {
    // No storage: Try again only retries this address.
  }
}

function rememberedAddresses(): string[] {
  try {
    const saved: unknown = JSON.parse(window.localStorage.getItem(ADDRESSES_KEY) || '[]');
    return Array.isArray(saved) ? saved.filter((item): item is string => typeof item === 'string') : [];
  } catch {
    return [];
  }
}

/** Whether something answers at ``address`` (an opaque answer counts: only a failure to connect doesn't). */
async function answers(address: string): Promise<boolean> {
  const stop = new AbortController();
  const timer = window.setTimeout(() => stop.abort(), ANSWER_MS);
  try {
    await fetch(`${address}/manifest.webmanifest`, { mode: 'no-cors', cache: 'no-store', signal: stop.signal });
    return true;
  } catch {
    return false;
  } finally {
    window.clearTimeout(timer);
  }
}

export function OfflineScreen({ retry }: { retry: () => void }) {
  const [looking, setLooking] = useState(false);
  const tryAgain = async () => {
    const others = rememberedAddresses().filter((address) => address !== window.location.origin);
    if (!others.length) return retry();
    setLooking(true);
    if (await answers(window.location.origin)) {
      setLooking(false);
      return retry();
    }
    for (const address of others) {
      if (await answers(address)) {
        window.location.assign(address);
        return;
      }
    }
    setLooking(false);
    retry();
  };
  return (
    <StatusCard
      icon={WifiOff}
      title="Can’t reach Mu3Lab"
      action={
        <Button variant="primary" icon={RefreshCw} loading={looking} onClick={() => void tryAgain()}>
          Try again
        </Button>
      }
    >
      <p>Check that Tailscale is on for this device. If it is, the Mu3Lab computer may be off or restarting.</p>
    </StatusCard>
  );
}

export function SignedOutScreen() {
  useSilentSignIn();
  return (
    <StatusCard
      icon={LogIn}
      title="Your session ended"
      action={
        <Button variant="primary" icon={LogIn} onClick={() => window.location.reload()}>
          Sign in again
        </Button>
      }
    >
      <p>Sign in again to carry on.</p>
    </StatusCard>
  );
}

export function ServerErrorScreen({ retry, status }: { retry: () => void; status?: number }) {
  return (
    <StatusCard
      icon={CircleAlert}
      title="Mu3Lab could not load your dashboard"
      action={
        <Button variant="primary" icon={RefreshCw} onClick={retry}>
          Try again
        </Button>
      }
    >
      <p>Try again. If it keeps happening, restart the Mu3Lab computer, or ask the person who looks after it.</p>
      {status ? (
        <details className="status-screen-details">
          <summary>Technical details</summary>
          The dashboard’s data request failed (HTTP {status}). The Mu3Lab service logs say why.
        </details>
      ) : null}
    </StatusCard>
  );
}

export function LoadingScreen() {
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    const timer = window.setTimeout(() => setSlow(true), SLOW_LOAD_MS);
    return () => window.clearTimeout(timer);
  }, []);
  return (
    <div className="status-screen" role="status" aria-busy="true">
      <span className="brand-mark brand-mark-lg pulse" aria-hidden="true">
        μ
      </span>
      <p className={slow ? 'muted' : 'sr-only'}>{slow ? 'Still loading Mu3Lab…' : 'Loading Mu3Lab…'}</p>
    </div>
  );
}
