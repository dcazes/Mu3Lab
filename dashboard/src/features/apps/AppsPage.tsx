import { Menu } from '../../components/Menu';
import { Summary } from '../../components/Viz';
import { useSectionStyle, useSectionWidth } from '../../lib/theme';
import { ArrowUpCircle, Check, CheckSquare, ChevronRight, PackageSearch, Plus, Search } from 'lucide-react';
import { type MouseEvent, useEffect, useMemo, useState } from 'react';
import type { AppSize, AppSizesResponse, MachineSummary, Service } from '../../api';
import { AppIcon } from '../../components/AppIcon';
import { Button, ExternalButton, LinkButton } from '../../components/Button';
import { EmptyState, PageHeader } from '../../components/Layout';
import { Badge, Dot, StatusBadge } from '../../components/Status';
import { bytes } from '../../lib/format';
import { Link } from '../../lib/router';
import {
  appSections,
  asleepTitle,
  canInstall,
  categoryLabel,
  isAsleep,
  isInstalled,
  isListed,
  isRunning,
  isWorking,
  launchTarget,
  needsAttention,
  signInSummary,
  type Tone,
} from '../../lib/services';
import { useApi } from '../../lib/useApi';
import { runsOn, useDashboard, useIsAdmin, useMachine } from '../../state/dashboard';
import { MachineBanner } from '../machines/MachineBanner';
import { useWakeApp } from '../machines/wake';
import { useApplyUpdate } from './AdvancedTab';
import { AppStacks, pickable, useAppSelection } from './AppStacks';
import { InstallPlanDialog, sizeLabel } from './InstallPlanDialog';
import { InstallProgress } from './InstallProgress';
import { AppsJobQueue } from './JobQueue';
import { UpdateAll } from './UpdateAll';
import { useInstallBatch } from './useInstallBatch';

const SELECTION_KEY = 'mu3lab.discoverSelection';
const VIEW_KEY = 'mu3lab.installedView';

type InstalledView = 'tiles' | 'list';

/** Installed apps as stacks of tiles (the default) or as a list with updates and sign-in; remembered here. */
function useInstalledView() {
  const [view, setView] = useState<InstalledView>(() => {
    try {
      return localStorage.getItem(VIEW_KEY) === 'list' ? 'list' : 'tiles';
    } catch {
      return 'tiles';
    }
  });
  const choose = (next: InstalledView) => {
    setView(next);
    try {
      localStorage.setItem(VIEW_KEY, next);
    } catch {
      // Storage can be unavailable (private mode); the choice just won't persist.
    }
  };
  return [view, choose] as const;
}

/** The filters above the list, in order; each app is in the first that fits it. */
const GROUPS: { label: string; tone: Tone; fits: (service: Service) => boolean }[] = [
  { label: 'Running', tone: 'green', fits: (service) => isRunning(service) && !service.backing_up },
  { label: 'Need you', tone: 'red', fits: needsAttention },
  { label: 'Need setup', tone: 'amber', fits: (service) => service.display_state === 'needs_setup' },
  {
    label: 'Busy',
    tone: 'blue',
    fits: (service) => isWorking(service) || service.display_state === 'checking' || Boolean(service.backing_up),
  },
  { label: 'Asleep', tone: 'gray', fits: isAsleep },
  { label: 'Stopped', tone: 'gray', fits: () => true },
];

/** The selected machine's apps by state (the filters), and what the filters can't say: a machine that is away, chat cut off. */
export function appsStatus(services: Service[], others: MachineSummary[], chatCut = false) {
  const groups = GROUPS.map((group) => ({ ...group, apps: [] as Service[] }));
  for (const service of services) groups.find((group) => group.fits(service))!.apps.push(service);
  const away = others.filter((machine) => ['offline', 'asleep'].includes(machine.state));
  const lines = [
    ...away.map((machine) => `${machine.name} ${machine.state === 'asleep' ? 'is asleep' : 'isn’t answering'}.`),
    // Said once here rather than on every tile.
    chatCut && 'Chat can’t use apps while the tool gateway is stopped.',
  ];
  return {
    tone: (away.some((machine) => machine.state === 'offline') ? 'amber' : 'gray') as Tone,
    sentence: lines.filter(Boolean).join(' '),
    groups: groups.filter((group) => group.apps.length),
  };
}

