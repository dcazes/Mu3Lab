import {
  CheckCircle2,
  ChevronDown,
  ClipboardCheck,
  ClipboardPaste,
  KeyRound,
  Pencil,
  Power,
  Trash2,
} from 'lucide-react';
import { useIsAdmin } from '../../state/dashboard';
import { type FormEvent, useCallback, useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';
import {
  deleteApi,
  type JobDetailResponse,
  postApi,
  postJsonApi,
  type ProviderCatalogItem,
  type ProviderMetadata,
  type ProviderMetadataResponse,
  type ProviderSetupProgress,
  type AiModels,
  type ChatApps,
} from '../../api';
import { Button, ExternalButton } from '../../components/Button';
import { Dialog, useConfirm } from '../../components/Dialog';
import { Card, Collapsible, EmptyState, PageHeader } from '../../components/Layout';
import { Menu } from '../../components/Menu';
import { Badge, StateBadge } from '../../components/Status';
import { humanize, relativeTime } from '../../lib/format';
import { Link } from '../../lib/router';
import { useAction } from '../../lib/useAction';
import { useApi } from '../../lib/useApi';
import { AdminChoices } from './AdminChoices';
import { AiModelsCard, whereChatRuns } from './AiModelsCard';
import { ChatAppCard } from './ChatAppCard';
import { ComputeCard } from './ComputeCard';
import { detectProvider, keyWarning } from './providerKeys';
import { JOB_POLL_MS, jobActive } from '../../lib/jobs';

function VerificationJob({ id }: { id: string }) {
  const job = useApi<JobDetailResponse>(`/api/v1/jobs/${id}`, {
    interval: (data) => (jobActive(data?.job.state) ? JOB_POLL_MS : 0),
  });
  if (!job.data) return null;
  return (
    <Collapsible title={`Verification: ${humanize(job.data.job.step_id || job.data.job.state)}`}>
      <pre className="log">
        {job.data.events
          .slice(-8)
          .map((event) => event.detail)
          .join('\n')}
      </pre>
    </Collapsible>
  );
}

function ProviderDialog({
  open,
  onClose,
  catalog,
  providers,
  initialId,
  saved,
}: {
  open: boolean;
  onClose: () => void;
  catalog: ProviderCatalogItem[];
  providers: ProviderMetadata[];
  initialId: string;
  saved: () => void;
}) {
  const [providerId, setProviderId] = useState(initialId);
  const [label, setLabel] = useState('');
  const [apiKey, setApiKey] = useState('');
  const { pending, run } = useAction();
  const selected = catalog.find((item) => item.id === providerId);
  const existing = providers.find((item) => item.id === providerId);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const result = await run(
      'save',
      () => postJsonApi<{ warning?: string }>('/api/v1/providers', { provider_id: providerId, label, api_key: apiKey }),
      (response) => response.warning || 'Saved. Mu3Lab is verifying the connection now.',
    );
    if (result) {
      setApiKey('');
      saved();
      onClose();
    }
  };
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={existing ? `Replace ${existing.name} key` : 'Add a provider'}
      description="Keys are encrypted on this server and never shown again. Prompts sent to an external provider leave your home server."
    >
      <form className="form" onSubmit={submit}>
        <label className="field">
          <span>Provider</span>
          <select required value={providerId} onChange={(event) => setProviderId(event.target.value)}>
            <option value="">Choose a provider…</option>
            {catalog.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name}
              </option>
            ))}
          </select>
        </label>
        {selected && (
          <p className="hint">
            <KeyRound />
            <span>
              {selected.instructions} <code>{selected.key_hint}</code>
              {selected.keys_url && (
                <>
                  {' '}
                  <a href={selected.keys_url} target="_blank" rel="noreferrer">
                    Open the API key page
                  </a>
                </>
              )}
            </span>
          </p>
        )}
        <label className="field">
          <span>
            Name <em>optional</em>
          </span>
          <input value={label} onChange={(event) => setLabel(event.target.value)} placeholder={selected?.name || ''} />
        </label>
        <label className="field">
          <span>API key</span>
          <input
            required
            className="key-input"
            autoComplete="off"
            spellCheck={false}
            value={apiKey}
            onChange={(event) => setApiKey(event.target.value)}
            placeholder={selected?.key_hint || ''}
          />
        </label>
        <footer className="form-footer">
          <span className="spacer" />
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" type="submit" loading={pending === 'save'} disabled={!providerId}>
            {existing ? 'Replace and verify' : 'Save and verify'}
          </Button>
        </footer>
      </form>
    </Dialog>
  );
}

