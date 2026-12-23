import { type LucideIcon, MoreHorizontal } from 'lucide-react';
import { type CSSProperties, type ReactNode, type RefObject, useId, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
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

/** A few short choices side by side at the top of a menu, one in use (a widget's size). */
export interface MenuChoice {
  label: string;
  options: { label: string; checked: boolean; onSelect: () => void }[];
}

export function Menu({
  items,
  choice,
  label = 'More actions',
  compact = false,
  trigger,
}: {
  items: MenuItem[];
  choice?: MenuChoice;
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
  const place = useMenuPlace(open, root);
  if (!items.length && !choice) return null;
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
      {open &&
        createPortal(
          <>
            {place.sheet && <div className="menu-scrim" aria-hidden="true" />}
            <div
              className={`menu-list${place.sheet ? ' is-sheet' : ''}`}
              role="menu"
              id={id}
              data-popover
              style={place.style}
              onKeyDown={rovingKeys}
            >
              {choice && (
                <div className="menu-choice" role="group" aria-label={choice.label}>
                  {choice.options.map((option) => (
                    <button
                      key={option.label}
                      type="button"
                      role="menuitemradio"
                      aria-checked={option.checked}
                      tabIndex={-1}
                      onClick={() => {
                        setOpen(false);
                        root.current?.querySelector<HTMLElement>('[aria-expanded]')?.focus();
                        option.onSelect();
                      }}
                    >
                      {option.label}
                    </button>
                  ))}
                </div>
              )}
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
          </>,
          document.body,
        )}
    </div>
  );
}

const EDGE = 8;

/**
 * Where an open menu goes. It is drawn over the page, so no scrolling strip or card clips it. On a
 * phone it is a sheet along the bottom, within reach of a thumb; elsewhere it hangs from its button,
 * flipped and nudged so it stays on screen.
 */
function useMenuPlace(open: boolean, root: RefObject<HTMLDivElement>) {
  const [place, setPlace] = useState<{ sheet: boolean; style: CSSProperties }>({
    sheet: false,
    style: { visibility: 'hidden' },
  });
  useLayoutEffect(() => {
    if (!open) return;
    const measure = () => {
      const button = root.current?.querySelector('[aria-expanded]')?.getBoundingClientRect();
      const list = document.getElementById(
        root.current?.querySelector('[aria-controls]')?.getAttribute('aria-controls') ?? '',
      );
      if (!button || !list) return;
      if (window.matchMedia('(max-width: 640px)').matches) {
        setPlace({ sheet: true, style: {} });
        return;
      }
      const { width, height } = list.getBoundingClientRect();
      const across = document.documentElement.clientWidth;
      const down = window.innerHeight;
      // Lined up with the button's right edge, as before; its left edge when that would run off.
      let left = button.right - width;
      if (left < EDGE) left = button.left;
      left = Math.max(EDGE, Math.min(left, across - EDGE - width));
      const below = button.bottom + 4;
      const above = button.top - 4 - height;
      const top = below + height > down - EDGE && above >= EDGE ? above : below;
      setPlace({ sheet: false, style: { top, left, maxHeight: down - top - EDGE } });
    };
    measure();
    window.addEventListener('resize', measure);
    window.addEventListener('scroll', measure, true);
    return () => {
      window.removeEventListener('resize', measure);
      window.removeEventListener('scroll', measure, true);
      setPlace({ sheet: false, style: { visibility: 'hidden' } });
    };
  }, [open, root]);
  return place;
}
