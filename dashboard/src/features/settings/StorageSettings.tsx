import { FolderPlus, Users } from 'lucide-react';
import { driveLabel, LibrariesRows, useLibraries } from './StorageLibraries';
import { type FormEvent, useEffect, useState } from 'react';
import type {
  BackupLocation,
  MachinesResponse,
  StorageAccess,
  StorageDrive,
  StorageFolder,
  StorageStatus,
} from '../../api';
import { postApi, postJsonApi, putJsonApi } from '../../api/client';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { Picker } from '../../components/Picker';
import { Segmented } from '../../components/Segmented';
import { Callout, Card, EmptyState, PageHeader } from '../../components/Layout';
import { Badge } from '../../components/Status';
import { DriveBar, driveFree, driveTone, Summary, type Segment } from '../../components/Viz';
import { displayName, drivesOf } from '../machines/machineText';
import { bytes } from '../../lib/format';
import { JOB_POLL_MS, jobActive } from '../../lib/jobs';
import { Link } from '../../lib/router';
import { useAction } from '../../lib/useAction';
import { useApi } from '../../lib/useApi';
import { machineQuery, useIsAdmin, useMachine } from '../../state/dashboard';
import { ExportsCard } from '../people/Departures';

type Level = StorageAccess['everyone'];

export const LEVEL_TEXT: Record<Level, string> = { none: 'No access', view: 'View', edit: 'Edit' };

/** One line on who sees a folder, for its row. */
export function accessSummary(folder: StorageFolder, people: StorageStatus['people']) {
  const { everyone, people: own = {} } = folder.access;
  const differing = Object.entries(own).filter(([, level]) => level !== everyone);
  if (!differing.length) return everyone === 'none' ? 'Not shared' : `Everyone can ${everyone}`;
  const names = (level: Level) =>
    differing
      .filter(([, value]) => value === level)
      .map(([username]) => people.find((person) => person.username === username)?.name || username);
  const parts = (['edit', 'view'] as Level[])
    .map((level) => ({ level, who: names(level) }))
    .filter((part) => part.who.length)
    .map((part) => `${part.who.join(', ')} can ${part.level}`);
  if (everyone !== 'none') parts.push(`everyone else can ${everyone}`);
  return parts.join('; ') || 'Not shared';
}

function levelsFor(folder: StorageFolder): Level[] {
  return folder.max_level === 'view' ? ['none', 'view'] : ['none', 'view', 'edit'];
}

/** Opened per folder (keyed by its id), so its choices start from that folder's. */
function AccessDialog({
  folder,
  people,
  onClose,
  saved,
}: {
  folder: StorageFolder;
  people: StorageStatus['people'];
  onClose: () => void;
  saved: (status: StorageStatus) => void;
}) {
  const { pending, run } = useAction();
  const [everyone, setEveryone] = useState<Level>(folder.access.everyone);
  const [own, setOwn] = useState<Record<string, Level>>({ ...(folder.access.people || {}) });
  const choices = levelsFor(folder);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    // Only people who differ from everyone are kept, so changing "Everyone" later reaches the rest.
    const differing = Object.fromEntries(Object.entries(own).filter(([, level]) => level !== everyone));
    const status = await run(
      'save',
      () =>
        putJsonApi<StorageStatus>(`/api/v1/system/storage/folders/${encodeURIComponent(folder.id)}`, {
          everyone,
          people: differing,
        }),
      `Saved who sees ${folder.name}. Nextcloud updates in a minute.`,
    );
    if (status) {
      saved(status);
      onClose();
    }
  };
  return (
    <Dialog
      open
      onClose={onClose}
      title={`Who sees ${folder.name}`}
      description={
        folder.kind === 'backups'
          ? 'The backups can only be viewed, downloaded and shared as links: nobody can change or delete them.'
          : 'View lets someone open, download and share it as a link. Edit also lets them add, change and delete files.'
      }
    >
      <form className="form" onSubmit={(event) => void submit(event)}>
        <div className="field">
          <span>Everyone</span>
          <Segmented
            label="Everyone"
            value={everyone}
            options={choices.map((level) => ({ value: level, label: LEVEL_TEXT[level] }))}
            onChange={setEveryone}
          />
        </div>
        {people.map((person) => (
          <div className="field" key={person.username}>
            <span>
              {person.name}
              {person.role === 'admin' && <small className="muted"> · administrator</small>}
            </span>
            <Segmented<Level | ''>
              label={person.name}
              value={own[person.username] ?? ''}
              options={[
                { value: '', label: `Same (${LEVEL_TEXT[everyone]})`, title: 'Same as everyone' },
                ...choices.map((level) => ({ value: level, label: LEVEL_TEXT[level] })),
              ]}
              onChange={(value) =>
                setOwn((current) => {
                  const next = { ...current };
                  if (value) next[person.username] = value;
                  else delete next[person.username];
                  return next;
                })
              }
            />
          </div>
        ))}
        <div className="button-row">
          <Button variant="primary" type="submit" loading={pending === 'save'}>
            Save
          </Button>
          <Button onClick={onClose}>Cancel</Button>
        </div>
      </form>
    </Dialog>
  );
}

