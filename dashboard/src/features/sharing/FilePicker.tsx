import { ChevronRight, File, Folder, HardDrive, Loader2, Search, Upload, X } from 'lucide-react';
import { type DragEvent, useRef, useState } from 'react';
import { toast } from 'sonner';
import { type SharingFile, type SharingFilesResponse, type SharingUploadResponse, uploadFileApi } from '../../api';
import { Button, ExternalButton, LinkButton } from '../../components/Button';
import { EmptyState } from '../../components/Layout';
import { bytes, errorText, relativeTime } from '../../lib/format';
import { launchTarget } from '../../lib/services';
import { useApi } from '../../lib/useApi';
import { useDashboard } from '../../state/dashboard';

export type Picked = Pick<SharingFile, 'name' | 'path' | 'kind'>;

/**
 * Browse your own Nextcloud files (and the shared folders you can see) one folder at a time, and
 * tick what to send. Ticks are kept while you move between folders. Files from this device
 * (Upload, or dropped on the list) are saved into the open folder first, then ticked.
 */
export function FilePicker({
  picked,
  onChange,
  verb = 'send',
}: {
  picked: Picked[];
  onChange: (picked: Picked[]) => void;
  /** What ticking does, for its labels: "send" (Sharing), "import" (Move in). */
  verb?: 'send' | 'import';
}) {
  const Verb = verb === 'send' ? 'Send' : 'Import';
  const [path, setPath] = useState('');
  const [filter, setFilter] = useState('');
  const listing = useApi<SharingFilesResponse>(`/api/v1/sharing/files?path=${encodeURIComponent(path)}`);
  const nextcloud = useDashboard().data.services.services.find((service) => service.id === 'nextcloud');
  const target = nextcloud ? launchTarget(nextcloud) : null;
  const parts = path ? path.split('/') : [];
  const items = (listing.data?.items || []).filter((item) =>
    item.name.toLocaleLowerCase().includes(filter.trim().toLocaleLowerCase()),
  );
  const chosen = new Set(picked.map((item) => item.path));
  const input = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState<{ name: string; index: number; total: number } | null>(null);
  const [dragging, setDragging] = useState(false);
  const folderName = parts[parts.length - 1] || 'Your files';

  // One at a time, into the folder open now; each saved file is ticked, so Next sends it.
  const upload = async (files: File[]) => {
    if (!files.length || uploading) return;
    const folder = path;
    let added = picked;
    for (const [index, file] of files.entries()) {
      setUploading({ name: file.name, index: index + 1, total: files.length });
      try {
        const result = await uploadFileApi<SharingUploadResponse>(
          `/api/v1/sharing/files/upload?path=${encodeURIComponent(folder)}&name=${encodeURIComponent(file.name)}`,
          file,
        );
        const { name, path: saved, kind } = result.item;
        added = [...added, { name, path: saved, kind }];
        onChange(added);
        if (name !== file.name) toast.info(`${file.name} was already there, so this one is ${name}`);
      } catch (error) {
        toast.error(`${file.name}: ${errorText(error)}`);
      }
    }
    setUploading(null);
    void listing.reload();
  };
  const dropped = (event: DragEvent) => {
    event.preventDefault();
    setDragging(false);
    // Folders can't be read from a drop, only files.
    void upload([...event.dataTransfer.files].filter((file) => file.size > 0 || file.type));
  };
  const open = (next: string) => {
    setPath(next);
    setFilter('');
  };
  const toggle = (item: SharingFile, on: boolean) =>
    onChange(
      on
        ? [...picked, { name: item.name, path: item.path, kind: item.kind }]
        : picked.filter((p) => p.path !== item.path),
    );

  return (
    <div className="file-picker">
      {(!listing.error || path) && (
        <div className="file-picker-bar">
          <nav className="file-crumbs" aria-label="Folder">
            <button type="button" onClick={() => open('')} aria-current={path ? undefined : 'location'}>
              <HardDrive /> Your files
            </button>
            {parts.map((part, index) => {
              const to = parts.slice(0, index + 1).join('/');
              return (
                <span key={to} className="file-crumb">
                  <ChevronRight aria-hidden="true" />
                  <button type="button" onClick={() => open(to)} aria-current={to === path ? 'location' : undefined}>
                    {part}
                  </button>
                </span>
              );
            })}
          </nav>
          {!listing.error && (
            <div className="file-picker-tools">
              <label className="search-input file-search">
                <Search />
                <input
                  value={filter}
                  onChange={(event) => setFilter(event.target.value)}
                  placeholder="Filter this folder"
                  aria-label="Filter this folder"
                />
              </label>
              <Button
                icon={Upload}
                loading={Boolean(uploading)}
                title={`Upload files from this device into ${folderName}`}
                onClick={() => input.current?.click()}
              >
                Upload
              </Button>
              <input
                ref={input}
                type="file"
                multiple
                hidden
                onChange={(event) => {
                  void upload([...(event.target.files || [])]);
                  event.target.value = '';
                }}
              />
            </div>
          )}
        </div>
      )}
      {uploading && (
        <p className="muted watch-line" role="status">
          <Loader2 className="spin" /> Saving {uploading.name} to {folderName}
          {uploading.total > 1 ? ` (${uploading.index} of ${uploading.total})` : ''}…
        </p>
      )}
      {listing.error ? (
        <EmptyState
          icon={Folder}
          title="Your files can’t be shown yet"
          action={
            <div className="button-row">
              {target ? (
                <ExternalButton variant="primary" href={target.url}>
                  Open Nextcloud
                </ExternalButton>
              ) : (
                <LinkButton variant="primary" to="/apps/nextcloud">
                  Open Nextcloud
                </LinkButton>
              )}
              <Button onClick={() => void listing.reload()}>Try again</Button>
            </div>
          }
        >
          {listing.error}
        </EmptyState>
      ) : (
        <div
          className={`file-list${dragging ? ' dropping' : ''}`}
          role="list"
          onDragOver={(event) => {
            if (!event.dataTransfer.types.includes('Files')) return;
            event.preventDefault();
            setDragging(true);
          }}
          onDragLeave={(event) => {
            if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDragging(false);
          }}
          onDrop={dropped}
        >
          {!listing.data ? (
            <p className="muted file-note">Loading your files…</p>
          ) : items.length === 0 ? (
            <p className="muted file-note">
              {filter ? 'Nothing here matches.' : 'This folder is empty. Upload files, or drop them here.'}
            </p>
          ) : (
            items.map((item) => (
              <div className={`file-row${chosen.has(item.path) ? ' picked' : ''}`} role="listitem" key={item.path}>
                <input
                  type="checkbox"
                  aria-label={`${Verb} ${item.name}`}
                  checked={chosen.has(item.path)}
                  disabled={!item.shareable}
                  onChange={(event) => toggle(item, event.target.checked)}
                />
                {item.kind === 'folder' ? (
                  <button
                    type="button"
                    className="file-name"
                    onClick={() => open(item.path)}
                    title={`Open ${item.name}`}
                  >
                    <Folder className="file-icon folder" />
                    <span>{item.name}</span>
                    <ChevronRight className="file-open" aria-hidden="true" />
                  </button>
                ) : (
                  <button
                    type="button"
                    className="file-name"
                    disabled={!item.shareable}
                    aria-pressed={chosen.has(item.path)}
                    onClick={() => toggle(item, !chosen.has(item.path))}
                  >
                    <File className="file-icon" />
                    <span>{item.name}</span>
                  </button>
                )}
                <small className="file-meta">
                  {!item.shareable
                    ? 'Can’t be shared'
                    : [item.size ? bytes(item.size) : '', relativeTime(item.modified)].filter(Boolean).join(' · ')}
                </small>
              </div>
            ))
          )}
        </div>
      )}
      {picked.length > 0 && (
        <div className="file-picked" aria-label={`Chosen to ${verb}`}>
          {picked.map((item) => (
            <span className="chip" key={item.path} title={item.path}>
              {item.kind === 'folder' ? <Folder /> : <File />}
              {item.name}
              <button
                type="button"
                className="chip-remove"
                aria-label={`Don’t ${verb} ${item.name}`}
                onClick={() => onChange(picked.filter((p) => p.path !== item.path))}
              >
                <X />
              </button>
            </span>
          ))}
        </div>
      )}
    </div>
  );
}
