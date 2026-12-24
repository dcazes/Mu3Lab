import type { BackupLibraries, BackupLibrary } from '../../api';
import { putJsonApi } from '../../api/client';
import { bytes } from '../../lib/format';
import { useAction } from '../../lib/useAction';
import { type ApiState, useApi } from '../../lib/useApi';

const PATH = '/api/v1/system/backups/libraries';

export function useBackupLibraries() {
  return useApi<BackupLibraries>(PATH);
}

/** "All backed up", or how many are left out. */
export function librariesText(libraries: BackupLibrary[]) {
  const out = libraries.filter((library) => !library.backed_up).length;
  return out ? `${out} of ${libraries.length} left out` : 'All backed up';
}

/** Which media libraries are backed up (ctl/backup/media_choice.py), each with a switch that saves at once. */
export function BackupLibrariesSection({ source }: { source: ApiState<BackupLibraries> }) {
  const { data, reload } = source;
  const { pending, run } = useAction();
  if (!data) return null;
  const save = async (library: BackupLibrary, backedUp: boolean) => {
    await run(library.name, () => putJsonApi<BackupLibraries>(PATH, { name: library.name, backed_up: backedUp }));
    void reload();
  };
  return (
    <section className="card-section" aria-labelledby="backup-libraries">
      <h2 id="backup-libraries">Media libraries</h2>
      <p className="muted">
        Turn off a library you can download again. It then exists only where it is now: if that drive fails, it’s gone.
        Backups made before keep it until they expire. Photos and other apps’ data are always backed up.
      </p>
      {data.libraries.map((library) => (
        <label className="switch-field" key={library.name}>
          <span className="switch-label">
            {library.title}
            <small>{bytes(library.bytes ?? 0)}</small>
          </span>
          <input
            type="checkbox"
            role="switch"
            aria-label={`Back up ${library.title}`}
            checked={library.backed_up}
            disabled={pending !== null}
            onChange={(event) => void save(library, event.target.checked)}
          />
        </label>
      ))}
    </section>
  );
}
