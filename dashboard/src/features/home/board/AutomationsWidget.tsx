import { Camera, Check, Workflow, X } from 'lucide-react';
import { useRef, useState } from 'react';
import { toast } from 'sonner';
import {
  type AutomationResult,
  type AutomationsResponse,
  type PhotoResult,
  postFileApi,
  postJsonApi,
} from '../../../api';
import { errorText } from '../../../lib/format';
import { Link } from '../../../lib/router';
import { useApi } from '../../../lib/useApi';
import { useReport } from './boardData';
import { useBox } from './size';
import type { WidgetProps } from './widgets';

/**
 * Automations on Home: send a photo (a receipt, groceries, a product label) to be filed in the right
 * apps, and add or skip what any automation found, right here.
 */
export function AutomationsWidget(_props: WidgetProps) {
  const { height } = useBox();
  const { data, at, reload } = useApi<AutomationsResponse>('/api/v1/automations', { interval: 120_000 });
  useReport({ at: data ? at : 0, refreshing: false, refresh: reload });
  const [sending, setSending] = useState(false);
  const picker = useRef<HTMLInputElement>(null);
  const pending = data?.pending ?? [];
  const on = (data?.automations ?? []).filter((item) => (item.settings as { on?: boolean }).on === true).length;
  const titleOf = (id: string) => data?.automations.find((item) => item.id === id)?.title ?? '';

  const send = async (file: File) => {
    setSending(true);
    try {
      const reply = await postFileApi<PhotoResult>('/api/v1/automations/photo', file);
      toast(reply.message);
      await reload();
    } catch (cause) {
      toast.error(errorText(cause));
    } finally {
      setSending(false);
    }
  };
  const decide = async (id: string, add: boolean) => {
    try {
      const reply = await postJsonApi<AutomationResult>(`/api/v1/automations/pending/${id}`, { add });
      toast.success(reply.message);
      await reload();
    } catch (cause) {
      toast.error(errorText(cause));
    }
  };
  const room = height === 0 ? 6 : Math.max(1, Math.floor((height - 70) / 52));
  return (
    <div className="automations-widget">
      <div className="automations-widget-head">
        <button type="button" className="automations-photo" disabled={sending} onClick={() => picker.current?.click()}>
          <Camera aria-hidden />
          {sending ? 'Reading the photo…' : 'Send a photo'}
        </button>
        <input
          ref={picker}
          type="file"
          accept="image/*"
          capture="environment"
          hidden
          onChange={(event) => {
            const file = event.target.files?.[0];
            event.target.value = '';
            if (file) void send(file);
          }}
        />
        <span className="muted">
          <Workflow aria-hidden /> {on} on
        </span>
      </div>
      {pending.length ? (
        <ul className="automations-widget-list" aria-label="Waiting for your OK">
          {pending.slice(0, room).map((item) => (
            <li key={item.id}>
              <span>
                <strong>{item.title}</strong>
                <small className="muted">{titleOf(item.automation)}</small>
              </span>
              <button
                type="button"
                aria-label={`Add: ${item.title}`}
                title="Add"
                onClick={() => void decide(item.id, true)}
              >
                <Check />
              </button>
              <button
                type="button"
                aria-label={`Skip: ${item.title}`}
                title="Skip"
                onClick={() => void decide(item.id, false)}
              >
                <X />
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="muted automations-widget-empty">
          Nothing waiting. <Link to="/settings/automations">Choose automations</Link>
        </p>
      )}
      {pending.length > room && (
        <Link to="/settings/automations" className="widget-link">
          +{pending.length - room} more
        </Link>
      )}
    </div>
  );
}