function NewFolderDialog({
  open,
  drives,
  onClose,
  saved,
}: {
  open: boolean;
  drives: StorageDrive[];
  onClose: () => void;
  saved: (status: StorageStatus) => void;
}) {
  const { pending, run } = useAction();
  const usable = drives.filter((drive) => drive.state === 'ok');
  const [drive, setDrive] = useState('');
  const [name, setName] = useState('');
  const chosen = drive || usable.find((item) => item.id !== 'main')?.id || usable[0]?.id || '';
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const status = await run(
      'create',
      () => postJsonApi<StorageStatus>('/api/v1/system/storage/folders', { drive: chosen, name }),
      `Made ${name}. Choose who sees it.`,
    );
    if (status) {
      saved(status);
      setName('');
      onClose();
    }
  };
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="New shared folder"
      description="Nobody sees it until you choose who can."
    >
      <form className="form" onSubmit={(event) => void submit(event)}>
        <Picker
          label="Drive"
          value={chosen}
          options={usable.map((item) => ({
            value: item.id,
            label: driveLabel(item.id, item.name),
            detail: `${bytes(item.free_bytes)} free`,
          }))}
          onChange={setDrive}
        />
        <label className="field">
          <span>Name</span>
          <input
            data-autofocus
            value={name}
            maxLength={120}
            onChange={(event) => setName(event.target.value)}
            placeholder="Family photos"
          />
        </label>
        <div className="button-row">
          <Button
            variant="primary"
            type="submit"
            icon={FolderPlus}
            loading={pending === 'create'}
            disabled={!name.trim()}
          >
            Make folder
          </Button>
          <Button onClick={onClose}>Cancel</Button>
        </div>
      </form>
    </Dialog>
  );
}

/** Settings > People: one person's level for every shared folder, media library and the backups. */
export function PersonFoldersDialog({
  person,
  onClose,
}: {
  person: { username: string; name: string } | null;
  onClose: () => void;
}) {
  const status = useApi<StorageStatus>(person ? '/api/v1/system/storage' : null);
  const { pending, run } = useAction();
  // Only the changes made here; everything else shows the folder's saved level.
  const [edits, setEdits] = useState<Record<string, Level>>({});
  const close = () => {
    setEdits({});
    onClose();
  };
  if (!person) return <Dialog open={false} onClose={close} title="" />;
  const folders = (status.data?.folders || []).filter((folder) => folder.state === 'ok');
  const levels: Record<string, Level> = {
    ...Object.fromEntries(
      folders.map((folder) => [folder.id, folder.access.people?.[person.username] ?? folder.access.everyone]),
    ),
    ...edits,
  };
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const changed = Object.fromEntries(
      folders
        .filter((folder) => levels[folder.id] !== (folder.access.people?.[person.username] ?? folder.access.everyone))
        .map((folder) => [folder.id, levels[folder.id]]),
    );
    if (!Object.keys(changed).length) return close();
    const done = await run(
      'save',
      () =>
        putJsonApi<StorageStatus>(`/api/v1/system/storage/people/${encodeURIComponent(person.username)}`, {
          folders: changed,
        }),
      `Saved ${person.name}’s folders. Nextcloud updates in a minute.`,
    );
    if (done) close();
  };
  return (
    <Dialog
      open
      onClose={close}
      title={`${person.name}’s shared folders`}
      description="What they see in Nextcloud. View lets them open, download and share links; Edit also lets them change files."
    >
      {status.error ? (
        <p className="error-text">Could not load the folders: {status.error}</p>
      ) : !status.data ? (
        <p className="muted">Loading…</p>
      ) : (
        <form className="form" onSubmit={(event) => void submit(event)}>
          {folders.map((folder) => (
            <div className="field" key={folder.id}>
              <span>
                {folder.name}
                <small className="muted">
                  {' · '}
                  {folder.kind === 'media' ? 'media' : folder.kind === 'backups' ? 'backups' : folder.path}
                </small>
              </span>
              <Segmented
                label={folder.name}
                value={levels[folder.id] ?? 'none'}
                options={levelsFor(folder).map((level) => ({ value: level, label: LEVEL_TEXT[level] }))}
                onChange={(level) => setEdits((current) => ({ ...current, [folder.id]: level }))}
              />
            </div>
          ))}
          {!folders.length && <p className="muted">No shared folders yet. Make them in Settings, Storage.</p>}
          <div className="button-row">
            <Button variant="primary" type="submit" loading={pending === 'save'}>
              Save
            </Button>
            <Button onClick={close}>Cancel</Button>
          </div>
        </form>
      )}
    </Dialog>
  );
}

