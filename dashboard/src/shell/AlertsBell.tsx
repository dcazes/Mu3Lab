import { Bell, CircleCheck, History, Info, Settings, TriangleAlert } from 'lucide-react';
import { useEffect, useId, useRef, useState } from 'react';
import { ShowMore } from '../components/ShowMore';
import type { AlertItem, AlertsResponse } from '../api';
import { postJsonApi } from '../api/client';
import { navigate } from '../lib/router';
import { useApi } from '../lib/useApi';
import { usePopover } from '../lib/usePopover';
import { useIsAdmin } from '../state/dashboard';

const REFRESH_MS = 60_000;

function ago(when: string): string {
  const seconds = Math.max(0, (Date.now() - Date.parse(when)) / 1000);
  if (seconds < 90) return 'just now';
  if (seconds < 3600) return `${Math.round(seconds / 60)} min ago`;
  if (seconds < 86400 * 1.5) return `${Math.round(seconds / 3600)} h ago`;
  return `${Math.round(seconds / 86400)} days ago`;
}

function open(link: string) {
  if (!link) return;
  if (link.startsWith('/')) navigate(link);
  else window.open(link, '_blank', 'noopener,noreferrer');
}

function AlertRow({ alert, onOpen }: { alert: AlertItem; onOpen: () => void }) {
  const cleared = Boolean(alert.resolved_at) && alert.severity === 'problem';
  const Icon = cleared ? CircleCheck : alert.severity === 'problem' ? TriangleAlert : Info;
  const tone = cleared ? 'is-cleared' : alert.severity === 'problem' ? 'is-problem' : 'is-info';
  return (
    <li className={`alerts-item ${tone}${alert.read || alert.resolved_at ? '' : ' is-unread'}`}>
      <button
        type="button"
        onClick={() => {
          onOpen();
          open(alert.link);
        }}
        disabled={!alert.link}
      >
        <Icon className="alerts-icon" aria-hidden="true" />
        <span className="alerts-text">
          <b>{alert.title}</b>
          {alert.body && <span>{alert.body}</span>}
          <small>
            {cleared ? `Fixed ${ago(alert.resolved_at)}` : ago(alert.raised_at)}
            {alert.read || alert.resolved_at ? '' : ' · new'}
          </small>
        </span>
      </button>
    </li>
  );
}

/**
 * The bell: what Mu3Lab has to tell this person (problems first), with how many are new. Opening it
 * marks them read; each opens the page that deals with it.
 */
export function AlertsBell({ placement = 'up' }: { placement?: 'up' | 'down' }) {
  const { data, reload } = useApi<AlertsResponse>('/api/v1/alerts', { interval: REFRESH_MS });
  const [shown, setShown] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const id = useId();
  const admin = useIsAdmin();
  const alerts = data?.alerts ?? [];
  // What still needs someone stays in sight; of the rest, the newest three do.
  const needsYou = alerts.filter((alert) => alert.severity === 'problem' && !alert.resolved_at);
  const rest = alerts.filter((alert) => !needsYou.includes(alert));
  const row = (alert: AlertItem) => (
    <AlertRow
      key={alert.key}
      alert={alert}
      onOpen={() => {
        setShown(false);
        root.current?.querySelector<HTMLElement>('[aria-expanded]')?.focus();
      }}
    />
  );
  const unread = data?.unread ?? 0;

  usePopover(shown, () => setShown(false), root);

  // Seen once the list is open: the count clears, each alert keeps its place.
  useEffect(() => {
    if (!shown || !unread) return;
    void postJsonApi('/api/v1/alerts/read', { keys: null })
      .then(() => reload())
      .catch(() => undefined);
  }, [shown, unread, reload]);

  const label = unread ? `Alerts, ${unread} new` : 'Alerts';
  return (
    <div className={`alerts-bell is-${placement}`} ref={root}>
      <button
        type="button"
        className="btn btn-ghost btn-md btn-icon alerts-trigger"
        aria-label={label}
        title={label}
        aria-expanded={shown}
        aria-controls={id}
        onClick={() => setShown((value) => !value)}
      >
        <Bell />
        {unread > 0 && (
          <span className="alerts-count" aria-hidden="true">
            {unread > 9 ? '9+' : unread}
          </span>
        )}
      </button>
      {shown && (
        <section className="alerts-panel" id={id} role="dialog" aria-label="Alerts" tabIndex={-1} data-popover>
          <header>
            <h3>Alerts</h3>
            <button
              type="button"
              className="btn btn-ghost btn-sm btn-icon"
              aria-label="Alert settings"
              title="Alert settings"
              onClick={() => {
                setShown(false);
                navigate('/settings/notifications');
              }}
            >
              <Settings />
            </button>
          </header>
          {alerts.length ? (
            <div className="alerts-scroll">
              <ul className="alerts-list">{[...needsYou, ...rest.slice(0, 3)].map(row)}</ul>
              <ShowMore count={rest.length - 3} label={`${rest.length - 3} earlier`}>
                <ul className="alerts-list">{rest.slice(3).map(row)}</ul>
              </ShowMore>
            </div>
          ) : (
            <p className="alerts-empty">Nothing needs you. Mu3Lab tells you here, and on your phone if you like.</p>
          )}
          {admin && (
            <button
              type="button"
              className="alerts-all"
              onClick={() => {
                setShown(false);
                navigate('/settings/activity');
              }}
            >
              <History aria-hidden="true" />
              Everything that happened
            </button>
          )}
        </section>
      )}
    </div>
  );
}
