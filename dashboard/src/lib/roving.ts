import type { KeyboardEvent } from 'react';

const STEPS: Record<string, number> = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 };

/**
 * ``onKeyDown`` for a radio group or a menu: arrows, Home and End move between its choices. Arriving
 * on a radio also chooses it, as a radio group does; a menu item waits for Enter.
 */
export function rovingKeys(event: KeyboardEvent<HTMLElement>) {
  const items = [...event.currentTarget.querySelectorAll<HTMLElement>('[role="radio"], [role^="menuitem"]')].filter(
    (item) => !item.hasAttribute('disabled'),
  );
  const at = items.indexOf(document.activeElement as HTMLElement);
  const next =
    event.key === 'Home'
      ? 0
      : event.key === 'End'
        ? items.length - 1
        : event.key in STEPS
          ? (at + STEPS[event.key] + items.length) % items.length
          : -1;
  const item = items[next];
  if (!item) return;
  event.preventDefault();
  item.focus();
  if (item.getAttribute('role') === 'radio') item.click();
}
