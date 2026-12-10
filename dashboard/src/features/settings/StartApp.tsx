import { Play } from 'lucide-react';
import { Button, LinkButton } from '../../components/Button';
import { useDashboard } from '../../state/dashboard';
import { can, useLifecycle } from '../apps/lifecycle';

/** The same Start the Apps page uses for one app; without permission or the app, a link to its page instead. */
export function StartApp({ id, label = 'Start it' }: { id: string; label?: string }) {
  const { data } = useDashboard();
  const lifecycle = useLifecycle();
  const service = data.services.services.find((item) => item.id === id);
  if (!service || !can(service, 'start'))
    return (
      <LinkButton size="sm" to={`/apps/${id}`}>
        {service ? 'Open its page' : label}
      </LinkButton>
    );
  return (
    <Button size="sm" icon={Play} onClick={() => void lifecycle('start', [service])}>
      {label}
    </Button>
  );
}
