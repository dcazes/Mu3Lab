import { ChevronRight, File, Folder, HardDrive, Search, X } from 'lucide-react';
import { useState } from 'react';
import type { SharingFile, SharingFilesResponse } from '../../api';
import { bytes, relativeTime } from '../../lib/format';
import { useApi } from '../../lib/useApi';

export type Picked = Pick<SharingFile, 'name' | 'path' | 'kind'>;

/**
 * Browse your own Nextcloud files (and the shared folders you can see) one folder at a time, and
 * tick what to send. Ticks are kept while you move between folders.
 */
export function FilePicker({ picked, onChange }: { picked: Picked[]; onChange: (picked: Picked[]) => void }) {
  const [path, setPath] = useState('');
  const [filter, setFilter] = useState('');
  const listing = useApi<SharingFilesResponse>(`/api/v1/sharing/files?path=${encodeURIComponent(path)}`);
  const parts = path ? path.split('/') : [];
  const items = (listing.data?.items || []).filter((item) =>
    item.name.toLocaleLowerCase().includes(filter.trim().toLocaleLowerCase()),
  );
  const chosen = new Set(picked.map((item) => item.path));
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
        <label className="search-input file-search">
          <Search />
          <input
            value={filter}
            onChange={(event) => setFilter(event.target.value)}
            placeholder="Filter this folder"
            aria-label="Filter this folder"
          />
        </label>
      </div>
      <div className="file-list" role="list">
        {listing.error ? (
          <p className="error-text file-note">{listing.error}</p>
        ) : !listing.data ? (
          <p className="muted file-note">Loading your files…</p>
        ) : items.length === 0 ? (
          <p className="muted file-note">{filter ? 'Nothing here matches.' : 'This folder is empty.'}</p>
        ) : (
          items.map((item) => (
            <div className={`file-row${chosen.has(item.path) ? ' picked' : ''}`} role="listitem" key={item.path}>
              <input
                type="checkbox"
                aria-label={`Send ${item.name}`}
                checked={chosen.has(item.path)}
                disabled={!item.shareable}
                onChange={(event) => toggle(item, event.target.checked)}
              />
              {item.kind === 'folder' ? (
                <button type="button" className="file-name" onClick={() => open(item.path)} title={`Open ${item.name}`}>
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
      {picked.length > 0 && (
        <div className="file-picked" aria-label="Chosen to send">
          {picked.map((item) => (
            <span className="chip" key={item.path} title={item.path}>
              {item.kind === 'folder' ? <Folder /> : <File />}
              {item.name}
              <button
                type="button"
                className="chip-remove"
                aria-label={`Don’t send ${item.name}`}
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
