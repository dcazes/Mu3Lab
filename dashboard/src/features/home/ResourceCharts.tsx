import { ArrowDown, ArrowUp, ChevronDown, ChevronRight } from 'lucide-react';
import { useId, useState } from 'react';
import type { Drive, RemovedData, RemovedDataResponse, Service, SystemResponse } from '../../api';
import { postJsonApi } from '../../api/client';
import { Button } from '../../components/Button';
import { useConfirm } from '../../components/Dialog';
import { driveFree } from '../../components/Viz';
import { bytes, duration, relativeTime } from '../../lib/format';
import { Link, navigate } from '../../lib/router';
import { useAction } from '../../lib/useAction';
import { useDashboard, useIsAdmin } from '../../state/dashboard';

/** One list row and (when it has a colour of its own) one slice in the memory, disk and graphics memory donuts. */
export interface Share {
  key: string;
  label: string;
  /** CSS colour, usually a token. */
  color: string;
  ram: number;
  /** On every drive together; the list shows this. */
  disk: number;
  /** On the main drive only (the Disk donut); the same as ``disk`` when nothing is elsewhere. */
  diskMain?: number;
  /** On each other drive, by mount point. */
  diskOn?: Record<string, number>;
  /** Graphics memory; 0 without an NVIDIA GPU. */
  gpu?: number;
  data?: number;
  program?: number;
  /** App page to open on click. */
  to?: string;
  hatched?: boolean;
  /** Mu3Lab core's parts, listed under it when it is unfolded. */
  parts?: Share[];
}

type SortKey = 'ram' | 'disk' | 'gpu';

const SERIES = 16;
const MIN_FREEABLE = 100 * 1024 ** 2;
// Core parts that are not catalog apps.
const PART_NAMES: Record<string, string> = {
  mu3lab: 'Mu3Lab dashboard and worker',
  'tailnet-relay': 'Private network relay',
};

/**
 * Every app, ranked by its combined share of memory and disk so it keeps the same colour in both
 * donuts and on both pages (sixteen colours, repeating after that); then Mu3Lab core with its
 * parts, and the rows that always come last: what Mu3Lab clears by itself and what is not Mu3Lab's.
 */
export function buildShares(system: SystemResponse, services: Service[]) {
  const ram = system.memory_by_owner || {};
  const disk = system.disk_usage?.owners || {};
  const gpu = system.gpu?.by_owner || {};
  const special = new Set(['core', 'removed', 'unused']);
  const ids = [...new Set([...Object.keys(ram), ...Object.keys(disk), ...Object.keys(gpu)])].filter(
    (id) => !special.has(id),
  );
  const name = (id: string) => services.find((service) => service.id === id)?.name || id;
  const ramTotal = system.memory.total || 1;
  const drives = system.drives || [];
  const diskTotal = system.disk.total + drives.reduce((sum, drive) => sum + drive.total, 0) || 1;
  const elsewhere = system.disk_usage?.drives || {};
  // What an owner keeps on each other drive: only data (programs live with Docker, on the main drive).
  const onDrives = (id: string) =>
    Object.fromEntries(
      drives
        .map((drive) => {
          const share = elsewhere[drive.mount]?.[id];
          return [drive.mount, (share?.data || 0) + (share?.program || 0)] as const;
        })
        .filter(([, size]) => size > 0),
    );
  const sized = (memory: number, share?: { data: number; program: number }, graphics = 0, on = {}) => {
    const away = Object.values(on as Record<string, number>).reduce((sum, size) => sum + size, 0);
    const main = (share?.data || 0) + (share?.program || 0);
    return {
      ram: memory,
      gpu: graphics,
      data: (share?.data || 0) + away,
      program: share?.program || 0,
      disk: main + away,
      diskMain: main,
      diskOn: on as Record<string, number>,
    };
  };
  const apps: Share[] = ids
    .map((id) => ({
      key: id,
      label: name(id),
      to: `/apps/${id}`,
      color: '',
      ...sized(ram[id] || 0, disk[id], gpu[id] || 0, onDrives(id)),
    }))
    .filter((app) => app.ram || app.disk || app.gpu)
    .sort((a, b) => b.ram / ramTotal + b.disk / diskTotal - (a.ram / ramTotal + a.disk / diskTotal))
    .map((app, index) => ({
      ...app,
      color: `var(--series-${(index % SERIES) + 1})`,
    }));
  const partRam = system.memory_by_core_part || {};
  const partDisk = system.disk_usage?.core_parts || {};
  const partGpu = system.gpu?.by_core_part || {};
  const parts: Share[] = [...new Set([...Object.keys(partRam), ...Object.keys(partDisk), ...Object.keys(partGpu)])].map(
    (id) => ({
      key: `core-${id}`,
      label: PART_NAMES[id] || name(id),
      color: 'var(--chart-core)',
      ...sized(partRam[id] || 0, partDisk[id], partGpu[id] || 0),
    }),
  );
  const core: Share = {
    key: 'core',
    label: 'Mu3Lab core',
    color: 'var(--chart-core)',
    ...sized(ram.core || 0, disk.core, gpu.core || 0, onDrives('core')),
    parts,
  };
  const freeable = (disk.removed?.data || 0) + (disk.removed?.program || 0) + (disk.unused?.program || 0);
  const last: Share[] = [];
  if (freeable >= MIN_FREEABLE)
    last.push({
      key: 'freeable',
      label: 'Old versions and data',
      color: 'var(--chart-core)',
      ram: 0,
      disk: freeable,
      diskMain: freeable,
      hatched: true,
    });
  const counted = (pick: (share: Share) => number) =>
    [...apps, core, ...last].reduce((sum, share) => sum + pick(share), 0);
  // Includes a leftover still running from an app Mu3Lab no longer offers, and your own files on each drive.
  const outsideMain = system.disk_usage ? Math.max(0, system.disk.used - counted((share) => share.diskMain || 0)) : 0;
  const outsideOn = Object.fromEntries(
    drives.map((drive) => [
      drive.mount,
      system.disk_usage ? Math.max(0, drive.used - counted((share) => share.diskOn?.[drive.mount] || 0)) : 0,
    ]),
  );
  last.push({
    key: 'outside',
    label: 'Other (not Mu3Lab)',
    color: 'var(--chart-outside)',
    ram: Math.max(0, system.memory.used - counted((share) => share.ram)),
    disk: outsideMain + Object.values(outsideOn).reduce((sum, size) => sum + size, 0),
    diskMain: outsideMain,
    diskOn: outsideOn,
    // The desktop and other programs on the GPU.
    gpu: system.gpu ? Math.max(0, system.gpu.used - counted((share) => share.gpu || 0)) : 0,
  });
  return { apps: [...apps, core], last, drives };
}

