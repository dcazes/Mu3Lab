import { type FormEvent, useState } from 'react';
import type { PersonChatResponse } from '../../api';
import { putJsonApi } from '../../api/client';
import { Button } from '../../components/Button';
import { Dialog } from '../../components/Dialog';
import { useAction } from '../../lib/useAction';
import { useApi } from '../../lib/useApi';

/**
 * What one person's chat may change. Administrators' chat may change anything their apps allow;
 * everyone else's looks things up, except in the shared apps ticked here.
 */
export function PersonChatDialog({
  person,
  onClose,
}: {
  person: { username: string; name: string } | null;
  onClose: () => void;
}) {
  const path = person ? `/api/v1/people/${encodeURIComponent(person.username)}/chat` : null;
  const current = useApi<PersonChatResponse>(path);
  const { pending, run } = useAction();
  const [edits, setEdits] = useState<Record<string, boolean>>({});
  const close = () => {
    setEdits({});
    onClose();
  };
  if (!person) return <Dialog open={false} onClose={close} title="" />;
  const data = current.data;
  const chosen = (id: string, saved: boolean) => edits[id] ?? saved;
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!data || !path) return;
    const apps = data.apps.filter((app) => chosen(app.id, app.changes)).map((app) => app.id);
    const done = await run(
      'save',
      () => putJsonApi<PersonChatResponse>(path, { apps }),
      `Saved. ${person.name}’s chat follows within a few minutes.`,
    );
    if (done) close();
  };
  return (
    <Dialog
      open
      onClose={close}
      title={`What ${person.name}’s chat may change`}
      description="Chat can always look things up for them. Here you choose the shared apps where it may also add, change or delete things for them. Their own private apps are always theirs to change."
      footer={
        data &&
        !data.admin &&
        data.apps.length > 0 && (
          <>
            <Button onClick={close}>Cancel</Button>
            <Button variant="primary" type="submit" form="chat-rights-form" loading={pending === 'save'}>
              Save
            </Button>
          </>
        )
      }
    >
      {current.error ? (
        <p className="error-text">Could not load this: {current.error}</p>
      ) : !data ? (
        <p className="muted">Loading…</p>
      ) : data.admin ? (
        <p className="muted">
          {person.name} is an administrator, so their chat may make changes in every app. Make them a household member
          to choose app by app.
        </p>
      ) : !data.apps.length ? (
        <p className="muted">No installed app has a shared assistant yet.</p>
      ) : (
        <form className="form" id="chat-rights-form" onSubmit={(event) => void submit(event)}>
          {data.apps.map((app) => (
            <label key={app.id} className="switch-field">
              <span className="switch-label">
                {app.name}
                <small>
                  {chosen(app.id, app.changes) ? 'Looks things up and makes changes' : 'Looks things up only'}
                </small>
              </span>
              <input
                type="checkbox"
                role="switch"
                aria-label={`Let ${person.name}’s chat change ${app.name}`}
                checked={chosen(app.id, app.changes)}
                onChange={(event) => setEdits((saved) => ({ ...saved, [app.id]: event.target.checked }))}
              />
            </label>
          ))}
        </form>
      )}
    </Dialog>
  );
}
