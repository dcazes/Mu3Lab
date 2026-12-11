import { Check, ExternalLink, Inbox, Play, Sparkles, Workflow, Zap } from 'lucide-react';
import { useState } from 'react';
import { toast } from 'sonner';
import {
  type AutomationCard,
  type AutomationResult,
  type AutomationsResponse,
  type HomeWidget,
  type N8nFlows,
  postJsonApi,
  putJsonApi,
} from '../../api';
import { Button } from '../../components/Button';
import { Card, PageHeader } from '../../components/Layout';
import { Flow, Summary } from '../../components/Viz';
import { errorText } from '../../lib/format';
import { useApi } from '../../lib/useApi';
import { useIsAdmin } from '../../state/dashboard';
import { FieldsForm, SwitchRow } from '../home/board/fields';

const when = (stamp: string) =>
  new Date(stamp).toLocaleString(undefined, { weekday: 'short', hour: 'numeric', minute: '2-digit' });

/** One ready-made automation: what it does, its switch, and (once on) asking first and its own settings. */
function AutomationRow({ item, onSaved }: { item: AutomationCard; onSaved: (next: AutomationsResponse) => void }) {
  const [running, setRunning] = useState(false);
  const settings = item.settings as Record<string, unknown>;
  const on = settings.on === true;
  const save = async (patch: Record<string, unknown>) => {
    try {
      onSaved(
        await putJsonApi<AutomationsResponse>(`/api/v1/automations/${item.id}`, {
          settings: { ...settings, ...patch },
        }),
      );
    } catch (cause) {
      toast.error(`Not changed: ${errorText(cause)}`);
    }
  };
  const run = async () => {
    setRunning(true);
    try {
      const reply = await postJsonApi<AutomationResult>(`/api/v1/automations/${item.id}/run`, {});
      toast(`${item.title}: ${reply.message}`);
    } catch (cause) {
      toast.error(errorText(cause));
    } finally {
      setRunning(false);
    }
  };
  const missing = item.missing ?? [];
  return (
    <li className={`automation${on ? ' is-on' : ''}`}>
      <label className="switch-field">
        <span className="switch-label">
          <span>
            {item.title}
            {item.household && <small className="automation-tag">Whole household</small>}
          </span>
          <small>{item.sentence}</small>
          {missing.length > 0 && <small className="automation-missing">Needs {missing.join(' and ')} installed.</small>}
        </span>
        <input
          type="checkbox"
          role="switch"
          aria-label={`${item.title} on`}
          checked={on}
          disabled={missing.length > 0 && !on}
          onChange={(event) => void save({ on: event.target.checked })}
        />
      </label>
      {on && (
        <div className="automation-more">
          {item.asks && (
            <SwitchRow
              label="Ask me first"
              hint="What it finds waits here for you to add or skip. Off: it just does it."
              checked={settings.ask !== false}
              onChange={(ask) => void save({ ask })}
            />
          )}
          {(item.fields?.length ?? 0) > 0 && (
            <FieldsForm
              widget={{ id: item.id, kind: item.id, x: 0, y: 0, w: 1, h: 1, settings } as unknown as HomeWidget}
              kind={{ kind: item.id, fields: item.fields } as never}
              onChange={(next) => void save(next as Record<string, unknown>)}
            />
          )}
          <Button size="sm" icon={Play} loading={running} onClick={() => void run()}>
            Run now
          </Button>
        </div>
      )}
    </li>
  );
}

/** The household's own n8n workflows: switch each on or off, and find ready-made ones (administrators). */
function N8nCard() {
  const { data, reload } = useApi<N8nFlows>('/api/v1/automations/n8n');
  if (!data) return null;
  const toggle = async (id: string, active: boolean) => {
    try {
      await postJsonApi(`/api/v1/automations/n8n/${id}`, { active });
      await reload();
    } catch (cause) {
      toast.error(`Not switched: ${errorText(cause)}`);
    }
  };
  return (
    <Card
      title="Your own flows in n8n"
      description="Build anything the ready-made ones don't cover, or start from thousands of ready-made n8n workflows."
      actions={
        data.editor_url ? (
          <span className="automation-links">
            {data.templates_url && (
              <a className="btn btn-secondary btn-sm" href={data.templates_url} target="_blank" rel="noreferrer">
                <Sparkles aria-hidden /> Ready-made flows
              </a>
            )}
            <a className="btn btn-secondary btn-sm" href={data.editor_url} target="_blank" rel="noreferrer">
              Open n8n <ExternalLink aria-hidden />
            </a>
          </span>
        ) : undefined
      }
    >
      {!data.ready ? (
        <p className="muted">{data.note}</p>
      ) : data.flows?.length ? (
        <ul className="automation-list">
          {(data.flows ?? []).map((flow) => (
            <li key={flow.id} className="automation">
              <label className="switch-field">
                <span className="switch-label">
                  <span>
                    {flow.name}{' '}
                    {flow.url && (
                      <a href={flow.url} target="_blank" rel="noreferrer" className="automation-open">
                        Edit <ExternalLink aria-hidden />
                      </a>
                    )}
                  </span>
                </span>
                <input
                  type="checkbox"
                  role="switch"
                  aria-label={`${flow.name} on`}
                  checked={flow.active}
                  onChange={(event) => void toggle(flow.id, event.target.checked)}
                />
              </label>
            </li>
          ))}
        </ul>
      ) : (
        <p className="muted">No flows yet. Start from a ready-made one, or build your own in n8n.</p>
      )}
    </Card>
  );
}

