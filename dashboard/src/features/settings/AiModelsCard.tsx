import { type FormEvent, type ReactNode, useCallback, useEffect, useState } from 'react';
import {
  type AiModels,
  type AiModelsRequest,
  type AiTryResult,
  type JobDetailResponse,
  type JobResponse,
  type LocalModel,
  postJsonApi,
  putJsonApi,
} from '../../api';
import { Button } from '../../components/Button';
import { useConfirm } from '../../components/Dialog';
import { Callout, Card, Collapsible } from '../../components/Layout';
import { SaveBar } from '../../components/SaveBar';
import { Segmented } from '../../components/Segmented';
import { Badge } from '../../components/Status';
import { Flow, type Step, Summary } from '../../components/Viz';
import { ArrowLeftRight, Cloud, HardDrive, MessageSquare } from 'lucide-react';
import { DownloadStatus } from '../apps/InstallProgress';
import { useRemoveModel } from './ModelChoices';
import { ModelPicker } from './ModelPicker';
import { StartApp } from './StartApp';
import { humanize } from '../../lib/format';
import { useAction } from '../../lib/useAction';
import { type ApiState, useApi } from '../../lib/useApi';
import { JOB_POLL_MS, jobActive } from '../../lib/jobs';

type Source = AiModelsRequest['sources'][number];

/** Where chat runs, in words for the person choosing a model. */
export function whereChatRuns(data: Pick<AiModels, 'settings' | 'chat_models'>): string {
  const local = data.chat_models.find((model) => model.id === data.settings.chat_model);
  const [first, second] = data.settings.sources;
  if (first === 'local' && !second)
    return `Chat runs only on this server${local ? `, with ${local.name}` : ''}. Chat sends nothing to outside providers.`;
  if (first === 'local')
    return `Chat runs on this server with ${local?.name ?? 'the local model'} by default. Outside providers can be chosen in chat for harder questions.`;
  return second && local
    ? `Through your outside providers by default. ${local.name} (private) runs on this server and can be chosen in chat.`
    : 'Through your outside providers. Local models are off.';
}

function fitText(model: LocalModel): string {
  if (model.fit === 'good') return model.fit_where === 'gpu' ? 'Runs on the graphics card.' : 'Runs on the processor.';
  if (model.fit === 'slow') return 'Fits in memory but runs on the processor, so answers come slowly.';
  if (model.fit === 'too_big') return 'Needs more memory than is free beside your other apps.';
  return '';
}

/** A test answer from one model, or the outside providers, shown under it. */
function TryResult({ result }: { result: AiTryResult }) {
  return (
    <div className="model-try" aria-live="polite">
      <p>{result.answer || 'No answer came back.'}</p>
      <small className="muted">
        {result.name} on {result.where}: {result.seconds} s
        {result.loading_seconds ? ` (${result.loading_seconds} s to load it)` : ''}
        {result.tokens_per_second ? `, about ${result.tokens_per_second} tokens a second` : ''}.
        {result.runner_started
          ? ' The model runner was stopped, so it was started for this answer and stopped again.'
          : ''}
      </small>
    </div>
  );
}

/**
 * A settings change's progress. ``finished`` runs when it ends, and also when its progress cannot be read:
 * the card then goes by the server's own active job (``active_job_id``), so it never stays locked.
 */
export function JobLog({ id, finished }: { id: string; finished: (lost: boolean) => void }) {
  const job = useApi<JobDetailResponse>(`/api/v1/jobs/${id}`, {
    interval: (data) => (jobActive(data?.job.state) ? JOB_POLL_MS : 0),
  });
  const state = job.data?.job.state;
  const running = !state || ['queued', 'running'].includes(state);
  const lost = Boolean(job.error);
  useEffect(() => {
    if (!running || lost) finished(lost);
  }, [running, lost, finished]);
  if (lost && running)
    return (
      <Callout tone="warning" title="Progress could not be shown">
        {job.error} The change goes on; this card unlocks when it finishes.
      </Callout>
    );
  if (!job.data) return null;
  if (state === 'failed')
    return (
      <Callout tone="danger" title="Nothing was changed">
        {job.data.job.detail}
      </Callout>
    );
  if (!running) return null;
  const download = job.data.download;
  // The bar shows how far a download has got, so the line above it names the step, not the percentage.
  const latest = job.data.events
    .map((event) => event.detail)
    .filter((detail) => !(download?.state === 'downloading' && /: \d+% of /.test(detail)))
    .slice(-1)[0];
  return (
    <div className="model-job" aria-live="polite">
      <p className="model-job-step">{latest || humanize(job.data.job.step_id || job.data.job.state)}</p>
      {/* A model download shows the same bar as an app download: bytes, speed and time left. */}
      {download && download.state === 'downloading' && <DownloadStatus download={download} />}
      <Collapsible title="Live activity">
        <pre className="log">
          {job.data.events
            .slice(-8)
            .map((event) => event.detail)
            .join('\n')}
        </pre>
      </Collapsible>
    </div>
  );
}

