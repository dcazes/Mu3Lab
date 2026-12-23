import { ChevronDown, ChevronRight } from 'lucide-react';
import { type ReactNode, useId, useState } from 'react';
import { Link } from '../lib/router';
import type { Tone } from '../lib/services';
import { Dot } from './Status';

/** A card of rows under a quiet heading: how every Settings page lists what it controls. */
export function RowGroup({ title, note, children }: { title?: ReactNode; note?: ReactNode; children: ReactNode }) {
  const id = useId();
  return (
    <section className="row-group" aria-labelledby={title ? id : undefined}>
      {title && <h2 id={id}>{title}</h2>}
      <div className="card card-flush">
        <div className="rows">{children}</div>
      </div>
      {note && <p className="row-group-note">{note}</p>}
    </section>
  );
}

/**
 * One setting: its name on the left, how it is now on the right. A row with children opens them in
 * place; one with ``to`` leads to a page; ``action`` is a button or switch of its own.
 */
export function SettingRow({
  icon,
  label,
  hint,
  value,
  tone,
  to,
  action,
  children,
  open: held,
  onToggle,
}: {
  icon?: ReactNode;
  label: ReactNode;
  hint?: ReactNode;
  value?: ReactNode;
  tone?: Tone;
  to?: string;
  action?: ReactNode;
  children?: ReactNode;
  /** Set by the page when it opens the row itself; otherwise the row keeps its own state. */
  open?: boolean;
  onToggle?: () => void;
}) {
  const [own, setOwn] = useState(false);
  const panel = useId();
  const open = held ?? own;
  const body = (
    <>
      {icon}
      <span className="row-text">
        <b>{label}</b>
        {hint && <small>{hint}</small>}
      </span>
      {(value !== undefined || tone) && (
        <span className="setting-value">
          {tone && <Dot tone={tone} />}
          {value}
        </span>
      )}
      {action && <span className="setting-action">{action}</span>}
    </>
  );
  if (to)
    return (
      <Link to={to} className="row setting-row is-link">
        {body}
        <ChevronRight className="setting-chevron" aria-hidden="true" />
      </Link>
    );
  if (!children) return <div className="row setting-row">{body}</div>;
  return (
    <div className="setting-fold">
      <button
        type="button"
        className="row setting-row is-link"
        aria-expanded={open}
        aria-controls={open ? panel : undefined}
        onClick={onToggle ?? (() => setOwn(!own))}
      >
        {body}
        <ChevronDown className="setting-chevron" aria-hidden="true" />
      </button>
      {open && (
        <div className="setting-panel" id={panel}>
          {children}
        </div>
      )}
    </div>
  );
}
