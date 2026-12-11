import { useState } from 'react';
import { putJsonApi, type VoicePage, type VoiceSettingsRequest } from '../../api';
import { Card } from '../../components/Layout';
import { Picker } from '../../components/Picker';
import { Segmented } from '../../components/Segmented';
import { toastUndo } from '../../lib/undo';
import { useAction } from '../../lib/useAction';
import type { ApiState } from '../../lib/useApi';

/** Saves voice settings at once; the toast's Undo puts the earlier values back. */
export function useVoiceSave({ data, reload }: ApiState<VoicePage>) {
  const { pending, run } = useAction();
  const save = async (key: string, body: VoiceSettingsRequest, undo = true): Promise<void> => {
    const settings: Record<string, unknown> = data?.settings ?? {};
    const before = Object.fromEntries(Object.keys(body).map((name) => [name, settings[name]])) as VoiceSettingsRequest;
    if (!(await run(key, () => putJsonApi<VoicePage>('/api/v1/ai/voice/settings', body)))) return;
    void reload();
    if (undo) toastUndo('Saved; the next call uses it', () => void save(key, before, false), `voice-${key}`);
  };
  return { pending, save };
}

type Responsiveness = VoicePage['settings']['responsiveness'];

// The seconds match MAX_WAIT_SECONDS in apps/livekit/voice-agent/src/agent.py.
// How long a call may stay quiet before the assistant checks on the person, then ends it.
const QUIET: { seconds: number; label: string }[] = [
  { seconds: 30, label: 'After 30 seconds' },
  { seconds: 60, label: 'After 1 minute' },
  { seconds: 120, label: 'After 2 minutes' },
  { seconds: 300, label: 'After 5 minutes' },
  { seconds: 0, label: 'Never' },
];

// Said when an answer is slow to start; turning the phrase back on starts from this.
const WAIT_PHRASE = 'One moment.';

const RESPONSIVENESS: { id: Responsiveness; label: string; hint: string }[] = [
  {
    id: 'fast',
    label: 'Fast',
    hint: 'Answers soonest. When you sound unfinished it waits at most 1 second, so a long pause mid-sentence can be cut off.',
  },
  {
    id: 'balanced',
    label: 'Balanced',
    hint: 'When you sound unfinished it waits up to 2 seconds for the rest. Right for most people.',
  },
  {
    id: 'patient',
    label: 'Patient',
    hint: 'Waits up to 3 seconds when you sound unfinished. For slower or more thoughtful speakers.',
  },
];

/** How the conversation feels: how long the assistant waits for you, and whether you can talk over it. */
export function VoiceConversationCard({ api, readOnly = false }: { api: ApiState<VoicePage>; readOnly?: boolean }) {
  const { data, error } = api;
  const { pending, save: change } = useVoiceSave(api);
  const title = 'Listening';
  const description =
    'When the voice assistant decides you have finished, whether you can talk over it, and what it says while it thinks.';
  if (!data)
    return (
      <Card title={title} description={description}>
        {error ? <p className="error-text">Could not load: {error}</p> : <p className="muted card-loading">Loading…</p>}
      </Card>
    );
  const settings = data.settings;
  const chosen = RESPONSIVENESS.find((item) => item.id === settings.responsiveness) ?? RESPONSIVENESS[1];
  return (
    <Card title={title} description={description}>
      <div className="form">
        <div className="field">
          <span>Responsiveness</span>
          <Segmented
            label="Responsiveness"
            value={settings.responsiveness}
            disabled={readOnly || Boolean(pending)}
            options={RESPONSIVENESS.map((item) => ({ value: item.id, label: item.label }))}
            onChange={(responsiveness) => void change('responsiveness', { responsiveness })}
          />
          <small className="muted">{chosen.hint}</small>
        </div>
        <label className="switch-field">
          <span className="switch-label">
            Let people interrupt
            <small>Talking over the assistant stops it. Turn this off if background noise keeps cutting it off.</small>
          </span>
          <input
            type="checkbox"
            role="switch"
            aria-label="Let people interrupt"
            checked={settings.interruptions}
            disabled={readOnly || pending === 'interruptions'}
            onChange={(event) => void change('interruptions', { interruptions: event.target.checked })}
          />
        </label>
        <QuietCalls
          after={settings.silence_after ?? 30}
          disabled={readOnly || Boolean(pending)}
          onSave={(body) => void change('silence_after', body)}
        />
        <WaitPhrase
          phrase={settings.wait_phrase ?? ''}
          after={settings.wait_after ?? 1.5}
          disabled={readOnly || Boolean(pending)}
          onSave={(body) => void change('wait_phrase', body)}
        />
      </div>
    </Card>
  );
}

/** A short phrase when an answer's first words are slow, so nobody sits in silence. */
function WaitPhrase({
  phrase,
  after,
  disabled,
  onSave,
}: {
  phrase: string;
  after: number;
  disabled: boolean;
  onSave: (body: VoiceSettingsRequest) => void;
}) {
  const on = Boolean(phrase);
  return (
    <>
      <label className="switch-field">
        <span className="switch-label">
          Say something when an answer is slow
          <small>
            If the answer hasn’t started after {after} seconds, the assistant says a short phrase so you know it heard
            you.
          </small>
        </span>
        <input
          type="checkbox"
          role="switch"
          aria-label="Say something when an answer is slow"
          checked={on}
          disabled={disabled}
          onChange={(event) => onSave({ wait_phrase: event.target.checked ? WAIT_PHRASE : '' })}
        />
      </label>
      {on && <PhraseInput key={phrase} phrase={phrase} disabled={disabled} onSave={onSave} />}
    </>
  );
}

/** The phrase itself, saved when you leave the box or press Enter (a fresh box after each save). */
function PhraseInput({
  phrase,
  disabled,
  onSave,
}: {
  phrase: string;
  disabled: boolean;
  onSave: (body: VoiceSettingsRequest) => void;
}) {
  const [draft, setDraft] = useState(phrase);
  const save = () => {
    const words = draft.trim();
    if (words && words !== phrase) onSave({ wait_phrase: words });
    else setDraft(phrase);
  };
  return (
    <label className="field">
      <span>What it says</span>
      <input
        value={draft}
        maxLength={80}
        disabled={disabled}
        onChange={(event) => setDraft(event.target.value)}
        onBlur={save}
        onKeyDown={(event) => {
          if (event.key === 'Enter') save();
        }}
      />
    </label>
  );
}

/** A page left open must not keep the speech and answer models busy: quiet calls end by themselves. */
function QuietCalls({
  after,
  disabled,
  onSave,
}: {
  after: number;
  disabled: boolean;
  onSave: (body: VoiceSettingsRequest) => void;
}) {
  const known = QUIET.some((item) => item.seconds === after);
  return (
    <div className="field">
      <Picker
        label="End a quiet call"
        value={String(after)}
        disabled={disabled}
        options={[
          ...(known ? [] : [{ value: String(after), label: `After ${after} seconds` }]),
          ...QUIET.map((item) => ({ value: String(item.seconds), label: item.label })),
        ]}
        onChange={(value) => onSave({ silence_after: Number(value) })}
      />
      <small className="muted">
        {after
          ? 'When nobody has spoken for this long, the assistant asks whether you’re still there, then says goodbye and ends the call. This frees the speech and answer models for others.'
          : 'Calls stay open until you end them, even when nobody is speaking.'}
      </small>
    </div>
  );
}
