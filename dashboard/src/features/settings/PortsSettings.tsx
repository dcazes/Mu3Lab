import { Check, ChevronDown, Copy, Search } from 'lucide-react';
import { useState } from 'react';
import type { PortsResponse, Service } from '../../api';
import { AppIcon } from '../../components/AppIcon';
import { Card, EmptyState, PageHeader } from '../../components/Layout';
import { copyText } from '../../components/CopyField';
import { Summary } from '../../components/Viz';
import { Link } from '../../lib/router';
import { launcherSections } from '../../lib/services';
import { useApi } from '../../lib/useApi';
import { machineQuery, useDashboard, useMachine } from '../../state/dashboard';

type AppPorts = PortsResponse['apps'][number];
type Entry = AppPorts['entries'][number];

type Kind = Entry['kind'];

/** The three columns: who can reach the port, in plain words. */
const COLUMNS: { kind: Kind; label: string; hint: string }[] = [
  { kind: 'tailnet', label: 'Tailnet', hint: 'Any device signed in to your Tailscale network' },
  { kind: 'home', label: 'Home network', hint: 'Devices on your home Wi-Fi or router' },
  { kind: 'loopback', label: 'On this server', hint: 'Only programs on the server itself' },
];

/** One address: the port as a link where a person can open it, and a button that copies it. */
function Address({ entry, many }: { entry: Entry; many: boolean }) {
  const openable = entry.kind !== 'loopback' && /^https?:\/\//.test(entry.address);
  const number = (
    <>
      {entry.port}
      {entry.protocol === 'udp' && <small> UDP</small>}
    </>
  );
  return (
    <span className="ports-address">
      {openable ? (
        <a href={entry.address} target="_blank" rel="noreferrer" title={entry.address}>
          {number}
        </a>
      ) : (
        <span title={entry.address}>{number}</span>
      )}
      {many && <small className="ports-label">{entry.label}</small>}
      {entry.kind === 'loopback' && entry.container_port != null && entry.container_port !== entry.port && (
        <small className="ports-label" title="The port inside the app's container">
          → {entry.container_port}
        </small>
      )}
      <CopyButton value={entry.address} label={`${entry.label} address of ${entry.port}`} />
    </span>
  );
}

function CopyButton({ value, label }: { value: string; label: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="btn btn-ghost btn-sm btn-icon ports-copy"
      aria-label={`Copy ${label}`}
      onClick={async () => {
        if (await copyText(value, 'Address copied')) {
          setCopied(true);
          window.setTimeout(() => setCopied(false), 1500);
        }
      }}
    >
      {copied ? <Check /> : <Copy />}
    </button>
  );
}

function AppRow({ app }: { app: AppPorts }) {
  return (
    <tr>
      <th scope="row" className="ports-app">
        <Link to={`/apps/${app.id}`}>
          <AppIcon id={app.id} size="sm" />
          {app.name}
        </Link>
      </th>
      {COLUMNS.map(({ kind }) => {
        const entries = app.entries.filter((entry) => entry.kind === kind);
        return (
          <td key={kind} className="ports-number">
            {entries.length ? (
              entries.map((entry) => (
                <Address
                  key={`${entry.port}-${entry.protocol}-${entry.label}`}
                  entry={entry}
                  many={app.entries.filter((item) => item.kind === kind).length > 1}
                />
              ))
            ) : (
              <span className="muted" aria-label="none">
                —
              </span>
            )}
          </td>
        );
      })}
    </tr>
  );
}

/** The ports grouped like the Apps page: everyday apps by category, the stacks, then the rest. */
function sectionsOf(apps: AppPorts[], services: Service[]) {
  const listed = new Map(apps.map((app) => [app.id, app]));
  const sections = launcherSections(services.filter((service) => listed.has(service.id))).map((section) => ({
    id: section.id,
    label: section.label,
    apps: section.apps.map((service) => listed.get(service.id)).filter((app): app is AppPorts => Boolean(app)),
  }));
  const placed = new Set(sections.flatMap((section) => section.apps.map((app) => app.id)));
  const other = apps.filter((app) => !placed.has(app.id));
  return other.length ? [...sections, { id: 'other', label: 'Other', apps: other }] : sections;
}

/** Settings > Ports: every installed app's ports on this server, grouped like the Apps page. */
export function PortsSettings() {
  const { current, many } = useMachine();
  const machine = machineQuery(current);
  const { data, error, loading } = useApi<PortsResponse>(
    `/api/v1/ports${machine ? `?machine=${encodeURIComponent(machine)}` : ''}`,
  );
  const { data: dashboard } = useDashboard();
  const [query, setQuery] = useState('');
  // Groups start folded; a search opens every one that has a match.
  const [opened, setOpened] = useState<string[]>([]);
  const term = query.trim().toLowerCase();
  const apps = (data?.apps || []).filter(
    (app) =>
      !term ||
      app.name.toLowerCase().includes(term) ||
      app.entries.some((entry) =>
        `${entry.port} ${entry.container_port ?? ''} ${entry.label}`.toLowerCase().includes(term),
      ),
  );
  const sections = sectionsOf(apps, dashboard.services.services);
  const toggle = (id: string) =>
    setOpened((current) => (current.includes(id) ? current.filter((item) => item !== id) : [...current, id]));
  return (
    <>
      <PageHeader
        title={many ? `Ports on ${current.name}` : 'Ports'}
        description={`Every port each installed app uses on ${many ? current.name : 'this server'}, and how to reach it.`}
      />
      {data && (
        <Summary tone="gray">
          {data.apps.length} {data.apps.length === 1 ? 'app uses' : 'apps use'}{' '}
          {data.apps.reduce((sum, app) => sum + app.entries.length, 0)} ports on {many ? current.name : 'this server'}.
        </Summary>
      )}
      <div className="ports-toolbar">
        <label className="search-input">
          <Search />
          <input
            type="search"
            aria-label="Search apps or ports"
            placeholder="App or port"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </label>
      </div>
      {error ? (
        <EmptyState title="Ports could not be loaded">{error}</EmptyState>
      ) : !data && loading ? (
        <p className="muted">Loading…</p>
      ) : !apps.length ? (
        <EmptyState title={term ? 'Nothing matches' : 'No apps installed'}>
          {term ? 'Try an app name or a port number.' : 'Installed apps show their ports here.'}
        </EmptyState>
      ) : (
        <Card flush>
          <table className="ports-table">
            <thead>
              <tr>
                <th scope="col">App</th>
                {COLUMNS.map((column) => (
                  <th key={column.kind} scope="col">
                    {column.label}
                    <small>{column.hint}</small>
                  </th>
                ))}
              </tr>
            </thead>
            {sections.map((section) => {
              const open = Boolean(term) || opened.includes(section.id);
              return (
                <tbody key={section.id}>
                  <tr className="ports-group">
                    <th scope="rowgroup" colSpan={4}>
                      <button
                        type="button"
                        className="launcher-toggle"
                        aria-expanded={open}
                        onClick={() => toggle(section.id)}
                      >
                        <ChevronDown className={open ? undefined : 'is-closed'} />
                        {section.label}
                        <span className="muted">
                          {section.apps.length} {section.apps.length === 1 ? 'app' : 'apps'}
                        </span>
                      </button>
                    </th>
                  </tr>
                  {open && section.apps.map((app) => <AppRow key={app.id} app={app} />)}
                </tbody>
              );
            })}
          </table>
        </Card>
      )}
    </>
  );
}
