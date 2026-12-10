import { CircleHelp } from 'lucide-react';
import type { ReactNode } from 'react';

/**
 * "How this works": a few sentences on what a page controls and what changes when you change it, folded
 * until asked for. Each page writes its own; there is no separate manual to keep in step.
 */
export function PageHelp({ children }: { children: ReactNode }) {
  return (
    <details className="page-help">
      <summary>
        <CircleHelp aria-hidden="true" />
        How this works
      </summary>
      <div className="page-help-body">{children}</div>
    </details>
  );
}