function Donut({
  label,
  total,
  used,
  shares,
  pick,
  hovered,
  setHovered,
  format = bytes,
  detail,
}: {
  label: string;
  total: number;
  used: number;
  shares: Share[];
  pick: (share: Share) => number;
  hovered: string;
  setHovered: (key: string) => void;
  format?: (value: number) => string;
  /** Under the figure in the middle; "of <total>" when not given. */
  detail?: string;
}) {
  const hatch = useId();
  const size = 120;
  const stroke = 16;
  const radius = (size - stroke) / 2;
  const circumference = 2 * Math.PI * radius;
  const visible = shares.filter((share) => pick(share) > 0);
  // Each slice starts where the ones before it end.
  const drawn = visible.map((share, index) => ({
    share,
    length: (pick(share) / (total || 1)) * circumference,
    start: visible.slice(0, index).reduce((sum, earlier) => sum + (pick(earlier) / (total || 1)) * circumference, 0),
  }));
  // A core part lights up the core slice.
  const focusKey = hovered.startsWith('core-') ? 'core' : hovered;
  const focus = visible.find((share) => share.key === focusKey);
  return (
    <figure className="donut">
      <svg viewBox={`0 0 ${size} ${size}`} role="img" aria-label={`${label}: ${format(used)} of ${format(total)} used`}>
        <defs>
          <pattern id={hatch} width="5" height="5" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
            <rect width="5" height="5" fill="var(--chart-track)" />
            <line x1="0" y1="0" x2="0" y2="5" stroke="var(--chart-core)" strokeWidth="2.5" />
          </pattern>
        </defs>
        <circle cx={size / 2} cy={size / 2} r={radius} fill="none" stroke="var(--chart-track)" strokeWidth={stroke} />
        <g transform={`rotate(-90 ${size / 2} ${size / 2})`}>
          {drawn.map(({ share, length, start }) => {
            // A 2px gap of surface between neighbouring slices.
            const gap = drawn.length > 1 && length > 4 ? 2 : 0;
            return (
              <circle
                key={share.key}
                className={`donut-slice${share.to ? ' donut-link' : ''}${focusKey && focusKey !== share.key ? ' dim' : ''}`}
                cx={size / 2}
                cy={size / 2}
                r={radius}
                fill="none"
                stroke={share.hatched ? `url(#${hatch})` : share.color}
                strokeWidth={stroke}
                strokeDasharray={`${Math.max(0.5, length - gap)} ${circumference}`}
                strokeDashoffset={-start}
                onMouseEnter={() => setHovered(share.key)}
                onMouseLeave={() => setHovered('')}
                onClick={share.to ? () => navigate(share.to!) : undefined}
              >
                <title>{`${share.label}: ${format(pick(share))}`}</title>
              </circle>
            );
          })}
        </g>
      </svg>
      <div className="donut-centre" aria-hidden="true">
        <b>{format(focus ? pick(focus) : used)}</b>
        <small>{focus ? focus.label : detail || `of ${format(total)}`}</small>
      </div>
      <figcaption>{label}</figcaption>
    </figure>
  );
}

