import { type LucideIcon, MoreHorizontal } from 'lucide-react';
import { type ReactNode, useEffect, useId, useRef, useState } from 'react';

export interface MenuItem {
  label: string;
  icon?: LucideIcon;
  onSelect: () => void;
  danger?: boolean;
  disabled?: boolean;
  /** Muted text after the label, such as a state. */
  detail?: string;
  /** A line above this item. */
  divider?: boolean;
}

export function Menu({
  items,
  label = 'More actions',
  compact = false,
  trigger,
}: {
  items: MenuItem[];
  label?: string;
  /** A small icon button, for tight places such as a widget's title bar. */
  compact?: boolean;
  /** Replaces the three dots: a button's class, title and contents. */
  trigger?: { className: string; title?: string; children: ReactNode };
}) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const id = useId();
  useEffect(() => {
    if (!open) return;
    const close = (event: MouseEvent | KeyboardEvent) => {
      if (event instanceof KeyboardEvent ? event.key === 'Escape' : !root.current?.contains(event.target as Node))
        setOpen(false);
    };
    document.addEventListener('mousedown', close);
    document.addEventListener('keydown', close);
    return () => {
      document.removeEventListener('mousedown', close);
      document.removeEventListener('keydown', close);
    };
  }, [open]);
  if (!items.length) return null;
  return (
    <div className="menu" ref={root}>
      <button
        type="button"
        className={trigger?.className ?? (compact ? 'widget-tool' : 'btn btn-secondary btn-md btn-icon')}
        title={trigger?.title}
        aria-label={label}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen((value) => !value)}
      >
        {trigger?.children ?? <MoreHorizontal />}
      </button>
      {open && (
        <div className="menu-list" role="menu" id={id}>
          {items.map(({ label: itemLabel, icon: Icon, onSelect, danger, disabled, detail, divider }) => (
            <button
              key={itemLabel}
              type="button"
              role="menuitem"
              className={`${danger ? 'danger' : ''}${divider ? ' menu-divider' : ''}`.trim()}
              disabled={disabled}
              onClick={() => {
                setOpen(false);
                onSelect();
              }}
            >
              {Icon && <Icon />}
              {itemLabel}
              {detail && <small className="menu-detail">{detail}</small>}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
