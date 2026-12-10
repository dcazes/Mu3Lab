import { type AiModels, type ChatApps, type ProviderMetadataResponse } from '../../api';
import { Collapsible, PageHeader } from '../../components/Layout';
import { useApi } from '../../lib/useApi';
import { JOB_POLL_MS } from '../../lib/jobs';
import { useIsAdmin } from '../../state/dashboard';
import { AdminChoices } from './AdminChoices';
import { AiModelsCard, whereChatRuns } from './AiModelsCard';
import { ChatAppCard } from './ChatAppCard';
import { ComputeCard } from './ComputeCard';

/** Settings > AI: where answers come from. The outside providers' keys are on AI providers. */
export function AiSettings() {
  const isAdmin = useIsAdmin();
  // Followed while a settings change runs, so the card unlocks when it ends.
  const models = useApi<AiModels>('/api/v1/ai/models', {
    interval: (data) => (data?.active_job_id ? JOB_POLL_MS : 0),
  });
  if (!isAdmin) return <AiChoices models={models.data} />;
  return (
    <>
      <PageHeader
        title="Where answers come from"
        description="Choose whether chat answers on this server, through outside providers, or both."
      />
      <AiModelsCard models={models} />
      {/* Set once and rarely changed, so they wait behind one line. */}
      <Collapsible title="Chat app and AI acceleration">
        <ChatAppCard readOnly={false} />
        <ComputeCard />
      </Collapsible>
    </>
  );
}

/** Settings > AI for someone who is not an administrator: what chat runs on, in a few lines. */
function AiChoices({ models }: { models: AiModels | null }) {
  const chat = useApi<ChatApps>('/api/v1/chat/apps');
  const providers = useApi<ProviderMetadataResponse>('/api/v1/providers');
  const app = chat.data?.apps?.find((item) => item.selected);
  const list = providers.data?.providers ?? [];
  return (
    <>
      <PageHeader title="Where answers come from" description="Where chat and the voice assistant get their answers." />
      <AdminChoices
        items={[
          { label: 'Where AI runs', value: models ? whereChatRuns(models) : '—' },
          {
            label: 'Outside providers',
            value: list.length ? list.map((item) => item.name).join(', ') : 'None',
          },
          { label: 'Chat app', value: app?.name ?? '—' },
        ]}
      />
    </>
  );
}
