import { Ear, Mic, Play, Volume2, Brain } from 'lucide-react';
import { type FormEvent, type ReactNode, useCallback, useState } from 'react';
import {
  type AiModels,
  type JobResponse,
  postJsonApi,
  putJsonApi,
  type VoicePage,
  type VoiceSample,
  type VoiceSpeechRequest,
} from '../../api';
import { Button, LinkButton } from '../../components/Button';
import { useConfirm } from '../../components/Dialog';
import { Callout, Card } from '../../components/Layout';
import { Summary, Flow, type Step } from '../../components/Viz';
import { Link } from '../../lib/router';
import type { Tone } from '../../lib/services';
import { useAction } from '../../lib/useAction';
import type { ApiState } from '../../lib/useApi';
import { JobLog } from './AiModelsCard';
import { useRemoveModel } from './ModelChoices';
import { ModelPicker } from './ModelPicker';
import { voiceSourceLabel } from './VoiceModelCard';

type Engine = NonNullable<VoicePage['settings']['stt_engine']>;

// The choices match STT_ENGINES in ctl/ai/voice_settings.py; streaming runs in LiveKit's own recognizer.
const HEARING: { id: Engine; label: string; hint: string }[] = [
  {
    id: 'whisper',
    label: 'Whole phrases (most accurate)',
    hint: 'Writes down each phrase once you stop talking, with the hearing model chosen here.',
  },
  {
    id: 'kroko',
    label: 'Streaming: Kroko (answers sooner)',
    hint: 'Writes as you talk, with punctuation, so answers start sooner. Kroko ASR by Banafo, licensed CC BY-SA.',
  },
  {
    id: 'zipformer',
    label: 'Streaming: Zipformer (answers sooner)',
    hint: 'Writes as you talk, so answers start sooner, but without punctuation, which can make the assistant wait longer to answer. Licensed Apache 2.0.',
  },
];

