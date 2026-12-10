import { type LucideIcon, MoreHorizontal } from 'lucide-react';
import { type ReactNode, useId, useRef, useState } from 'react';
import { rovingKeys } from '../lib/roving';
import { usePopover } from '../lib/usePopover';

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
  /** For a choice among items: whether this one is in use. */
  checked?: boolean;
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
  usePopover(open, () => setOpen(false), root);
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
        <div className="menu-list" role="menu" id={id} data-popover onKeyDown={rovingKeys}>
          {items.map(({ label: itemLabel, icon: Icon, onSelect, danger, disabled, detail, divider, checked }) => (
            <button
              key={itemLabel}
              type="button"
              role={checked === undefined ? 'menuitem' : 'menuitemradio'}
              aria-checked={checked}
              tabIndex={-1}
              className={`${danger ? 'danger' : ''}${divider ? ' menu-divider' : ''}`.trim()}
              disabled={disabled}
              onClick={() => {
                setOpen(false);
                // Focus returns to the button first, so a dialog this opens can give it back.
                root.current?.querySelector<HTMLElement>('[aria-expanded]')?.focus();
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
