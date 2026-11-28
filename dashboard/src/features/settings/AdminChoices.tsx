import type { ReactNode } from 'react';
import { Card, Facts } from '../../components/Layout';

/**
 * For someone who is not an administrator: what an administrator chose for the household, in one
 * short list, instead of settings they cannot change.
 */
export function AdminChoices({ items }: { items: { label: string; value: ReactNode }[] }) {
  return (
    <Card title="Chosen by your administrator" description="Ask an administrator to change any of these.">
      <Facts items={items} />
    </Card>
  );
}