const ALL = 'All';
const UPDATES = 'Updates';
const updatable = (service: Service) => service.stage !== 'foundation' && Boolean(service.update?.update_available);

/** One row of buttons that narrow the list below: every state that has an app, with how many. */
function Filters({
  items,
  value,
  onChange,
}: {
  items: { label: string; count: number; tone?: Tone }[];
  value: string;
  onChange: (value: string) => void;
}) {
  return (
    <div className="filters" role="group" aria-label="Show">
      {items.map(({ label, count, tone }) => (
        <button
          key={label}
          type="button"
          className="filter"
          aria-pressed={value === label}
          // A second press on a filter goes back to everything.
          onClick={() => onChange(value === label ? ALL : label)}
        >
          {tone && <Dot tone={tone} />}
          {label} <span>{count}</span>
        </button>
      ))}
    </div>
  );
}

/** Discover picks survive a visit to an app's detail page and back. */
function useSelection() {
  const [selected, setSelected] = useState<string[]>(() => {
    try {
      const value: unknown = JSON.parse(sessionStorage.getItem(SELECTION_KEY) || '[]');
      return Array.isArray(value) ? value.filter((id): id is string => typeof id === 'string') : [];
    } catch {
      return [];
    }
  });
  useEffect(() => {
    try {
      sessionStorage.setItem(SELECTION_KEY, JSON.stringify(selected));
    } catch {
      // Storage can be unavailable (private mode); the selection just won't persist.
    }
  }, [selected]);
  return [selected, setSelected] as const;
}

function matches(service: Service, term: string, summary = '') {
  return !term || `${service.name} ${categoryLabel(service.category)} ${summary}`.toLowerCase().includes(term);
}

/** Every installed row shares one set of columns, so states line up down the page. */
function InstalledRow({ service, summary }: { service: Service; summary: string }) {
  const target = launchTarget(service);
  const isAdmin = useIsAdmin();
  const update = useApplyUpdate(service);
  const wakeApp = useWakeApp();
  const mode = service.identity?.mode;
  const sso = mode === 'native_oidc' || mode === 'trusted_header';
  const offered = isAdmin && updatable(service);
  return (
    <div className="row installed-row">
      <Link to={`/apps/${service.id}`} className="row-main">
        <AppIcon id={service.id} />
        <span className="row-text">
          <b>{service.name}</b>
          <small>{summary || categoryLabel(service.category)}</small>
        </span>
      </Link>
      <span className="installed-cell">
        <StatusBadge state={service.display_state} service={service} />
      </span>
      {/* Single sign-on is the usual case, so only the apps with their own login are marked. */}
      <span className="installed-cell hide-mobile">
        {mode && mode !== 'none' && !sso && <Badge tone="gray">{signInSummary(service).label}</Badge>}
      </span>
      <span className="installed-cell installed-actions">
        {offered && (
          <Button
            size="sm"
            icon={ArrowUpCircle}
            loading={update.pending}
            onClick={() => void update.run(service.update!)}
          >
            Update
          </Button>
        )}
        {/* Always "Open", so every button is the same width; the specific label is its tooltip. */}
        {target &&
          (isAsleep(service) ? (
            <Button
              size="sm"
              className="installed-open"
              title={asleepTitle(service)}
              onClick={() => void wakeApp(service)}
            >
              Open
            </Button>
          ) : (
            <ExternalButton size="sm" href={target.url} className="installed-open" title={target.label}>
              Open
            </ExternalButton>
          ))}
      </span>
      <Link to={`/apps/${service.id}`} className="btn btn-ghost btn-sm btn-icon" aria-label={`${service.name} details`}>
        <ChevronRight />
      </Link>
    </div>
  );
}

