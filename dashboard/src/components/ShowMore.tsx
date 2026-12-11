import { ChevronDown, ChevronUp } from 'lucide-react';
import { type ReactNode, useState } from 'react';

/**
 * The fold for a long list: what is running or needs you stays above it, the rest is behind
 * "N more". It is a row, so it sits as the last child of a ``.rows`` list.
 */
export function ShowMore({
  count,
  label,
  detail,
  icons,
  children,
}: {
  /** How many are folded away; nothing renders at zero. */
  count: number;
  /** In place of "N more", such as "26 apps are stopped". */
  label?: string;
  /** A line under the label while folded. */
  detail?: ReactNode;
  /** A small strip of what is inside, at the right, while folded. */
  icons?: ReactNode;
  /** The folded rows. */
  children: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  if (count <= 0) return null;
  return (
    <>
      {open && children}
      <button type="button" className="row row-more" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? <ChevronUp aria-hidden="true" /> : <ChevronDown aria-hidden="true" />}
        <span className="row-more-text">
          {open ? 'Show fewer' : (label ?? `${count} more`)}
          {!open && detail && <small>{detail}</small>}
        </span>
        {!open && icons && (
          <span className="row-more-icons" aria-hidden="true">
            {icons}
          </span>
        )}
      </button>
    </>
  );
}
