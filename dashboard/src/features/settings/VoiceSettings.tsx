import { Mic } from 'lucide-react';
import type { AiModels, Service, VoicePage } from '../../api';
import { ExternalButton, LinkButton } from '../../components/Button';
import { Callout, Collapsible, PageHeader } from '../../components/Layout';
import { Dot } from '../../components/Status';
import { JOB_POLL_MS } from '../../lib/jobs';
import { launchTarget, stateTone, statusText } from '../../lib/services';
import { useApi } from '../../lib/useApi';
import { useDashboard, useIsAdmin } from '../../state/dashboard';
import { AdminChoices } from './AdminChoices';
import { VoiceAppsCard } from './VoiceAppsCard';
import { VoiceConversationCard } from './VoiceConversationCard';
import { VoiceKeyCard } from './VoiceKeyCard';
import { voiceSourceLabel, VoiceModelCard } from './VoiceModelCard';
import { VoiceReportsCard } from './VoiceReportsCard';
import { VoiceSoundCard } from './VoiceSoundCard';
import { VoiceTimingCard } from './VoiceTimingCard';

const VOICE_APP = 'livekit';

/** One line saying how the voice assistant stands now: running, where answers come from, its voice. */
function VoiceStatus({ app, ai, page }: { app?: Service; ai: AiModels | null; page: VoicePage | null }) {
  if (!app || !ai || !page) return null;
  const tone = stateTone(app.display_state);
  const voice = page.voices.find((item) => item.id === (page.settings.voice || page.speech.default_voice));
  const parts = [
    voiceSourceLabel(ai),
    voice ? `Voice ${voice.name}` : '',
    page.settings.search && page.search_installed ? 'Web search on' : '',
  ];
  return (
    <p className="status-line">
      <Dot tone={tone} />
      <strong>{statusText(app)}</strong>
      {parts.filter(Boolean).map((part) => (
        <span key={part}>· {part}</span>
      ))}
    </p>
  );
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
      <VoiceStatus app={app} ai={ai.data} page={page.data} />
      {page.data && !page.data.installed && (
        <Callout
          tone="info"
          title="LiveKit isn’t installed"
          action={<LinkButton to={`/apps/${VOICE_APP}`}>View LiveKit</LinkButton>}
        >
          The voice assistant runs in LiveKit. You can choose its settings now; they apply once it is installed.
        </Callout>
      )}
      <VoiceModelCard api={ai} />
      {isAdmin ? (
        <>
          <VoiceSoundCard api={page} />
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