function DiscoverCard({
  service,
  summary,
  size,
  selected,
  installing,
  toggle,
}: {
  service: Service;
  summary: string;
  size?: AppSize;
  selected: boolean;
  installing?: string;
  toggle: () => void;
}) {
  const installable = canInstall(service) && !installing;
  const keep = (event: MouseEvent) => event.stopPropagation();
  return (
    // The whole card toggles the selection (the button is its keyboard equivalent);
    // only the icon and name open the app's details.
    <article
      className={`discover-card ${selected ? 'selected' : ''} ${installable ? 'selectable' : 'unavailable'}`}
      onClick={installable ? toggle : undefined}
    >
      <header>
        <Link to={`/apps/${service.id}`} className="discover-link" onClick={keep}>
          <AppIcon id={service.id} size="lg" />
          <span className="discover-name">
            <b>{service.name}</b>
            <small>{categoryLabel(service.category)}</small>
          </span>
        </Link>
      </header>
      <p>{summary}</p>
      {installable && <small className="discover-size">{sizeLabel(size)}</small>}
      <footer>
        {installable ? (
          <Button
            size="sm"
            variant={selected ? 'primary' : 'secondary'}
            icon={selected ? Check : Plus}
            aria-pressed={selected}
            aria-label={`${selected ? 'Deselect' : 'Select'} ${service.name} for installation`}
            onClick={(event) => {
              keep(event);
              toggle();
            }}
          >
            {selected ? 'Selected' : 'Add'}
          </Button>
        ) : installing ? (
          <Button size="sm" disabled>
            {installing}
          </Button>
        ) : (
          <Badge tone="gray">Unavailable</Badge>
        )}
      </footer>
    </article>
  );
}

/** Selecting several apps, and how this device draws the list: tiles or rows, framed or open, full rows or compact. */
function DisplayMenu({
  view,
  setView,
  select,
}: {
  view: InstalledView;
  setView: (view: InstalledView) => void;
  /** Starts select mode; left out when no app can be picked. */
  select?: () => void;
}) {
  const { style, setStyle } = useSectionStyle();
  const { width, setWidth } = useSectionWidth();
  return (
    <Menu
      label="More about this list"
      items={[
        ...(select ? [{ label: 'Select several apps', icon: CheckSquare, onSelect: select }] : []),
        { label: 'Show as icons', checked: view === 'tiles', onSelect: () => setView('tiles'), divider: true },
        { label: 'Show as a list', checked: view === 'list', onSelect: () => setView('list') },
        {
          label: 'On a card',
          checked: style === 'framed',
          onSelect: () => setStyle('framed'),
          divider: true,
        },
        { label: 'Open on the page', checked: style === 'open', onSelect: () => setStyle('open') },
        {
          label: 'Every section a full row',
          checked: width === 'full',
          onSelect: () => setWidth('full'),
          divider: true,
        },
        { label: 'Small sections share a row', checked: width === 'compact', onSelect: () => setWidth('compact') },
      ]}
    />
  );
}