/** How the assistant sounds and hears: its own voice, and Speaches' models, which other apps share. */
export function VoiceSoundCard({
  api,
  ai,
  status,
  readOnly = false,
}: {
  api: ApiState<VoicePage>;
  ai: ApiState<AiModels>;
  /** The page's one sentence, and the colour of its dot. */
  status?: { tone: Tone; text: string; action?: ReactNode };
  readOnly?: boolean;
}) {
  const { data, error, reload } = api;
  const confirm = useConfirm();
  const { pending, run } = useAction();
  const [models, setModels] = useState<VoiceSpeechRequest | null>(null);
  const [jobId, setJobId] = useState('');
  const [running, setRunning] = useState(false);
  const finished = useCallback(
    (lost: boolean) => {
      setRunning(false);
      if (lost) setJobId('');
      void reload();
    },
    [reload],
  );
  const { remove, removing } = useRemoveModel(
    (model) => postJsonApi('/api/v1/ai/voice/speech/remove', { model: model.id }),
    () => void reload(),
  );
  const title = 'Voice';
  const description = 'How the voice assistant sounds, and the speech models that turn speech into text and back.';
  const sentence = status && (
    <Summary tone={status.tone} picture={status.action}>
      {status.text}
    </Summary>
  );
  if (!data)
    return (
      <Card title={title} description={description}>
        {error ? <p className="error-text">Could not load: {error}</p> : <p className="muted card-loading">Loading…</p>}
      </Card>
    );
  const speech = data.speech;
  if (!speech.installed)
    return (
      <>
        {sentence}
        <Callout
          tone="info"
          title="The speech app isn’t installed"
          action={<LinkButton to={`/apps/${speech.app_id}`}>View the speech app</LinkButton>}
        >
          The voice assistant hears and speaks through the speech app, on this server.
        </Callout>
      </>
    );
  const busy = running || Boolean(data.active_job_id);
  const voice = data.settings.voice;
  const defaultVoice = data.voices.find((item) => item.id === speech.default_voice);
  const draft = models ?? { stt_model: speech.stt.value, tts_model: speech.tts.value };
  const modelsEdited = draft.stt_model !== speech.stt.value || draft.tts_model !== speech.tts.value;

  const chooseHearing = async (engine: Engine) => {
    if (await run('hearing', () => putJsonApi<VoicePage>('/api/v1/ai/voice/settings', { stt_engine: engine }), 'Saved'))
      void reload();
  };
  const hearing = HEARING.find((item) => item.id === (data.settings.stt_engine ?? 'whisper')) ?? HEARING[0];
  const chooseVoice = async (id: string) => {
    if (await run('voice', () => putJsonApi<VoicePage>('/api/v1/ai/voice/settings', { voice: id }), 'Voice saved'))
      void reload();
  };
  const play = async () => {
    const sample = await run('sample', () =>
      postJsonApi<VoiceSample>('/api/v1/ai/voice/sample', { voice: voice || speech.default_voice }),
    );
    if (sample) void new Audio(`data:audio/mpeg;base64,${sample.audio}`).play();
  };
  const saveModels = async (event: FormEvent) => {
    event.preventDefault();
    if (
      !(await confirm({
        title: 'Change the speech models?',
        description:
          'The speech app is set up again: it downloads and checks the new models, then restarts. Voice calls and dictation pause for a few minutes, and every app using speech gets the new models.',
        confirmLabel: 'Change models',
      }))
    )
      return;
    const result = await run(
      'models',
      () => putJsonApi<JobResponse>('/api/v1/ai/voice/speech', draft),
      'The speech app is being set up with the new models.',
    );
    if (result) {
      setModels(null);
      setJobId(result.job.id);
      setRunning(true);
    }
  };

  const engine = data.settings.stt_engine ?? 'whisper';
  const chosenStt = speech.stt.options.find((model) => model.id === draft.stt_model);
  const chosenTts = speech.tts.options.find((model) => model.id === draft.tts_model);
  const answers = ai.data;
  const answerTrouble = answers?.settings.sources[0] === 'local' && (answers.runner_asleep || answers.runner_stopped);
  const picker = (label: string, options: typeof speech.stt.options, value: string, set: (id: string) => void) => (
    <ModelPicker
      label={label}
      models={options}
      value={value}
      onChange={set}
      disabled={busy}
      readOnly={readOnly}
      remove={(model) => void remove(model)}
      removing={removing}
    />
  );
  const steps: Step[] = [
    { key: 'speak', icon: <Mic />, title: 'You speak', detail: 'In a call or dictating.' },
    {
      key: 'hear',
      icon: <Ear />,
      title: 'Hearing',
      detail: engine === 'whisper' ? (chosenStt?.name ?? 'Choose a model') : hearing.label.replace('Streaming: ', ''),
      control: (
        <>
          <label className="field">
            <span className="sr-only">How it hears you</span>
            <select
              aria-label="How it hears you"
              value={hearing.id}
              disabled={readOnly || pending === 'hearing'}
              onChange={(event) => void chooseHearing(event.target.value as Engine)}
            >
              {HEARING.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.label}
                </option>
              ))}
            </select>
          </label>
          <small className="muted">{hearing.hint} The next call uses it.</small>
          {picker('Hearing model', speech.stt.options, draft.stt_model, (id) => setModels({ ...draft, stt_model: id }))}
        </>
      ),
    },
    {
      key: 'answer',
      icon: <Brain />,
      title: 'Answer',
      detail: answers ? `Same as chat: ${voiceSourceLabel(answers)}` : 'Same as chat',
      tone: answerTrouble ? 'amber' : undefined,
      tag: answers && (answers.settings.sources[0] === 'local' ? 'Stays home' : 'Leaves the house'),
      control: (
        <>
          {answerTrouble && (
            <small className="muted">
              {answers?.runner_asleep
                ? `The local model runs on ${answers.runner_machine}, which is asleep.`
                : 'The local runner is stopped: start it from Home.'}
            </small>
          )}
          <Link to="/settings/ai">Change in AI →</Link>
        </>
      ),
    },
    {
      key: 'speaking',
      icon: <Volume2 />,
      title: 'Speaking',
      detail: voice
        ? (data.voices.find((item) => item.id === voice)?.name ?? voice)
        : (defaultVoice?.name ?? 'Default voice'),
      control: (
        <>
          <div className="inline-field">
            <select
              aria-label="The assistant’s voice"
              value={voice}
              disabled={readOnly || pending === 'voice' || !data.voices.length}
              onChange={(event) => void chooseVoice(event.target.value)}
            >
              <option value="">
                Default voice{defaultVoice ? ` (${defaultVoice.name}, ${defaultVoice.accent})` : ''}
              </option>
              {data.voices.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name} · {item.accent}
                  {item.gender ? `, ${item.gender}` : ''}
                </option>
              ))}
            </select>
            <Button
              size="sm"
              icon={Play}
              loading={pending === 'sample'}
              disabled={!data.voices.length || busy}
              onClick={() => void play()}
            >
              Try
            </Button>
          </div>
          <small className="muted">
            {data.voices.length
              ? 'The next call uses it; no restart needed.'
              : 'The speech app isn’t answering, so its voices can’t be listed. Start it in Apps.'}
          </small>
          {picker('Speaking model', speech.tts.options, draft.tts_model, (id) =>
            setModels({ ...draft, tts_model: id }),
          )}
        </>
      ),
    },
    {
      key: 'hear-it',
      icon: <Volume2 />,
      title: 'You hear it',
      detail: chosenTts ? `Read aloud by ${chosenTts.name}.` : '',
    },
  ];

  return (
    <form className="model-form" onSubmit={(event) => void saveModels(event)}>
      {sentence}
      {speech.asleep && (
        <Callout tone="info" title={`Speech runs on ${speech.machine}, which is asleep`}>
          Voice calls and dictation work again once an administrator wakes {speech.machine}.
        </Callout>
      )}
      <div className="voice-flow">
        <Flow steps={steps} label="How the voice assistant works" />
      </div>
      <p className="muted">The speech models are shared with every app that uses speech.</p>
      {!readOnly && (
        <div className="button-row">
          <Button type="submit" size="sm" loading={pending === 'models'} disabled={!modelsEdited || busy}>
            Save speech models
          </Button>
          {modelsEdited && !busy && <small className="muted">Not saved yet: nothing changes until you save.</small>}
        </div>
      )}
      {(jobId || data.active_job_id) && <JobLog id={jobId || data.active_job_id} finished={finished} />}
    </form>
  );
}