/** The household switch for outside AI providers, the local chat model and the search model (R31). */
export function AiModelsCard({
  models,
  readOnly = false,
  chatApp,
}: {
  models: ApiState<AiModels>;
  readOnly?: boolean;
  /** The chat app choice, under the picture's Chat step. */
  chatApp?: ReactNode;
}) {
  const { data, error, reload } = models;
  const confirm = useConfirm();
  const { pending, run } = useAction();
  const [edits, setEdits] = useState<AiModelsRequest | null>(null);
  const [jobId, setJobId] = useState('');
  const [running, setRunning] = useState(false);
  const [tried, setTried] = useState<Record<string, AiTryResult>>({});
  const finished = useCallback(
    (lost: boolean) => {
      setRunning(false);
      // Unread progress: the server's active job (polled below) keeps the card locked while it runs.
      if (lost) setJobId('');
      void reload();
    },
    [reload],
  );
  const { remove, removing } = useRemoveModel(
    (model) => postJsonApi(`/api/v1/ai/models/${model.id}/remove`, {}),
    () => void reload(),
  );
  const title = 'Models on this server';
  if (!data)
    return (
      <Card title={title}>
        {error ? (
          <p className="error-text">Could not load: {error}</p>
        ) : (
          <p className="muted card-loading card-loading-tall">Loading…</p>
        )}
      </Card>
    );
  const saved = data.settings;
  const draft = edits ?? {
    sources: saved.sources,
    chat_model: saved.chat_model,
    embedding_model: saved.embedding_model,
    runner: data.runner,
  };
  const chosenRunner = draft.runner || data.runner;
  const runnerChanged = chosenRunner !== data.runner;
  const changed =
    draft.sources.join() !== saved.sources.join() ||
    draft.chat_model !== saved.chat_model ||
    draft.embedding_model !== saved.embedding_model ||
    runnerChanged;
  const embeddingChanged = draft.embedding_model !== saved.embedding_model;
  const locked = data.embedding_locked_by.length > 0;
  const busy = running || Boolean(data.active_job_id);
  const localOn = draft.sources.includes('local');
  const missingLocal = localOn && !draft.chat_model;
  // Turned-on sources in their order, then the ones turned off.
  const rows = [
    ...draft.sources,
    ...(['local', 'outside'] as const).filter((source) => !draft.sources.includes(source)),
  ];
  const toggle = (source: Source) =>
    setEdits({
      ...draft,
      sources: draft.sources.includes(source)
        ? draft.sources.filter((other) => other !== source)
        : [...draft.sources, source],
      chat_model: source === 'local' ? draft.chat_model || data.suggested : draft.chat_model,
    });
  const suggested = data.chat_models.find((model) => model.id === data.suggested);
  const tryIt = async (target: string) => {
    const result = await run(`try-${target}`, () =>
      postJsonApi<AiTryResult>('/api/v1/ai/models/try', { target, prompt: '' }),
    );
    if (result) setTried((current) => ({ ...current, [target]: result }));
  };
  const chosenChat = data.chat_models.find((model) => model.id === draft.chat_model);
  const runnerName = (id: string) => data.runners.find((runner) => runner.id === id)?.name || 'the model runner';

  const save = async (event: FormEvent) => {
    event.preventDefault();
    const outsideOn = draft.sources.includes('outside');
    const warnings = [
      draft.sources[0] === 'local' && saved.sources[0] !== 'local' && chosenChat && outsideOn
        ? `Chat will answer on this server with ${chosenChat.name}. Outside providers stay a choice in chat.`
        : '',
      !outsideOn && saved.sources.includes('outside')
        ? 'Chat and the voice assistant will use only the local model. Outside provider keys stay saved but are not used.'
        : '',
      embeddingChanged
        ? 'Document search in every app has to index its documents again with the new search model. Until it does, search may find nothing.'
        : '',
      runnerChanged
        ? `${runnerName(chosenRunner)} downloads the chosen models first; until they work, ${runnerName(data.runner)} keeps answering.`
        : '',
      chosenChat && !chosenChat.downloaded && !runnerChanged
        ? `${chosenChat.name} is downloaded first (${chosenChat.download_gb} GB).`
        : '',
      // Voice always answers with chat's setting and model, so one model is loaded for both.
      draft.sources.join() !== saved.sources.join() || draft.chat_model !== saved.chat_model
        ? 'The voice assistant follows this setting too.'
        : '',
    ].filter(Boolean);
    if (
      warnings.length &&
      !(await confirm({
        title: 'Change where AI runs?',
        description: warnings.join(' '),
        confirmLabel: 'Change',
        tone: embeddingChanged ? 'danger' : 'primary',
      }))
    )
      return;
    const result = await run(
      'models',
      () => putJsonApi<JobResponse>('/api/v1/ai/models', draft),
      'Mu3Lab is downloading and checking the models. Nothing changes until they work.',
    );
    if (result) {
      setEdits(null);
      setJobId(result.job.id);
      setRunning(true);
    }
  };

  // The local runner's state, as the step's status dot and one short line.
  const runnerLine = data.runner_asleep
    ? { tone: 'amber' as const, text: `${data.runner_machine} is asleep: an administrator can wake it.` }
    : data.runner_stopped
      ? { tone: 'gray' as const, text: 'The local runner is stopped.' }
      : !data.runner_reachable
        ? { tone: 'amber' as const, text: 'The local runner isn’t answering.' }
        : { tone: 'green' as const, text: data.runner_machine ? `Runs on ${data.runner_machine}.` : 'Ready.' };
  const steps: Step[] = [
    {
      key: 'chat',
      icon: <MessageSquare />,
      title: 'Chat',
      detail: 'Chat and the voice assistant ask here first.',
      control: chatApp,
    },
    ...rows.map((source, index): Step => {
      const on = draft.sources.includes(source);
      // The order in words: "1 Outside providers" read as a count.
      const place = on && draft.sources.length > 1 && (
        <span className="step-order">{index === 0 ? 'First' : 'Then'}</span>
      );
      return source === 'outside'
        ? {
            key: source,
            icon: <Cloud />,
            title: (
              <>
                {place}
                Outside providers
              </>
            ),
            detail: on ? 'The providers you connect. Messages leave this server.' : 'Off',
            tag: 'Leaves the house',
            control: (
              <>
                <label className="route-switch">
                  <input
                    type="checkbox"
                    checked={on}
                    // At least one stays on: chat needs somewhere to run.
                    disabled={readOnly || busy || (on && draft.sources.length === 1)}
                    onChange={() => toggle(source)}
                  />
                  Use outside providers
                </label>
                {saved.sources.includes('outside') && !readOnly && (
                  <Button
                    size="sm"
                    variant="ghost"
                    loading={pending === 'try-outside'}
                    onClick={() => void tryIt('outside')}
                  >
                    Try your outside providers
                  </Button>
                )}
                {tried.outside && <TryResult result={tried.outside} />}
              </>
            ),
          }
        : {
            key: source,
            icon: <HardDrive />,
            title: (
              <>
                {place}
                This server{on && chosenChat ? `: ${chosenChat.name}` : ''}
              </>
            ),
            detail: on ? runnerLine.text : 'Off',
            tone: on ? runnerLine.tone : 'gray',
            tag: 'Stays home',
            control: (
              <label className="route-switch">
                <input
                  type="checkbox"
                  checked={on}
                  disabled={readOnly || busy || (on && draft.sources.length === 1)}
                  onChange={() => toggle(source)}
                />
                Use local models
              </label>
            ),
          };
    }),
  ];
  const both = draft.sources.length > 1;
  const order = both
    ? draft.sources[0] === 'local'
      ? 'The first answers in every app. The second is a choice in the chat model menu; it never answers chat on its own when the first fails. The voice assistant does use it when the local model is slow or stopped, so a call never goes silent.'
      : 'The first answers in every app. The second is a choice in the chat model menu; it never answers on its own when the first fails.'
    : draft.sources[0] === 'local'
      ? 'If the local model stops working, chat and the voice assistant stop too: they never fall back to an outside provider.'
      : 'Turn on local models too to offer a private choice in chat.';
  // Never green while the local runner chat depends on is not running.
  const trouble = localOn && saved.sources.includes('local') && runnerLine.tone !== 'green';

  return (
    <form className="model-form" onSubmit={(event) => void save(event)}>
      <Summary
        // A stopped runner is grey with Start it beside it; one that should answer and doesn't is amber.
        tone={trouble ? runnerLine.tone : 'green'}
        picture={trouble && data.runner_stopped && !data.runner_asleep ? <StartApp id={data.runner} /> : undefined}
      >
        {whereChatRuns(data)}
        {trouble && !data.runner_asleep && ` ${runnerLine.text}`}
        {data.runner_asleep &&
          data.settings.sources.join() === 'local,outside' &&
          ' Until it wakes, outside providers answer.'}
      </Summary>
      <fieldset className="route" disabled={readOnly || busy}>
        <legend className="sr-only">Where chat runs</legend>
        <Flow steps={steps} label="Where chat runs" />
        <div className="route-foot">
          {both && !readOnly && (
            <Button
              size="sm"
              variant="ghost"
              icon={ArrowLeftRight}
              aria-label={`Put ${draft.sources[0] === 'local' ? 'outside providers' : 'local models'} first`}
              onClick={() => setEdits({ ...draft, sources: [...draft.sources].reverse() })}
            >
              Swap order
            </Button>
          )}
          <Collapsible title="What the order means">
            <p className="muted">{order}</p>
          </Collapsible>
        </div>
      </fieldset>
      <Card
        title={title}
        description="Only models reviewed for Mu3Lab are offered, each marked by how well it fits beside your other apps."
      >
        {/* What fits this computer beside the other apps, while local models are off. */}
        {!saved.sources.includes('local') && data.suggestion_reason && (
          <Callout
            tone="info"
            title={suggested ? `Suggested for this computer: ${suggested.name}` : 'Suggested: outside providers'}
          >
            {data.suggestion_reason}
          </Callout>
        )}
        {/* The runner is only worth a choice when more than one exists. */}
        {data.runners.length > 1 && (
          <div className="field">
            <span>Model runner</span>
            <Segmented
              label="Model runner"
              value={chosenRunner}
              disabled={readOnly || busy}
              options={data.runners.map((runner) => ({
                value: runner.id,
                label: runner.name,
                disabled: !runner.installed,
                title: runner.installed ? undefined : 'Install it from Apps first',
              }))}
              onChange={(runner) => setEdits({ ...draft, runner })}
            />
            <small className="muted">
              Runs the models below.
              {data.runners
                .filter((runner) => !runner.installed)
                .map((runner) => ` ${runner.name}: install it from Apps first.`)}
            </small>
          </div>
        )}
        {localOn ? (
          <ModelPicker
            label="Chat model on this server"
            // The fit verdict joins the reviewer's note.
            models={data.chat_models.map((model) => ({ ...model, note: `${model.note} ${fitText(model)}`.trim() }))}
            value={draft.chat_model ?? ''}
            onChange={(id) => setEdits({ ...draft, chat_model: id })}
            disabled={busy}
            readOnly={readOnly}
            remove={(model) => void remove(model)}
            removing={removing}
            badges={(model) => model.id === data.suggested && <Badge tone="blue">Suggested</Badge>}
            actions={(model) =>
              model.downloaded &&
              !readOnly && (
                <Button
                  size="sm"
                  variant="ghost"
                  loading={pending === `try-${model.id}`}
                  aria-label={`Try ${model.name}`}
                  onClick={() => void tryIt(model.id)}
                >
                  Try it
                </Button>
              )
            }
            below={(model) => tried[model.id] && <TryResult result={tried[model.id]} />}
            note={
              <small className="muted">
                Downloaded models stay on this server, so switching back is instant. Try it sends one test question.
              </small>
            }
          />
        ) : (
          <p className="muted">Turn on “Use local models” above to choose a chat model for this server.</p>
        )}
        <ModelPicker
          label="Search model"
          models={data.embedding_models}
          value={draft.embedding_model}
          onChange={(id) => setEdits({ ...draft, embedding_model: id })}
          disabled={busy}
          locked={locked}
          readOnly={readOnly}
          remove={(model) => void remove(model)}
          removing={removing}
          note={
            <small className="muted">
              {locked
                ? `${data.embedding_locked_by.join(', ')} keeps a search index built for one search model, so the search model cannot change while it is installed.`
                : 'Finds your documents by meaning, in every app that searches them.'}
            </small>
          }
        />
        {embeddingChanged && (
          <Callout tone="warning" title="Documents need indexing again">
            Apps that search your documents index them again with the new model.
          </Callout>
        )}
        {missingLocal && <p className="error-text">Choose a local chat model to run chat on this server.</p>}
        {(jobId || data.active_job_id) && <JobLog id={jobId || data.active_job_id} finished={finished} />}
      </Card>
      {/* One place to save for the whole page: the route picture, the models and the runner. */}
      <SaveBar
        show={!readOnly && changed && !busy}
        label="Save and apply"
        saving={pending === 'models'}
        disabled={missingLocal}
        onCancel={() => setEdits(null)}
      />
    </form>
  );
}