function ProviderRow({
  provider,
  act,
  replace,
  readOnly = false,
}: {
  provider: ProviderMetadata;
  act: (provider: ProviderMetadata, action: 'verify' | 'enable' | 'disable' | 'remove') => void;
  replace: () => void;
  readOnly?: boolean;
}) {
  return (
    <div className="provider">
      <div className="row">
        <span className="row-text">
          <b>{provider.name}</b>
          <small>
            {provider.label !== provider.name ? provider.label : provider.credential_indicator}
            {' · '}
            {provider.last_verified_at
              ? `verified ${relativeTime(provider.last_verified_at)}`
              : `saved ${relativeTime(provider.updated_at)}`}
          </small>
        </span>
        <span className="chips hide-mobile">
          {provider.model_samples.slice(0, 3).map((model) => (
            <span className="chip" key={model}>
              {model}
            </span>
          ))}
        </span>
        <StateBadge state={provider.state} />
        {!readOnly && (
          <Menu
            label={`${provider.name} actions`}
            items={[
              ...(provider.supported
                ? [
                    { label: 'Verify again', icon: CheckCircle2, onSelect: () => act(provider, 'verify') },
                    {
                      label: provider.enabled ? 'Disable' : 'Enable',
                      icon: Power,
                      onSelect: () => act(provider, provider.enabled ? 'disable' : 'enable'),
                    },
                  ]
                : []),
              { label: 'Replace key', icon: Pencil, onSelect: replace },
              { label: 'Remove', icon: Trash2, danger: true, onSelect: () => act(provider, 'remove') },
            ]}
          />
        )}
      </div>
      {provider.error && (
        <p className="error-text provider-error">
          {provider.error} {provider.recommended_action}
        </p>
      )}
      {provider.active_job_id && provider.state === 'verifying' && <VerificationJob id={provider.active_job_id} />}
    </div>
  );
}

function KeyPaste({
  catalog,
  providers,
  awaiting,
  clearAwaiting,
  saved,
}: {
  catalog: ProviderCatalogItem[];
  providers: ProviderMetadata[];
  awaiting: string;
  clearAwaiting: () => void;
  saved: () => void;
}) {
  const [apiKey, setApiKey] = useState('');
  const [choice, setChoice] = useState('');
  const [changing, setChanging] = useState(false);
  // True when the key came from the clipboard by itself, so the owner knows not to paste it again.
  const [pickedUp, setPickedUp] = useState(false);
  const { pending, run } = useAction();
  const submitted = useRef('');
  const key = apiKey.trim();
  const detection = detectProvider(key, catalog);
  const warning = keyWarning(key);
  const providerId = choice || detection?.provider.id || '';
  const provider = catalog.find((item) => item.id === providerId);
  const replacing = providers.some((item) => item.id === providerId);

  // Nothing is saved until the owner clicks Connect; any text is treated as a key.
  const take = useCallback((text: string, fromClipboard = false) => {
    setApiKey(text.trim());
    setChoice('');
    setChanging(false);
    setPickedUp(fromClipboard);
  }, []);

  const paste = async () => {
    try {
      take(await navigator.clipboard.readText());
    } catch {
      toast.error('Your browser blocked reading the clipboard. Click the box and press Ctrl+V instead.');
    }
  };

  // After "Get key", coming back to this tab fills the box with the copied key
  // once the browser has allowed clipboard access (it asks the first time).
  useEffect(() => {
    if (!awaiting) return;
    const onFocus = async () => {
      try {
        const permission = await navigator.permissions.query({ name: 'clipboard-read' as PermissionName });
        if (permission.state !== 'granted') return;
        const text = (await navigator.clipboard.readText()).trim();
        if (!text || text === apiKey || text === submitted.current) return;
        if (detectProvider(text, catalog)?.provider.id === awaiting) take(text, true);
      } catch {
        // No clipboard access: pasting still works.
      }
    };
    window.addEventListener('focus', onFocus);
    return () => window.removeEventListener('focus', onFocus);
  }, [apiKey, awaiting, catalog, take]);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!key || !provider) return;
    submitted.current = key;
    const result = await run(
      'save',
      () => postJsonApi<{ warning?: string }>('/api/v1/providers', { provider_id: provider.id, api_key: key }),
      (response) => response.warning || `${provider.name} key saved. Mu3Lab is verifying it now.`,
    );
    if (result) {
      take('');
      clearAwaiting();
      saved();
    }
  };

  return (
    <form className="key-paste" onSubmit={(event) => void submit(event)}>
      <div className="key-paste-row">
        <input
          aria-label="API key"
          className="key-input"
          autoComplete="off"
          spellCheck={false}
          value={apiKey}
          onChange={(event) => take(event.target.value)}
          onPaste={(event) => {
            event.preventDefault();
            take(event.clipboardData.getData('text'));
          }}
          placeholder="Paste a supported provider’s API key"
        />
        <Button icon={ClipboardPaste} onClick={() => void paste()}>
          Paste
        </Button>
        <Button variant="primary" type="submit" loading={pending === 'save'} disabled={!key || !provider}>
          {replacing ? 'Replace key' : 'Connect'}
        </Button>
      </div>
      {awaiting && !key && (
        <p className="key-paste-note">
          Copied your {catalog.find((item) => item.id === awaiting)?.name} key? Come back here and paste it.
        </p>
      )}
      {key && pickedUp && (
        <p className="key-paste-note is-success" role="status">
          <ClipboardCheck />
          Picked up your copied {provider?.name || ''} key from the clipboard. No need to paste it — check it and click{' '}
          <b>{replacing ? 'Replace key' : 'Connect'}</b>.
        </p>
      )}
      {key && warning && (
        <p className="key-paste-note is-warning" role="status">
          {warning}
        </p>
      )}
      {key && (
        <div className="key-paste-note key-paste-choice">
          {detection?.certain && !changing ? (
            <>
              <Badge tone="green">
                <CheckCircle2 />
                {detection.provider.name} key
              </Badge>
              <Button size="sm" variant="ghost" onClick={() => setChanging(true)}>
                Not {detection.provider.name}? Change
              </Button>
            </>
          ) : (
            <label className="key-paste-choice">
              <span>
                {detection && !changing
                  ? `Looks like a ${detection.provider.name} key. Not right? Choose:`
                  : 'Which provider is this key for?'}
              </span>
              <select value={providerId} onChange={(event) => setChoice(event.target.value)}>
                <option value="">Choose a provider…</option>
                {catalog.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.name}
                  </option>
                ))}
              </select>
            </label>
          )}
          {provider && replacing && <span>This replaces your saved {provider.name} key.</span>}
        </div>
      )}
    </form>
  );
}

