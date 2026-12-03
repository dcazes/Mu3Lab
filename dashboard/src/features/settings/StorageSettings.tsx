import { FolderPlus, HardDrive, Users } from 'lucide-react';
import { LibrariesCard } from './StorageLibraries';
import { type FormEvent, useEffect, useState } from 'react';
import type { StorageAccess, StorageDrive, StorageFolder, StorageStatus } from '../../api';
import { postApi, postJsonApi, putJsonApi } from '../../api/client';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { Callout, Card, EmptyState, PageHeader } from '../../components/Layout';
import { Badge } from '../../components/Status';
import { bytes } from '../../lib/format';
import { JOB_POLL_MS, jobActive } from '../../lib/jobs';
import { Link } from '../../lib/router';
import { useAction } from '../../lib/useAction';
import { useApi } from '../../lib/useApi';
import { machineQuery, useMachine } from '../../state/dashboard';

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
        <label className="field">
          <span>Everyone</span>
          <select value={everyone} onChange={(event) => setEveryone(event.target.value as Level)}>
            {choices.map((level) => (
              <option key={level} value={level}>
                {LEVEL_TEXT[level]}
              </option>
            ))}
          </select>
        </label>
        {people.map((person) => (
          <label className="field" key={person.username}>
            <span>
              {person.name}
              {person.role === 'admin' && <small className="muted"> · administrator</small>}
            </span>
            <select
              value={own[person.username] ?? ''}
              onChange={(event) => {
                const value = event.target.value as Level | '';
                setOwn((current) => {
                  const next = { ...current };
                  if (value) next[person.username] = value;
                  else delete next[person.username];
                  return next;
                });
              }}
            >
              <option value="">Same as everyone ({LEVEL_TEXT[everyone]})</option>
              {choices.map((level) => (
                <option key={level} value={level}>
                  {LEVEL_TEXT[level]}
                </option>
              ))}
            </select>
          </label>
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
        <label className="field">
          <span>Drive</span>
          <select value={chosen} onChange={(event) => setDrive(event.target.value)}>
            {usable.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name}: {bytes(item.free_bytes)} free
              </option>
            ))}
          </select>
        </label>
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
            <label className="field" key={folder.id}>
              <span>
                {folder.name}
                <small className="muted">
                  {' · '}
                  {folder.kind === 'media' ? 'media' : folder.kind === 'backups' ? 'backups' : folder.path}
                </small>
              </span>
              <select
                value={levels[folder.id] ?? 'none'}
                onChange={(event) => setEdits((current) => ({ ...current, [folder.id]: event.target.value as Level }))}
              >
                {levelsFor(folder).map((level) => (
                  <option key={level} value={level}>
                    {LEVEL_TEXT[level]}
                  </option>
                ))}
              </select>
            </label>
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

function driveName(drives: StorageDrive[], id: string) {
  return drives.find((drive) => drive.id === id)?.name || id;
}

/**
 * Settings > Storage: the drives, where Mu3Lab keeps things, and the shared folders Nextcloud shows
 * to the people chosen here (ctl/drives/storage.py). Nothing is copied: folders appear where they are.
 */
export function StorageSettings() {
  const { current, many } = useMachine();
  // Another machine has its drives and libraries here; shared folders and people are the household's, shown for home.
  const home = current.is_home;
  const machine = machineQuery(current);
  const status = useApi<StorageStatus>(
    `/api/v1/system/storage${machine ? `?machine=${encodeURIComponent(machine)}` : ''}`,
    {
      interval: (latest) => (latest?.job && jobActive(latest.job.state) ? JOB_POLL_MS : 0),
    },
  );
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
  const backups = data.folders.find((folder) => folder.kind === 'backups');
  const onDrives = data.folders.filter((folder) => folder.kind === 'folder');
  const media = data.folders.filter((folder) => folder.kind === 'media');
  const otherDrives = data.drives.filter((drive) => drive.id !== 'main' && drive.state !== 'missing');
  const row = (folder: StorageFolder) => (
    <div className="row" key={folder.id}>
      <span className="row-text">
        <b>
          {folder.name}
          {folder.state === 'missing' && <Badge tone="amber">Drive not connected</Badge>}
          {folder.kind === 'backups' && <Badge>View only</Badge>}
        </b>
        <small>{accessSummary(folder, data.people)}</small>
        <small className="muted">{folder.path}</small>
      </span>
      <Button icon={Users} onClick={() => setEditing(folder)} disabled={folder.state === 'missing'}>
        Choose people
      </Button>
    </div>
  );
  return (
    <>
      <PageHeader
        title={many ? `Storage on ${current.name}` : 'Storage'}
        description={
          home
            ? 'Your drives, and which folders each person sees in Nextcloud. Folders appear where they already are: nothing is copied.'
            : `The drives on ${current.name} and the libraries kept there.`
        }
        actions={
          home && (
            <Button variant="primary" icon={FolderPlus} onClick={() => setCreating(true)}>
              New folder
            </Button>
          )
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
      <Card title="Drives" flush>
        <div className="rows">
          {data.drives.map((drive) => (
            <div className="row" key={drive.id}>
              <HardDrive aria-hidden="true" />
              <span className="row-text">
                <b>
                  {drive.name}
                  {drive.new && <Badge tone="blue">New</Badge>}
                  {drive.state === 'missing' && <Badge tone="amber">Not connected</Badge>}
                </b>
                <small>
                  {drive.state === 'missing'
                    ? drive.problem
                    : `${bytes(drive.free_bytes)} free of ${bytes(drive.size_bytes)}${drive.detail ? ` · ${drive.detail}` : ''}`}
                </small>
                {drive.state === 'problem' && <small className="warning-text">{drive.problem}</small>}
                {home && <small className="muted">Shared folders: {drive.path}</small>}
              </span>
            </div>
          ))}
        </div>
      </Card>
      <LibrariesCard />
      {backups && (
        <Card title="Backups location" flush>
          <div className="rows">
            <div className="row">
              <span className="row-text">
                <b>Backups</b>
                <small>
                  {driveName(data.drives, backups.drive)} · <Link to="/settings/backups">Move backups</Link>
                </small>
              </span>
            </div>
          </div>
        </Card>
      )}
      {home && (
        <>
          <Card
            title="Shared folders"
            description="Folders at the top of each drive. Make new ones with New folder."
            flush
          >
            {onDrives.length ? (
              <div className="rows">{onDrives.map(row)}</div>
            ) : (
              <EmptyState icon={FolderPlus} title={otherDrives.length ? 'No folders yet' : 'No other drives yet'}>
                {otherDrives.length
                  ? 'Make a folder with New folder, then choose who sees it.'
                  : 'Connect another drive, or make a folder on this computer’s main drive with New folder.'}
              </EmptyState>
            )}
          </Card>
          {media.length > 0 && (
            <Card title="Media libraries" description="The folders your media apps play and fill." flush>
              <div className="rows">{media.map(row)}</div>
            </Card>
          )}
          {backups && (
            <Card title="Backups" description="The encrypted backups, to download or sync to another device." flush>
              <div className="rows">{row(backups)}</div>
            </Card>
          )}
          <p className="hint">
            <Users />
            <span>
              This computer’s own desktop login can always open these folders. Share links are made in Nextcloud, from
              any folder or file someone can see.
            </span>
          </p>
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