const day = (stamp: string) => new Date(stamp).toLocaleDateString([], { dateStyle: 'medium' });

/** What an app Mu3Lab no longer offers left behind: when it goes by itself, and Keep or Delete for administrators. */
function OldData({ item }: { item: RemovedData }) {
  const confirm = useConfirm();
  const { refresh } = useDashboard();
  const { pending, run } = useAction();
  const choose = async (choice: 'keep' | 'let_go' | 'delete', done: string) => {
    if (
      choice === 'delete' &&
      !(await confirm({
        title: `Delete ${item.folder}?`,
        description: `${bytes(item.bytes ?? 0)} of data is deleted from this computer for good. ${
          item.backed_up ? `Your backups still hold it as it was on ${day(item.backed_up)}.` : 'No backup holds it.'
        }`,
        confirmLabel: 'Delete data',
        tone: 'danger',
      }))
    )
      return;
    await run(
      choice,
      () => postJsonApi<RemovedDataResponse>('/api/v1/system/removed-data', { folder: item.folder, choice }),
      done,
    );
    void refresh();
  };
  const what = item.kept
    ? 'Kept until you delete it.'
    : item.deleted_on
      ? `Deleted on ${day(item.deleted_on)} unless you keep it.`
      : 'No backup holds it, so it stays until you delete it.';
  return (
    <div className="resources-free">
      <span>
        <b>{item.folder}</b> ({bytes(item.bytes ?? 0)}) belongs to an app Mu3Lab no longer offers. {what}
      </span>
      <span className="inline">
        {item.kept ? (
          <Button
            size="sm"
            aria-label={`Stop keeping ${item.folder}`}
            loading={pending === 'let_go'}
            onClick={() => void choose('let_go', `${item.folder} is no longer kept.`)}
          >
            Stop keeping
          </Button>
        ) : (
          <Button
            size="sm"
            aria-label={`Keep ${item.folder}`}
            loading={pending === 'keep'}
            onClick={() => void choose('keep', `${item.folder} stays.`)}
          >
            Keep
          </Button>
        )}
        <Button
          size="sm"
          variant="ghost"
          aria-label={`Delete ${item.folder}`}
          loading={pending === 'delete'}
          onClick={() => void choose('delete', `Deleting ${item.folder}.`)}
        >
          Delete
        </Button>
      </span>
    </div>
  );
}

const shown = (value: number) => (value ? bytes(value) : '—');

/** Apps past the biggest few as one grey share, which opens the full list on Settings > System. */
function otherApps(rest: Share[]): Share {
  const sum = (pick: (share: Share) => number) => rest.reduce((total, share) => total + pick(share), 0);
  const diskOn: Record<string, number> = {};
  for (const share of rest)
    for (const [mount, size] of Object.entries(share.diskOn ?? {})) diskOn[mount] = (diskOn[mount] || 0) + size;
  return {
    key: 'other-apps',
    label: `${rest.length} other apps`,
    color: 'var(--chart-other-apps)',
    to: '/settings/system',
    ram: sum((share) => share.ram),
    disk: sum((share) => share.disk),
    diskMain: sum((share) => share.diskMain ?? share.disk),
    diskOn,
    gpu: sum((share) => share.gpu || 0),
  };
}