function ProviderChecklist({
  catalog,
  providers,
  setup,
  saved,
}: {
  /** Null while it loads. */
  catalog: ProviderCatalogItem[] | null;
  providers: ProviderMetadata[];
  setup?: ProviderSetupProgress;
  saved: () => void;
}) {
  const [awaiting, setAwaiting] = useState('');
  const [showAll, setShowAll] = useState(false);
  const clearAwaiting = useCallback(() => setAwaiting(''), []);
  const title = setup?.recommendation_met ? 'More free providers' : 'Get free AI capacity';
  if (!catalog)
    return (
      <section className="provider-add" aria-label={title}>
        <p className="muted card-pad card-loading">Loading…</p>
      </section>
    );
  if (!catalog.length) return null;
  const minimum = setup?.recommended_minimum ?? 2;
  const done = setup?.recommended_verified.length ?? 0;
  const byId = new Map(providers.map((provider) => [provider.id, provider]));
  // Anything already connected is listed above it instead.
  const ordered = catalog
    .filter((item) => !byId.has(item.id))
    .sort((a, b) => Number(!!b.recommended) - Number(!!a.recommended));
  // One sentence says where setup stands and what to do next.
  const status = !setup?.complete
    ? 'Connect one provider to finish setup. Recommended providers have the most free capacity.'
    : !setup.recommendation_met
      ? `Chat works. A second recommended provider keeps it going when one reaches its limit — ${Math.min(done, minimum)} of ${minimum} connected.`
      : 'Optional: more providers add capacity. Free-tier quotas vary by provider.';
  const recommended = ordered.filter((item) => item.recommended);
  const others = ordered.filter((item) => !item.recommended);
  // The rest wait behind one row, unless there is nothing recommended left to show.
  const showOthers = showAll || !recommended.length;
  const row = (item: ProviderCatalogItem) => (
    <div className="row" key={item.id}>
      <span className="row-text">
        <b>
          {item.name} {item.recommended && <Badge tone="blue">Recommended</Badge>}{' '}
          {item.payment_required && <Badge tone="amber">Payment method required</Badge>}
        </b>
        <small>{item.free_tier}</small>
      </span>
      <span className="row-actions">
        {item.keys_url && (
          <ExternalButton size="sm" href={item.keys_url} onClick={() => setAwaiting(item.id)}>
            Get key
          </ExternalButton>
        )}
      </span>
    </div>
  );
  return (
    <section className="provider-add" aria-label={title}>
      <header className="provider-add-header">
        <h3>{title}</h3>
        <p>{status}</p>
      </header>
      <KeyPaste
        catalog={catalog}
        providers={providers}
        awaiting={awaiting}
        clearAwaiting={clearAwaiting}
        saved={saved}
      />
      {ordered.length > 0 && (
        <div className="rows">
          {recommended.map(row)}
          {showOthers
            ? others.map(row)
            : others.length > 0 && (
                <button type="button" className="row row-more" onClick={() => setShowAll(true)}>
                  <ChevronDown />
                  {others.length} more {others.length === 1 ? 'provider' : 'providers'}
                </button>
              )}
        </div>
      )}
      <p className="hint">
        <KeyRound />
        <span>
          Signing up with email? Mu3Lab can save a login with a unique password for each provider in Vaultwarden (
          <b>Mu3Lab/AI providers</b>). <Link to="/settings/sign-in">Save registration logins</Link>
        </span>
      </p>
    </section>
  );
}