// Mu3Lab's own libraries and folders each have a colour of their own, so two never look alike on one bar.
const KNOWN: Record<string, number> = {
  'immich-photos': 1,
  'nextcloud-files': 5,
  'media-audiobooks': 4,
  'media-podcasts': 12,
  'media-roms': 9,
  'media-movies': 2,
  'media-shows': 7,
  'media-downloads': 11,
  'media-add-torrents': 10,
  backups: 3,
};

/** The same colour for the same library or folder every time; a shared folder's comes from a hash of its id. */
export function colourOf(id: string) {
  if (KNOWN[id]) return `var(--series-${KNOWN[id]})`;
  let hash = 0;
  for (const char of id) hash = (hash * 31 + char.charCodeAt(0)) >>> 0;
  return `var(--series-${[6, 8, 13, 14, 15, 16][hash % 6]})`;
}

/** Scroll to an item's controls and put keyboard focus on it. */
function jump(id: string) {
  const element = document.getElementById(id);
  element?.scrollIntoView({ behavior: 'smooth', block: 'center' });
  element?.focus({ preventScroll: true });
}

const initials = (name: string) =>
  name
    .split(/\s+/)
    .map((part) => part[0])
    .join('')
    .slice(0, 2)
    .toUpperCase();

/** Who can open a folder, as a row of initials; the words stay for screen readers. */
function People({ folder, people }: { folder: StorageFolder; people: StorageStatus['people'] }) {
  const { everyone, people: own = {} } = folder.access;
  const level = (username: string) => own[username] ?? everyone;
  const who = people.filter((person) => level(person.username) !== 'none');
  const words = accessSummary(folder, people);
  if (!who.length && everyone === 'none') return <span className="storage-people muted">{words}</span>;
  if (everyone !== 'none' && who.length === people.length && people.every((p) => level(p.username) === everyone))
    return <span className="storage-people">{`Everyone · ${LEVEL_TEXT[everyone]}`}</span>;
  return (
    <span className="storage-people">
      <span className="sr-only">{words}</span>
      <span className="avatar-row" aria-hidden="true">
        {who.slice(0, 5).map((person) => (
          <span
            className={`avatar${level(person.username) === 'view' ? ' is-view' : ''}`}
            key={person.username}
            title={`${person.name}: ${LEVEL_TEXT[level(person.username)]}`}
          >
            {initials(person.name || person.username)}
          </span>
        ))}
        {who.length > 5 && <span className="avatar is-more">+{who.length - 5}</span>}
      </span>
    </span>
  );
}

/**
 * Settings > Storage: one bar per drive with what is on it, then who sees each shared folder in
 * Nextcloud (ctl/drives/storage.py). Nothing is copied: folders appear where they are.
 */
