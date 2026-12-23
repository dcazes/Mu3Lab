import { ChevronDown, ChevronRight, ChevronUp, X } from 'lucide-react';
import { useState } from 'react';
import { LinkButton } from '../../components/Button';
import { Dot } from '../../components/Status';
import { jobQueue, JobQueueNotice } from '../apps/JobQueue';
import { useHomeNotices } from './warnings';

/**
 * Everything waiting on the person, in one card: what it is, why, and a button to the place that
 * fixes it. Settings shows the ones its own pages fix (``settings``); Home shows them all, with the
 * apps at work below. Nothing to do draws nothing. ``folds``: two or more become one line that opens,
 * so the widgets under it stay near the top (Home).
 */
export function NeedsYou({ settings = false, folds = false }: { settings?: boolean; folds?: boolean }) {
  const { notices: all, working, dismiss } = useHomeNotices();
  const notices = settings ? all.filter((notice) => notice.to.startsWith('/settings/')) : all;
  const queue = jobQueue(working);
  // The Fold Rule: the first two lead, the rest wait behind "N more" so the page stays in view.
  const [open, setOpen] = useState(false);
  const lead = folds ? 1 : 2;
  const line = folds && notices.length > 1;
  const folded = open ? 0 : Math.max(0, notices.length - lead);
  const busy = !settings && (queue.now.length > 0 || queue.waiting.length > 0);
  if (!notices.length && !busy) return null;
  return (
    <section className="needs-you" aria-label="Needs you">
      {line && (
        <button type="button" className="needs-you-line" aria-expanded={open} onClick={() => setOpen(!open)}>
          <Dot tone={notices.some((notice) => notice.tone === 'red') ? 'red' : notices[0].tone} />
          <b>{notices.length} things need you</b>
          <span className="needs-you-titles">{!open && notices.map((notice) => notice.title).join(' · ')}</span>
          {open ? <ChevronUp aria-hidden="true" /> : <ChevronDown aria-hidden="true" />}
        </button>
      )}
      {notices.length > 0 && (!line || open) && (
        <ul className="needs-you-list">
          {notices.slice(0, notices.length - folded).map(({ key, warnings, tone, title, detail, action, more, to }) => (
            <li key={key}>
              <Dot tone={tone} />
              <span className="needs-you-text">
                <b>{title}</b>
                {detail && <small>{detail}</small>}
              </span>
              <LinkButton size="sm" to={to} aria-label={`${action}: ${title}`}>
                {action}
                {more > 0 && ` (+${more} more)`}
              </LinkButton>
              {/* On a phone the button covers the whole row, and this stands in for its words. */}
              <ChevronRight className="needs-you-go" aria-hidden="true" />
              {warnings.length > 0 && (
                <button
                  type="button"
                  className="btn btn-ghost btn-sm btn-icon"
                  aria-label={`Hide “${title}” until it changes`}
                  title="Hide until it changes"
                  onClick={() => dismiss(warnings)}
                >
                  <X />
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {!line && notices.length > 2 && (
        <button type="button" className="needs-you-more" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? <ChevronUp aria-hidden="true" /> : <ChevronDown aria-hidden="true" />}
          {open ? 'Show fewer' : `${folded} more ${folded === 1 ? 'needs' : 'need'} you`}
        </button>
      )}
      {!settings && <JobQueueNotice services={working} />}
    </section>
  );
}