function LegendRow({
  share,
  hovered,
  setHovered,
  detailed,
  sub = false,
  open,
  toggle,
  gpu = false,
  drives = [],
}: {
  share: Share;
  hovered: string;
  setHovered: (key: string) => void;
  detailed: boolean;
  sub?: boolean;
  open?: boolean;
  toggle?: () => void;
  /** The server has a GPU, so the list has a graphics memory column. */
  gpu?: boolean;
  /** Other drives Mu3Lab uses: an app's share on one is noted under its size. */
  drives?: Drive[];
}) {
  const split = share.program !== undefined && share.disk > 0;
  return (
    <tr
      className={`${hovered === share.key ? 'active' : ''}${sub ? ' legend-part' : ''}`}
      onMouseEnter={() => setHovered(share.key)}
      onMouseLeave={() => setHovered('')}
    >
      <th scope="row">
        {!sub && (
          <span
            className={`legend-swatch${share.hatched ? ' hatched' : ''}`}
            style={{ background: share.hatched ? undefined : share.color }}
            aria-hidden="true"
          />
        )}
        {toggle ? (
          <button type="button" className="legend-toggle" aria-expanded={open} onClick={toggle}>
            {share.label}
            {open ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
          </button>
        ) : share.to ? (
          <Link to={share.to}>{share.label}</Link>
        ) : (
          share.label
        )}
      </th>
      <td>
        {shown(share.ram)}
        {/* Shown instead of the Graphics column where there is no room for it. */}
        {gpu && Boolean(share.gpu) && <small className="legend-gpu">{bytes(share.gpu || 0)} graphics</small>}
      </td>
      <td title={split ? `Data ${bytes(share.data || 0)} · program ${bytes(share.program || 0)}` : undefined}>
        {shown(share.disk)}
        <DriveNotes drives={drives} sizes={share.diskOn} />
        {detailed && split && (
          <small className="legend-split">
            {bytes(share.data || 0)} data · {bytes(share.program || 0)} program
          </small>
        )}
      </td>
      {gpu && <td>{shown(share.gpu || 0)}</td>}
    </tr>
  );
}

/** "77.2 GB on Storage" under a size, for each other drive that holds some of it. */
function DriveNotes({ drives, sizes }: { drives: Drive[]; sizes?: Record<string, number> }) {
  return drives
    .filter((drive) => (sizes?.[drive.mount] || 0) > 0)
    .map((drive) => (
      <small key={drive.mount} className="legend-drive">
        {bytes(sizes?.[drive.mount] || 0)} on {drive.name}
      </small>
    ));
}

/**
 * Memory, disk, CPU and (with an NVIDIA GPU) graphics memory as donuts with one list of every app beside them, sortable by memory or
 * disk (Home's System chip, and Settings > System with each app's data and program split out).
 */
export function ResourceCharts({
  detailed = false,
  system: shown,
  top,
}: {
  detailed?: boolean;
  system?: SystemResponse;
  /** List only this many apps (the biggest), then Mu3Lab core and the rest as one row. */
  top?: number;
}) {
  const { data } = useDashboard();
  const isAdmin = useIsAdmin();
  const [hovered, setHovered] = useState('');
  const [sort, setSort] = useState<{ key: SortKey; descending: boolean }>({ key: 'ram', descending: true });
  const [coreOpen, setCoreOpen] = useState(false);
  // Another machine's figures when given; the apps' shares then name only what that machine reported.
  const system = shown ?? data.system;
  // Data removed apps left is on the home machine, so it isn't listed under another machine's figures.
  const isHome = system === data.system;
  const hasGpu = Boolean(system.gpu);
  const { apps: every, last, drives } = buildShares(system, data.services.services);
  // Ranked biggest first, with Mu3Lab core last; core always keeps its own row.
  const rest = top === undefined ? [] : every.slice(top, -1);
  const apps = rest.length > 1 ? [...every.slice(0, top), every[every.length - 1], otherApps(rest)] : every;
  const value = (share: Share) => share[sort.key] || 0;
  const order = (a: Share, b: Share) => (sort.descending ? value(b) - value(a) : value(a) - value(b));
  const listed = [...apps].sort(order);
  const shares = [...apps, ...last];
  const measured = system.disk_usage?.measured_at;
  const cpu = Math.round(system.cpu_percent);
  const sortBy = (key: SortKey) =>
    setSort((current) => ({ key, descending: current.key === key ? !current.descending : true }));
  const header = (key: SortKey, label: string) => {
    const Arrow = sort.descending ? ArrowDown : ArrowUp;
    const active = sort.key === key;
    return (
      <th scope="col" aria-sort={active ? (sort.descending ? 'descending' : 'ascending') : 'none'}>
        <button type="button" className={`legend-sort${active ? ' active' : ''}`} onClick={() => sortBy(key)}>
          {label}
          {active && <Arrow aria-hidden="true" />}
        </button>
      </th>
    );
  };
  return (
    <div className="resources-frame">
      <div className="resources">
        <div className="donuts">
          <Donut
            label="Memory"
            total={system.memory.total}
            used={system.memory.used}
            shares={shares}
            pick={(share) => share.ram}
            hovered={hovered}
            setHovered={setHovered}
          />
          <Donut
            label={drives.length ? 'Main drive' : 'Disk'}
            total={system.disk.total}
            used={system.disk.used}
            shares={system.disk_usage ? shares : []}
            pick={(share) => share.diskMain ?? share.disk}
            hovered={hovered}
            setHovered={setHovered}
          />
          {/* Each other drive on its own: its free space can't be used by what is on the main one. */}
          {drives.map((drive) => (
            <Donut
              key={drive.mount}
              label={drive.role === 'backups' ? `${drive.name} (backups)` : drive.name}
              total={drive.total}
              used={drive.used}
              shares={system.disk_usage ? shares : []}
              pick={(share) => share.diskOn?.[drive.mount] || 0}
              hovered={hovered}
              setHovered={setHovered}
            />
          ))}
          <Donut
            label="CPU"
            total={100}
            used={cpu}
            shares={[{ key: 'cpu', label: 'CPU', color: 'var(--series-1)', ram: cpu, disk: 0 }]}
            pick={(share) => share.ram}
            hovered=""
            setHovered={() => undefined}
            format={(value) => `${Math.round(value)}%`}
            detail="in use"
          />
          {system.gpu && (
            <Donut
              label="Graphics memory"
              total={system.gpu.total}
              used={system.gpu.used}
              shares={shares}
              pick={(share) => share.gpu || 0}
              hovered={hovered}
              setHovered={setHovered}
            />
          )}
        </div>
        <div className="resources-list">
          <table className="resource-legend">
            <thead>
              <tr>
                <th scope="col">
                  <span className="sr-only">App</span>
                </th>
                {header('ram', 'Memory')}
                {header('disk', 'Disk')}
                {hasGpu && header('gpu', 'Graphics')}
              </tr>
            </thead>
            <tbody>
              {listed.map((share) =>
                share.key === 'core' && share.parts?.length ? (
                  [
                    <LegendRow
                      key={share.key}
                      share={share}
                      hovered={hovered}
                      setHovered={setHovered}
                      detailed={detailed}
                      gpu={hasGpu}
                      drives={drives}
                      open={coreOpen}
                      toggle={() => setCoreOpen(!coreOpen)}
                    />,
                    ...(coreOpen
                      ? [...share.parts]
                          .sort(order)
                          .map((part) => (
                            <LegendRow
                              key={part.key}
                              share={part}
                              hovered={hovered}
                              setHovered={setHovered}
                              detailed={detailed}
                              gpu={hasGpu}
                              drives={drives}
                              sub
                            />
                          ))
                      : []),
                  ]
                ) : (
                  <LegendRow
                    key={share.key}
                    share={share}
                    hovered={hovered}
                    setHovered={setHovered}
                    detailed={detailed}
                    gpu={hasGpu}
                    drives={drives}
                  />
                ),
              )}
              {last.map((share) => (
                <LegendRow
                  key={share.key}
                  share={share}
                  hovered={hovered}
                  setHovered={setHovered}
                  detailed={detailed}
                  gpu={hasGpu}
                  drives={drives}
                />
              ))}
              <tr className="legend-free">
                <th scope="row">
                  <span className="legend-swatch track" aria-hidden="true" />
                  Free
                </th>
                <td>{bytes(Math.max(0, system.memory.total - system.memory.used))}</td>
                <td>
                  {bytes(driveFree(system.disk))}
                  <DriveNotes
                    drives={drives}
                    sizes={Object.fromEntries(drives.map((drive) => [drive.mount, driveFree(drive)]))}
                  />
                </td>
                {system.gpu && <td>{bytes(Math.max(0, system.gpu.total - system.gpu.used))}</td>}
              </tr>
            </tbody>
          </table>
          {isAdmin &&
            isHome &&
            (system.disk_usage?.removed_data ?? []).map((item) => <OldData key={item.folder} item={item} />)}
          <p className="resources-caption">
            {measured
              ? `Memory${hasGpu ? ', graphics memory' : ''} and CPU are live. Disk was measured ${relativeTime(measured)}. Mu3Lab clears old versions and leftovers by itself.`
              : 'Disk use per app is being measured; this takes a few minutes after setup.'}
            {system.uptime_seconds !== undefined && system.uptime_seconds !== null
              ? ` Up ${duration(system.uptime_seconds)}.`
              : ''}
          </p>
        </div>
      </div>
    </div>
  );
}