export function StorageSettings() {
  const { current, many } = useMachine();
  // Another machine has its drives and libraries here; shared folders and people are the household's, shown for home.
  const home = current.is_home;
  const admin = useIsAdmin();
  const machine = machineQuery(current);
  const status = useApi<StorageStatus>(
    `/api/v1/system/storage${machine ? `?machine=${encodeURIComponent(machine)}` : ''}`,
    {
      interval: (latest) => (latest?.job && jobActive(latest.job.state) ? JOB_POLL_MS : 0),
    },
  );
  const libraries = useLibraries();
  // Drive figures as the machine reports them, the same ones System and Machines show.
  const views = useApi<MachinesResponse>('/api/v1/machines').data?.machines ?? [];
  // How much the backups take: the one folder that is not a library.
  const location = useApi<BackupLocation>(home ? '/api/v1/system/backups/location' : null);
  const [editing, setEditing] = useState<StorageFolder | null>(null);
  const [creating, setCreating] = useState(false);
  const data = status.data;
  // Opening the page counts as seeing the drives: Home stops announcing a new one.
  useEffect(() => {
    if (home && status.data?.drives.some((drive) => drive.new))
      void postApi('/api/v1/system/storage/drives/seen').catch(() => {});
  }, [status.data, home]);
  const saved = () => void status.reload();
  if (status.error && !data)
    return (
      <>
        <PageHeader title="Storage" />
        <p className="error-text">Could not load storage: {status.error}</p>
      </>
    );
  if (!data)
    return (
      <>
        <PageHeader title="Storage" />
        <p className="muted">Loading…</p>
      </>
    );
  const job = data.job;
  const working = Boolean(job && jobActive(job.state));
  const folders = data.folders;
  const otherDrives = data.drives.filter((drive) => drive.id !== 'main' && drive.state !== 'missing');
  const usable = data.drives.filter((drive) => drive.state !== 'missing');
  // One source for a drive's size and free space: the machine's own report, the one the other pages show.
  const figures = (drive: StorageDrive) => {
    const reported = views
      .find((item) => item.id === current.id)
      ?.facts.drives?.find((item) => item.mount === drive.mount);
    return reported
      ? { total: Number(reported.total), free: driveFree(reported) }
      : { total: drive.size_bytes, free: drive.free_bytes };
  };
  const free = usable.reduce((sum, drive) => sum + figures(drive).free, 0);
  // The fullest drive sets the colour, at the same 75 and 90 percent as every other drive bar.
  const fullest = usable
    .map((drive) => ({ drive, percent: 100 - (figures(drive).free / Math.max(figures(drive).total, 1)) * 100 }))
    .sort((a, b) => b.percent - a.percent)[0];
  const fullTone = fullest ? driveTone(fullest.percent) : 'green';
  const missing = data.drives.some((drive) => drive.state === 'missing');
  // Everything with a known size, on its drive. A media library is both a folder and a library: one segment.
  const sized = new Map<string, Segment[]>();
  const unsized = new Map<string, string[]>();
  const add = (drive: string, segment: Segment | null, name: string) => {
    if (segment) sized.set(drive, [...(sized.get(drive) ?? []), segment]);
    else unsized.set(drive, [...(unsized.get(drive) ?? []), name]);
  };
  const seen = new Set<string>();
  for (const library of libraries.data?.libraries ?? []) {
    if (library.missing) continue;
    seen.add(library.id);
    const target = folders.find((folder) => folder.id === library.id);
    add(
      library.drive,
      library.bytes
        ? {
            key: library.id,
            label: library.title,
            bytes: library.bytes,
            color: colourOf(library.id),
            title: library.path,
            onSelect: () => jump(target ? `folder-${target.id}` : `library-${library.id}`),
          }
        : null,
      library.title,
    );
  }
  for (const folder of folders) {
    if (seen.has(folder.id) || folder.state === 'missing') continue;
    const size = folder.kind === 'backups' ? (location.data?.used_bytes ?? 0) : 0;
    add(
      folder.drive,
      size
        ? {
            key: folder.id,
            label: folder.name,
            bytes: size,
            color: colourOf(folder.id),
            title: folder.path,
            onSelect: () => jump(`folder-${folder.id}`),
          }
        : null,
      folder.name,
    );
  }
  const elsewhere = views.filter((item) => item.id !== current.id);
  const row = (folder: StorageFolder) => (
    <div className="row" key={folder.id} id={`folder-${folder.id}`} tabIndex={-1}>
      <span className="row-text">
        <b title={folder.path}>
          <i className="storage-swatch" style={{ background: colourOf(folder.id) }} aria-hidden="true" />
          {folder.name}
          {folder.state === 'missing' && <Badge tone="amber">Drive not connected</Badge>}
          {folder.kind === 'backups' && <Badge>View only</Badge>}
        </b>
        <small>
          On {driveName(data.drives, folder.drive)}
          {folder.kind === 'backups' && (
            <>
              {' · '}
              <Link to="/settings/backups">Move backups</Link>
            </>
          )}
        </small>
      </span>
      <People folder={folder} people={data.people} />
      <Button icon={Users} onClick={() => setEditing(folder)} disabled={folder.state === 'missing'}>
        Choose people
      </Button>
    </div>
  );
  return (
    <>
      <PageHeader
        title={many ? `Storage on ${displayName(current.name)}` : 'Storage'}
        actions={
          home && (
            <Button variant="primary" icon={FolderPlus} onClick={() => setCreating(true)}>
              New folder
            </Button>
          )
        }
        help={
          <>
            <p>Each bar is one drive, and each colour is a library or shared folder kept on it.</p>
            <p>Moving a library copies and checks it first; its apps follow to the new drive by themselves.</p>
            <p>Choosing people for a folder changes who sees it in Nextcloud. The files are never copied.</p>
          </>
        }
      />
      {home && !data.files_app && (
        <Callout tone="info" title="Nextcloud isn't installed">
          Choices made here take effect once Nextcloud is installed from Apps.
        </Callout>
      )}
      {home && working && job && (
        <Callout tone="info" title="Updating shared folders">
          {job.detail}
        </Callout>
      )}
      {home && job?.state === 'failed' && !working && (
        <Callout tone="warning" title="The last update didn't finish">
          {job.detail} Mu3Lab tries again within the hour.
        </Callout>
      )}
      <Summary
        tone={fullTone === 'red' ? 'red' : missing ? 'amber' : fullTone}
        picture={
          <div className="storage-drives">
            {data.drives.map((drive) =>
              drive.state === 'missing' ? (
                <p className="viz-drive is-muted" key={drive.id}>
                  <b>{driveLabel(drive.id, drive.name)}</b> <Badge tone="amber">Not connected</Badge>{' '}
                  <span>{drive.problem}</span>
                </p>
              ) : (
                <DriveBar
                  key={drive.id}
                  name={
                    <span title={[drive.detail, home && `Shared folders: ${drive.path}`].filter(Boolean).join(' · ')}>
                      {driveLabel(drive.id, drive.name)}
                      {drive.new && <Badge tone="blue">New</Badge>}
                    </span>
                  }
                  detail={
                    [
                      drive.state === 'problem' && drive.problem,
                      unsized.get(drive.id)?.length &&
                        (libraries.data?.measuring
                          ? `Measuring ${unsized.get(drive.id)?.join(', ')}…`
                          : `Also here, size not measured: ${unsized.get(drive.id)?.join(', ')}`),
                    ]
                      .filter(Boolean)
                      .join(' · ') || undefined
                  }
                  total={figures(drive).total}
                  used={figures(drive).total - figures(drive).free}
                  free={figures(drive).free}
                  segments={sized.get(drive.id) ?? []}
                />
              ),
            )}
            {elsewhere.flatMap((other) =>
              drivesOf(other).map((drive) => (
                <DriveBar
                  muted
                  key={`${other.id}${drive.mount}`}
                  name={`${displayName(other.name)}: ${drive.name}`}
                  detail={`Managed on ${displayName(other.name)}`}
                  free={drive.free}
                  total={drive.total}
                  used={drive.used}
                />
              )),
            )}
          </div>
        }
      >
        {`${usable.length === 1 ? 'One drive' : `${usable.length} drives`} with ${bytes(free)} free${
          fullest && fullTone !== 'green'
            ? `; ${driveLabel(fullest.drive.id, fullest.drive.name)} is ${Math.round(fullest.percent)}% full`
            : ''
        }. Shared folders show in Nextcloud where they already are; nothing is copied.`}
      </Summary>
      <LibrariesRows status={libraries} />
      {home && (
        <>
          <Card title="Who sees what in Nextcloud" flush>
            {folders.length ? (
              <div className="rows">{folders.map(row)}</div>
            ) : (
              <EmptyState icon={FolderPlus} title={otherDrives.length ? 'No folders yet' : 'No other drives yet'}>
                {otherDrives.length
                  ? 'Make a folder with New folder, then choose who sees it.'
                  : 'Connect another drive, or make a folder on this computer’s main drive with New folder.'}
              </EmptyState>
            )}
          </Card>
          <p className="hint">
            <Users />
            <span>
              This computer’s own desktop login can always open these folders. Share links are made in Nextcloud, from
              any folder or file someone can see.
            </span>
          </p>
          {admin && <ExportsCard />}
        </>
      )}
      {editing && (
        <AccessDialog
          key={editing.id}
          folder={editing}
          people={data.people}
          onClose={() => setEditing(null)}
          saved={saved}
        />
      )}
      <NewFolderDialog open={creating} drives={data.drives} onClose={() => setCreating(false)} saved={saved} />
    </>
  );
}

function driveName(drives: StorageDrive[], id: string) {
  const drive = drives.find((item) => item.id === id);
  return driveLabel(id, drive?.name);
}
