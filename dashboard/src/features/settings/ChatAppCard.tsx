import { type ChatApps, putJsonApi } from '../../api';
import { Segmented } from '../../components/Segmented';
import { Link } from '../../lib/router';
import { useAction } from '../../lib/useAction';
import { useApi } from '../../lib/useApi';
import { toastUndo } from '../../lib/undo';
import { useDashboard } from '../../state/dashboard';

/** Which installed chat app the Chat page shows for the whole household: the Chat step of AI's picture. */
export function ChatAppChoice() {
  const { data, error, reload } = useApi<ChatApps>('/api/v1/chat/apps');
  const { refresh } = useDashboard();
  const { pending, run } = useAction();
  if (!data)
    return error ? (
      <small className="error-text">Could not load the chat apps: {error}</small>
    ) : (
      <small className="muted">Loading…</small>
    );
  // An older control plane, mid-update, may not answer this yet.
  const apps = data.apps ?? [];
  const installed = apps.filter((app) => app.installed);
  const missing = apps.filter((app) => !app.installed);
  const current = installed.find((app) => app.selected);
  const choose = async (id: string, undo = true) => {
    const name = apps.find((app) => app.id === id)?.name ?? id;
    if (!(await run('chat', () => putJsonApi<ChatApps>('/api/v1/chat/apps', { app_id: id })))) return;
    void reload();
    void refresh();
    if (undo && current) toastUndo(`Chat now shows ${name}`, () => void choose(current.id, false), 'chat-app');
  };
  const get = missing[0] && (
    <Link to={`/apps/${missing[0].id}`}>Get {missing.map((app) => app.name).join(' or ')}</Link>
  );
  if (!installed.length) return null;
  // With one chat app there is nothing to choose: say which it is, and how to get another.
  if (installed.length === 1)
    return (
      <small className="muted">
        Chat app: <b>{installed[0].name}</b>. {get}
      </small>
    );
  return (
    <>
      <Segmented
        label="Chat app"
        value={current?.id ?? ''}
        options={installed.map((app) => ({ value: app.id, label: app.name }))}
        onChange={(id) => void choose(id)}
        disabled={Boolean(pending)}
      />
      <small className="muted">The chat app everyone sees. Each keeps its own conversations. {get}</small>
    </>
  );
}
