import { Mic } from 'lucide-react';
import type { AiModels, Service, VoicePage } from '../../api';
import { ExternalButton, LinkButton } from '../../components/Button';
import { Callout, Collapsible, PageHeader } from '../../components/Layout';
import { PageHelp } from '../../components/PageHelp';
import { Summary } from '../../components/Viz';
import { JOB_POLL_MS } from '../../lib/jobs';
import { launchTarget, stateTone, statusText } from '../../lib/services';
import { useApi } from '../../lib/useApi';
import { useDashboard, useIsAdmin } from '../../state/dashboard';
import { AdminChoices } from './AdminChoices';
import { StartApp } from './StartApp';
import { VoiceAppsCard } from './VoiceAppsCard';
import { VoiceConversationCard } from './VoiceConversationCard';
import { VoiceKeyCard } from './VoiceKeyCard';
import { voiceSourceLabel, VoiceModelCard } from './VoiceModelCard';
import { VoiceReportsCard } from './VoiceReportsCard';
import { VoiceSoundCard } from './VoiceSoundCard';
import { VoiceTimingCard } from './VoiceTimingCard';

const VOICE_APP = 'livekit';

/** The page's one sentence: how the voice assistant stands now: running, where answers come from, its voice. */
function voiceStatus(app?: Service, ai?: AiModels | null, page?: VoicePage | null) {
  if (!app || !ai || !page) return undefined;
  const voice = page.voices.find((item) => item.id === (page.settings.voice || page.speech.default_voice));
  const stopped = app.display_state === 'stopped';
  const parts = [
    stopped ? 'Stopped: calls can’t start until it runs' : statusText(app),
    voiceSourceLabel(ai),
    voice ? `Voice ${voice.name}` : '',
    page.settings.search && page.search_installed ? 'Web search on' : '',
  ];
  return {
    // Stopped is something to act on, not a grey footnote.
    tone: stopped ? ('amber' as const) : stateTone(app.display_state),
    text: parts.filter(Boolean).join(' · '),
    action: stopped ? <StartApp id={VOICE_APP} /> : undefined,
  };
}

export function VoiceSettings() {
  const isAdmin = useIsAdmin();
  const { data: dashboard } = useDashboard();
  // Followed while a settings change runs, so the cards unlock when it ends.
  const ai = useApi<AiModels>('/api/v1/ai/models', {
    interval: (current) => (current?.active_job_id ? JOB_POLL_MS : 0),
  });
  const page = useApi<VoicePage>('/api/v1/ai/voice/settings', {
    interval: (current) => (current?.active_job_id ? JOB_POLL_MS : 0),
  });
  const app = dashboard.services.services.find((service) => service.id === VOICE_APP);
  const talk = app ? launchTarget(app) : null;
  const status = voiceStatus(app, ai.data, page.data);
  return (
    <>
      <PageHeader
        title="Voice assistant"
        description="Talk to your apps and the web. Choose how it sounds and listens, and what it can use. It answers with the same model as chat."
        actions={
          talk && (
            <ExternalButton variant="primary" icon={Mic} href={talk.url}>
              Open Talk
            </ExternalButton>
          )
        }
      />
      <PageHelp>
        <p>The voice assistant lets you talk to your apps and the web. It answers with the same model as chat.</p>
        <p>
          Choices about its voice and hearing apply to the next call. Speech models are shared with every app that uses
          speech.
        </p>
        <p>
          Each app switch decides whether the assistant may use that app; it acts with the access of whoever is talking.
        </p>
      </PageHelp>
      {page.data && !page.data.installed && (
        <Callout
          tone="info"
          title="LiveKit isn’t installed"
          action={<LinkButton to={`/apps/${VOICE_APP}`}>View LiveKit</LinkButton>}
        >
          The voice assistant runs in LiveKit. You can choose its settings now; they apply once it is installed.
        </Callout>
      )}
      {isAdmin ? (
        <>
          <VoiceSoundCard api={page} ai={ai} status={status} />
          <VoiceAppsCard page={page} />
          <VoiceKeyCard />
          {/* Most households never need these: how it listens and takes turns, and call reports. */}
          <Collapsible title="Advanced: listening, turn timing and call reports">
            <VoiceConversationCard api={page} />
            <VoiceTimingCard api={page} />
            <VoiceReportsCard api={page} />
          </Collapsible>
        </>
      ) : (
        <>
          {status && (
            <Summary tone={status.tone} picture={status.action}>
              {status.text}
            </Summary>
          )}
          <VoiceModelCard api={ai} />
          <VoiceKeyCard />
          <AdminChoices
            items={[
              { label: 'Voice', value: page.data ? page.data.settings.voice || 'Speaches default' : '—' },
              {
                label: 'Web search',
                value: page.data ? (page.data.settings.search && page.data.search_installed ? 'On' : 'Off') : '—',
              },
              {
                label: 'Talking over it',
                value: page.data ? (page.data.settings.interruptions ? 'Stops it' : 'Ignored') : '—',
              },
            ]}
          />
        </>
      )}
    </>
  );
}