export function AiSettings() {
  const isAdmin = useIsAdmin();
  const confirm = useConfirm();
  const { run } = useAction();
  // Only while a key is being checked does the list change on its own.
  const providers = useApi<ProviderMetadataResponse>('/api/v1/providers', {
    interval: (data) => (data?.providers?.some((provider) => provider.state === 'verifying') ? 3000 : 0),
  });
  // Followed while a settings change runs, so the card unlocks when it ends.
  const models = useApi<AiModels>('/api/v1/ai/models', {
    interval: (data) => (data?.active_job_id ? JOB_POLL_MS : 0),
  });
  const localOnly = models.data?.settings.privacy === 'local_only';
  const catalog = useApi<{ providers: ProviderCatalogItem[] }>('/api/v1/providers/catalog');
  const [dialog, setDialog] = useState<{ id: string } | null>(null);
  const list = providers.data?.providers || [];
  const reload = providers.reload;

  const act = async (provider: ProviderMetadata, action: 'verify' | 'enable' | 'disable' | 'remove') => {
    if (
      ['remove', 'disable'].includes(action) &&
      !(await confirm({
        title: `${action === 'remove' ? 'Remove' : 'Disable'} ${provider.name}?`,
        description: action === 'remove' ? 'Its encrypted key is deleted from this server.' : undefined,
        confirmLabel: action === 'remove' ? 'Remove' : 'Disable',
        tone: 'danger',
      }))
    )
      return;
    await run(
      action,
      () =>
        action === 'remove'
          ? deleteApi(`/api/v1/providers/${provider.id}`)
          : postApi(`/api/v1/providers/${provider.id}/${action}`),
      `${provider.name}: ${action === 'verify' ? 'verification started' : `${action}d`}`,
    );
    window.setTimeout(() => void providers.reload(), 800);
  };

  if (!isAdmin) return <AiChoices models={models.data} providers={list} />;
  return (
    <>
      <PageHeader title="AI" description="Choose where AI runs and which outside providers it may use." />
      {/* Where AI runs decides whether providers are used at all, so it leads; providers are what
          most people come here for; the chat app and acceleration are set once and rarely changed. */}
      <AiModelsCard models={models} />
      {/* One card for providers: the ones connected, then the ones to add. */}
      <Card
        title="Providers"
        description="The outside AI providers chat and the voice assistant may use. Free tiers are never guaranteed."
        flush
      >
        {localOnly && (
          <p className="muted card-pad">
            Chat and the voice assistant are local only: saved keys are kept but not used or checked.
          </p>
        )}
        {providers.error ? (
          <p className="error-text card-pad">Could not load providers: {providers.error}</p>
        ) : !providers.data ? (
          <p className="muted card-pad card-loading">Loading…</p>
        ) : list.length ? (
          <div className="rows">
            {list.map((provider) => (
              <ProviderRow
                key={provider.id}
                provider={provider}
                act={(item, action) => void act(item, action)}
                replace={() => setDialog({ id: provider.id })}
              />
            ))}
          </div>
        ) : (
          <EmptyState icon={KeyRound} title="No providers yet">
            Local models work without one. Connect a provider below for larger hosted models.
          </EmptyState>
        )}
        {
          <ProviderChecklist
            catalog={catalog.data ? catalog.data.providers : catalog.error ? [] : null}
            providers={list}
            setup={providers.data?.setup || undefined}
            saved={() => void reload()}
          />
        }
      </Card>
      <ChatAppCard readOnly={false} />
      <ComputeCard />
      {dialog && (
        <ProviderDialog
          key={dialog.id}
          open
          onClose={() => setDialog(null)}
          catalog={catalog.data?.providers || []}
          providers={list}
          initialId={dialog.id}
          saved={() => void reload()}
        />
      )}
    </>
  );
}

/** Settings > AI for someone who is not an administrator: what chat runs on, in a few lines. */
function AiChoices({ models, providers }: { models: AiModels | null; providers: { name: string }[] }) {
  const chat = useApi<ChatApps>('/api/v1/chat/apps');
  const app = chat.data?.apps?.find((item) => item.selected);
  return (
    <>
      <PageHeader title="AI" description="Where chat and the voice assistant get their answers." />
      <AdminChoices
        items={[
          { label: 'Where AI runs', value: models ? whereChatRuns(models) : '—' },
          {
            label: 'Outside providers',
            value: providers.length ? providers.map((item) => item.name).join(', ') : 'None',
          },
          { label: 'Chat app', value: app?.name ?? '—' },
        ]}
      />
    </>
  );
}
