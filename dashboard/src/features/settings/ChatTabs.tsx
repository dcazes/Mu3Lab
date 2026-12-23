import { Tabs } from '../../components/Layout';
import { useIsAdmin } from '../../state/dashboard';

/** Chat & AI in three tabs, each with its own address: where answers come from, the outside providers, and the apps chat can use. */
export function ChatTabs() {
  const admin = useIsAdmin();
  return (
    <Tabs
      label="Chat & AI"
      items={[
        { label: 'Answers', to: '/settings/ai' },
        ...(admin ? [{ label: 'Providers', to: '/settings/ai-providers' }] : []),
        { label: 'Apps in chat', to: '/settings/integrations' },
      ]}
    />
  );
}