/**
 * Settings > Automations: "when this happens in one app, do that in another". Each person switches on
 * the ones they want; what they find waits for an OK unless they say otherwise. Administrators also
 * see the household's own n8n workflows.
 */
export function AutomationsSettings() {
  const isAdmin = useIsAdmin();
  const { data, reload } = useApi<AutomationsResponse>('/api/v1/automations');
  const [shown, setShown] = useState<AutomationsResponse | null>(null);
  const view = shown ?? data;
  const decide = async (id: string, add: boolean) => {
    try {
      const reply = await postJsonApi<AutomationResult>(`/api/v1/automations/pending/${id}`, { add });
      toast.success(reply.message);
      setShown(null);
      await reload();
    } catch (cause) {
      toast.error(errorText(cause));
    }
  };
  const automations = view?.automations ?? [];
  const on = automations.filter((item) => (item.settings as { on?: boolean }).on === true).length;
  const pending = view?.pending ?? [];
  const runs = view?.runs ?? [];
  const titleOf = (id: string) => automations.find((item) => item.id === id)?.title ?? id;
  return (
    <div className="page settings-page">
      <PageHeader
        title="Automations"
        description="Your apps working together: when something happens in one, Mu3Lab does the next step in another, as you."
        help={
          <>
            <p>
              Each automation runs as you, with your own app sign-ins, so it can only do what you could do yourself. It
              looks for new things after apps change and every hour.
            </p>
            <p>“Ask me first” keeps what it finds waiting here until you add or skip it.</p>
          </>
        }
      />
      {view && (
        <Summary
          tone={pending.length ? 'amber' : on ? 'green' : 'gray'}
          picture={
            <Flow
              label="How an automation works"
              steps={[
                { key: 'when', icon: <Zap aria-hidden />, title: 'Something happens', detail: 'A bill, a renewal…' },
                {
                  key: 'ask',
                  icon: <Inbox aria-hidden />,
                  title: 'You say yes',
                  detail: pending.length ? `${pending.length} waiting` : 'Or it just does it',
                  tone: pending.length ? 'amber' : undefined,
                },
                { key: 'do', icon: <Check aria-hidden />, title: 'Done in your apps', detail: `${on} switched on` },
              ]}
            />
          }
        >
          {pending.length
            ? `${pending.length} ${pending.length === 1 ? 'thing waits' : 'things wait'} for your OK.`
            : on
              ? `${on} ${on === 1 ? 'automation is' : 'automations are'} working for you.`
              : 'Switch on the ones you want below.'}
        </Summary>
      )}
      {pending.length > 0 && (
        <Card title="Waiting for your OK">
          <ul className="automation-list">
            {pending.map((item) => (
              <li key={item.id} className="automation-pending">
                <span>
                  <strong>{item.title}</strong>
                  <small className="muted">
                    {titleOf(item.automation)} · {when(item.at)}
                    {item.detail ? ` · ${item.detail}` : ''}
                  </small>
                </span>
                <span className="automation-actions">
                  <Button size="sm" variant="primary" onClick={() => void decide(item.id, true)}>
                    Add
                  </Button>
                  <Button size="sm" onClick={() => void decide(item.id, false)}>
                    Skip
                  </Button>
                </span>
              </li>
            ))}
          </ul>
        </Card>
      )}
      <Card title="Ready-made" description="Switch one on and it starts with the next thing that happens.">
        <ul className="automation-list">
          {automations.map((item) => (
            <AutomationRow key={item.id} item={item} onSaved={setShown} />
          ))}
        </ul>
      </Card>
      {isAdmin && <N8nCard />}
      {runs.length > 0 && (
        <Card title="Recent runs" collapsible defaultOpen={false}>
          <ul className="automation-runs">
            {runs.slice(0, 15).map((run, index) => (
              <li key={`${run.at}-${index}`} className={run.ok ? undefined : 'is-failed'}>
                <Workflow aria-hidden />
                <span>
                  <strong>{titleOf(run.automation)}</strong> {run.message}
                </span>
                <small className="muted">{when(run.at)}</small>
              </li>
            ))}
          </ul>
        </Card>
      )}
    </div>
  );
}