export function AppsPage({ discover }: { discover: boolean }) {
  const { data } = useDashboard();
  const services = useMemo(() => data.services.services.filter(isListed), [data.services.services]);
  const catalog = data.catalog.services;
  const [query, setQuery] = useState('');
  const [stored, setSelected] = useSelection();
  const [planning, setPlanning] = useState(false);
  const [view, setView] = useInstalledView();
  const installBatch = useInstallBatch();
  const term = query.trim().toLowerCase();

  const isAdmin = useIsAdmin();
  const { current, machines, select, many } = useMachine();
  // The installed apps are the selected machine's; the rest are one click away (below).
  const everywhere = useMemo(() => services.filter(isInstalled), [services]);
  const installed = useMemo(
    () => (many ? everywhere.filter((service) => runsOn(service, current)) : everywhere),
    [everywhere, many, current],
  );
  const elsewhere = everywhere.filter((service) => !installed.includes(service));
  const gateway = everywhere.find((service) => service.id === 'contextforge');
  const status = appsStatus(
    installed,
    machines.filter((machine) => machine.id !== current.id),
    Boolean(gateway && !isRunning(gateway) && data.chat.assistants?.some((item) => item.status !== 'ready')),
  );
  const where = machines
    .map((machine) => ({ machine, count: elsewhere.filter((app) => runsOn(app, machine)).length }))
    .filter(({ count }) => count > 0);
  const available = useMemo(
    () => services.filter((service) => !isInstalled(service) && service.stage === 'optional'),
    [services],
  );
  const queued = new Map(
    installBatch.batch && ['queued', 'running', 'paused', 'resetting'].includes(installBatch.batch.state)
      ? installBatch.batch.items
          .filter((item) => ['pending', 'queued', 'running', 'resetting'].includes(item.state))
          .map((item) => [
            item.service_id,
            item.state === 'pending'
              ? item.download_state === 'downloading'
                ? 'Downloading'
                : item.download_state === 'paused'
                  ? 'Paused'
                  : 'Queued'
              : 'Installing',
          ])
      : [],
  );
  // Every app being started, stopped, installed or updated, as one notice; the batch card covers its own jobs.
  const batchJobs = new Set((installBatch.batch?.items || []).map((item) => item.job_id).filter(Boolean));
  const busy = services.filter((service) => !batchJobs.has(service.last_job?.id || ''));
  // Drop picks that have since been installed or joined the queue.
  const selected = stored.filter((id) =>
    available.some((service) => service.id === id && canInstall(service) && !queued.has(id)),
  );
  const sizes = useApi<AppSizesResponse>(
    discover ? `/api/v1/app-sizes?ids=${encodeURIComponent(selected.join(','))}` : null,
    // The worker measures sizes in the background; ask again only until it has.
    { interval: (data) => (data && data.measured ? 0 : 10000) },
  ).data;
  const found = (discover ? available : installed).filter((service) =>
    matches(service, term, catalog[service.id]?.summary),
  );
  // Installed apps are filtered by state, apps to add by category; a filter that emptied goes back to all.
  const [wanted, setFilter] = useState(ALL);
  const updates = found.filter(updatable);
  const choices: { label: string; tone?: Tone; apps: Service[] }[] = discover
    ? appSections(found).map(({ label, apps }) => ({ label, apps }))
    : [
        ...appsStatus(found, []).groups.filter((group) => group.label !== 'Running'),
        ...(isAdmin && updates.length ? [{ label: UPDATES, tone: 'blue' as const, apps: updates }] : []),
      ];
  const chosen = choices.find((item) => item.label === wanted);
  const filter = chosen ? wanted : ALL;
  const shown = chosen ? chosen.apps : found;
  const picking = useAppSelection(shown);
  const names = (ids: string[]) => ids.map((id) => services.find((service) => service.id === id)?.name || id);
  const toggle = (id: string) =>
    setSelected(selected.includes(id) ? selected.filter((value) => value !== id) : [...selected, id]);

  return (
    <div className="page apps-page">
      <PageHeader
        breadcrumb={discover ? { label: 'Apps', to: '/apps' } : undefined}
        title={discover ? 'Add apps' : 'Apps'}
        actions={
          <>
            <label className="search-input">
              <Search />
              <input
                type="search"
                aria-label="Search apps"
                placeholder="Search apps"
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
            </label>
            {!discover && (
              <>
                <UpdateAll />
                {available.some(canInstall) && (
                  <LinkButton variant="primary" icon={Plus} to="/apps/discover">
                    Add apps
                  </LinkButton>
                )}
                <DisplayMenu
                  view={view}
                  setView={setView}
                  select={isAdmin && !picking.selecting && shown.some(pickable) ? picking.start : undefined}
                />
              </>
            )}
          </>
        }
      />
      {!discover && status.sentence && <Summary tone={status.tone}>{status.sentence}</Summary>}
      {choices.length > (discover ? 1 : 0) && (
        <Filters
          value={filter}
          onChange={setFilter}
          items={[
            { label: ALL, count: found.length },
            ...choices.map(({ label, tone, apps }) => ({ label, tone, count: apps.length })),
          ]}
        />
      )}
      <MachineBanner />
      {installBatch.batch && (
        <InstallProgress
          batch={installBatch.batch}
          job={installBatch.job}
          services={services}
          onAction={(action) => void installBatch.act(action)}
          controls={installBatch.controls}
        />
      )}
      <AppsJobQueue services={busy} />
      {!shown.length ? (
        <EmptyState
          icon={PackageSearch}
          title={term ? 'No matching apps' : discover ? 'No apps available to install' : 'No apps installed'}
        >
          {term
            ? 'Try a different search.'
            : discover
              ? 'No additional apps are currently available to install.'
              : 'Choose Add apps to install your first one.'}
        </EmptyState>
      ) : discover ? (
        <div className="discover-grid">
          {shown.map((service) => (
            <DiscoverCard
              key={service.id}
              service={service}
              summary={catalog[service.id]?.tagline || catalog[service.id]?.summary || service.detail}
              size={sizes?.apps?.[service.id]}
              selected={selected.includes(service.id)}
              installing={queued.get(service.id)}
              toggle={() => toggle(service.id)}
            />
          ))}
        </div>
      ) : (
        <AppStacks
          services={shown}
          selection={picking}
          // A search or a filter shows what it found, wherever it sits.
          unfold={Boolean(term) || filter !== ALL}
          listRow={
            view === 'list'
              ? (service) => (
                  <InstalledRow
                    key={service.id}
                    service={service}
                    summary={catalog[service.id]?.tagline || catalog[service.id]?.summary || ''}
                  />
                )
              : undefined
          }
        />
      )}
      {!discover && elsewhere.length > 0 && (
        <p className="muted machine-more">
          {elsewhere.length} more {elsewhere.length === 1 ? 'app' : 'apps'} on other machines:{' '}
          {where.map(({ machine, count }, index) => (
            <span key={machine.id}>
              {index > 0 && ', '}
              <button type="button" className="link-button" onClick={() => void select(machine.id)}>
                {machine.name}
              </button>{' '}
              ({count})
            </span>
          ))}
        </p>
      )}
      {discover && selected.length > 0 && (
        <div className="action-bar" role="region" aria-label="Selected apps">
          <span>
            <b>{selected.length}</b> selected · {names(selected).join(', ')}
            {sizes?.measured && sizes.selection && (
              <small className="action-bar-size">
                {' '}
                · {bytes(sizes.selection.needed_bytes)} to download · about {bytes(sizes.selection.needed_disk_bytes)}{' '}
                of disk space
              </small>
            )}
          </span>
          <Button variant="ghost" onClick={() => setSelected([])}>
            Clear
          </Button>
          <Button variant="primary" loading={installBatch.pending} onClick={() => setPlanning(true)}>
            Install {selected.length === 1 ? names(selected)[0] : `${selected.length} apps`}
          </Button>
        </div>
      )}
      {planning && (
        <InstallPlanDialog
          here={current.id}
          ids={selected}
          names={Object.fromEntries(selected.map((id, index) => [id, names(selected)[index]]))}
          sizes={sizes}
          pending={installBatch.pending}
          onClose={() => setPlanning(false)}
          onInstall={async (order, parallel, machines) => {
            if (await installBatch.install(order, parallel, machines)) {
              setSelected([]);
              setPlanning(false);
            }
          }}
        />
      )}
    </div>
  );
}
