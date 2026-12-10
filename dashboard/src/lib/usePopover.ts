import { type RefObject, useEffect, useLayoutEffect, useRef } from 'react';

/**
 * A menu or pop-over inside ``root``, marked ``data-popover``, opened by the button in ``root`` that
 * has ``aria-expanded``. Opening moves focus into it (a menu's first item); a click outside closes it;
 * Escape, and Tab out of a menu, close it and give focus back to the button.
 */
export function usePopover(open: boolean, close: () => void, root: RefObject<HTMLElement>) {
  const latest = useRef(close);
  useLayoutEffect(() => {
    latest.current = close;
  });
  useEffect(() => {
    if (!open) return;
    const trigger = root.current?.querySelector<HTMLElement>('[aria-expanded]');
    const popover = root.current?.querySelector<HTMLElement>('[data-popover]');
    (popover?.querySelector<HTMLElement>('[role^="menuitem"]:not(:disabled)') ?? popover)?.focus();
    const down = (event: MouseEvent) => {
      if (!root.current?.contains(event.target as Node)) latest.current();
    };
    const key = (event: KeyboardEvent) => {
      const inMenu = event.key === 'Tab' && popover?.getAttribute('role') === 'menu';
      if (event.key !== 'Escape' && !(inMenu && popover.contains(document.activeElement))) return;
      // Escape also closes a dialog the menu sits in; only the menu should go.
      if (event.key === 'Escape') event.preventDefault();
      if (root.current?.contains(document.activeElement)) trigger?.focus();
      latest.current();
    };
    document.addEventListener('mousedown', down);
    document.addEventListener('keydown', key);
    return () => {
      document.removeEventListener('mousedown', down);
      document.removeEventListener('keydown', key);
    };
  }, [open, root]);
}
