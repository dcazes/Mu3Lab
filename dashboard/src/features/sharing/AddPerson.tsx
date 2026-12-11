import { ArrowLeft, CheckCircle2, Link2, Loader2, UserPlus } from 'lucide-react';
import { type FormEvent, useEffect, useRef, useState } from 'react';
import { postJsonApi, type SharingPerson, type SharingPersonResponse } from '../../api';
import { Button, ExternalButton } from '../../components/Button';
import { Callout } from '../../components/Layout';
import { Segmented } from '../../components/Segmented';
import { errorText } from '../../lib/format';
import { useAction } from '../../lib/useAction';
import { DAY_TEXT } from './message';

// While the step is open Mu3Lab asks Tailscale every few seconds, for up to ten minutes.
const WATCH_EVERY_MS = 4000;
const WATCH_FOR_MS = 10 * 60 * 1000;

export function DaysChoice({
  days,
  value,
  onChange,
}: {
  days: number[];
  value: number;
  onChange: (days: number) => void;
}) {
  return (
    <Segmented
      label="How long they can open files"
      value={String(value)}
      options={days.map((option) => ({ value: String(option), label: DAY_TEXT[option] ?? `${option} days` }))}
      onChange={(chosen) => onChange(Number(chosen))}
    />
  );
}

/**
 * Step two of adding someone: share only this server with them in Tailscale. Mu3Lab watches for
 * the share link while this is open, so the administrator only clicks Share and Copy share link.
 */
export function TailscaleLinkStep({
  person,
  machinePage,
  onFound,
}: {
  person: SharingPerson;
  machinePage: string;
  onFound: (person: SharingPerson) => void;
}) {
  const [watching, setWatching] = useState(true);
  const [error, setError] = useState('');
  const [checking, setChecking] = useState(false);
  const found = useRef(onFound);
  useEffect(() => {
    found.current = onFound;
  });

  const check = async () => {
    setChecking(true);
    try {
      const result = await postJsonApi<SharingPersonResponse>(
        `/api/v1/sharing/people/${encodeURIComponent(person.id)}/invite`,
        {},
      );
      setError('');
      if (result.person.state !== 'needs_invite') {
        setWatching(false);
        found.current(result.person);
      }
    } catch (cause) {
      setError(errorText(cause));
    } finally {
      setChecking(false);
    }
  };

  useEffect(() => {
    if (!watching) return;
    const begun = Date.now();
    const timer = window.setInterval(() => {
      if (Date.now() - begun > WATCH_FOR_MS) {
        setWatching(false);
        return;
      }
      void check();
    }, WATCH_EVERY_MS);
    return () => window.clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [watching, person.id]);

  return (
    <div className="stack">
      <p>
        Share only this server with {person.name} in Tailscale. They’ll reach your files here and nothing else on your
        network.
      </p>
      <ol className="steps-list">
        <li>
          <ExternalButton href={machinePage} icon={Link2} variant="primary">
            Open this server in Tailscale
          </ExternalButton>
        </li>
        <li>
          Choose <b>Share…</b>, then <b>Copy share link</b>. You don’t need to paste it anywhere.
        </li>
        <li>Come back here. Mu3Lab finds the link by itself.</li>
      </ol>
      {error && <p className="warning-text">{error}</p>}
      {watching ? (
        <p className="muted watch-line" role="status">
          <Loader2 className="spin" /> Watching for the new share link…
        </p>
      ) : (
        <div className="inline">
          <span className="muted">Not found yet.</span>
          <Button
            size="sm"
            loading={checking}
            onClick={() => {
              setWatching(true);
              void check();
            }}
          >
            Look again
          </Button>
        </div>
      )}
    </div>
  );
}

/** Add someone from outside the household: a name and how long, then their Tailscale share link. */
export function AddPerson({
  days,
  defaultDays,
  machinePage,
  onDone,
  back,
}: {
  days: number[];
  defaultDays: number;
  machinePage: string;
  onDone: (person: SharingPerson) => void;
  /** Back to the step before, beside the main button. */
  back?: () => void;
}) {
  const { pending, run } = useAction();
  const [name, setName] = useState('');
  const [length, setLength] = useState(defaultDays);
  const [person, setPerson] = useState<SharingPerson | null>(null);
  const [ready, setReady] = useState<SharingPerson | null>(null);
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const result = await run('add', () =>
      postJsonApi<SharingPersonResponse>('/api/v1/sharing/people', { name, days: length }),
    );
    if (result) setPerson(result.person);
  };
  if (ready)
    return (
      <div className="stack">
        <Callout tone="success" icon={CheckCircle2} title={`${ready.name} is ready`}>
          Mu3Lab has their Tailscale invite. It goes in the message with the files you send them.
        </Callout>
        <div className="step-actions">
          <Button variant="primary" onClick={() => onDone(ready)} data-autofocus>
            Continue
          </Button>
        </div>
      </div>
    );
  if (person) return <TailscaleLinkStep person={person} machinePage={machinePage} onFound={setReady} />;
  return (
    <form className="form" onSubmit={submit}>
      <label className="field">
        <span>Their name</span>
        <input
          value={name}
          onChange={(event) => setName(event.target.value)}
          autoComplete="off"
          maxLength={80}
          required
          data-autofocus
        />
        <small>Shown to your household, and used to greet them in the message.</small>
      </label>
      <div className="field">
        <span>How long they can open files</span>
        <DaysChoice days={days} value={length} onChange={setLength} />
        <small>When it ends, Mu3Lab withdraws their Tailscale access and stops every link sent to them.</small>
      </div>
      <div className="step-actions">
        {back && (
          <Button icon={ArrowLeft} onClick={back}>
            Back
          </Button>
        )}
        <Button type="submit" variant="primary" icon={UserPlus} loading={pending === 'add'}>
          Add and share this server
        </Button>
      </div>
    </form>
  );
}
