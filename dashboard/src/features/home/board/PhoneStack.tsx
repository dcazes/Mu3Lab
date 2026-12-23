import { type KeyboardEvent, type PointerEvent, useRef, useState } from 'react';
import type { HomeWidget } from '../../../api';
import { useSpacing } from './cards';
import { GroupHead } from './GroupCard';
import { halfOnPhone } from './sizes';
import { type Board, isCollapsed, isGroup, phoneOrder } from './useBoard';
import { WidgetCard } from './WidgetCard';

const colourOf = (widget: HomeWidget) => String((widget.settings as { colour?: string }).colour || '') || undefined;

/**
 * Which widgets are half as wide: two small ones share a row. One without a partner takes the whole
 * width, unless the person chose half for it.
 */
export function halves(widgets: readonly HomeWidget[], columns: number): Set<string> {
  const small = (widget?: HomeWidget) =>
    Boolean(widget && !isGroup(widget) && widget.kind !== 'computer' && halfOnPhone(widget, columns));
  const found = new Set<string>();
  for (let index = 0; index < widgets.length; index += 1) {
    if (!small(widgets[index])) continue;
    if (small(widgets[index + 1])) {
      found.add(widgets[index].id).add(widgets[index + 1].id);
      index += 1;
    } else if (widgets[index].phone_half) found.add(widgets[index].id);
  }
  return found;
}

/** The order with one widget taken to where another is. */
function moved(ids: readonly string[], id: string, over: string) {
  const from = ids.indexOf(id);
  const to = ids.indexOf(over);
  if (from < 0 || to < 0 || from === to) return ids;
  const next = [...ids];
  next.splice(from, 1);
  next.splice(to, 0, id);
  return next;
}

/**
 * The board on a phone: one column in the phone's own order, small widgets side by side, a group as
 * its title over its widgets. While arranging, a widget is dragged by its handle, or moved with the
 * arrow keys; the computer's arrangement stays as it is.
 */
export function PhoneStack({
  board,
  widgets,
  group,
  picked,
  onConfigure,
}: {
  board: Board;
  widgets: readonly HomeWidget[];
  /** The group these widgets are in, when they are a group's. */
  group?: string;
  picked?: string;
  onConfigure: (id: string) => void;
}) {
  const { editing, orderOnPhone } = board;
  const { gap } = useSpacing();
  const list = useRef<HTMLDivElement>(null);
  const shown = phoneOrder(widgets.filter((widget) => editing || !widget.hide_on_phone));
  // The order while a finger is moving a widget; saved as one step when it lets go.
  const [drag, setDrag] = useState<{ id: string; ids: readonly string[] } | null>(null);
  const ids = drag?.ids ?? shown.map((widget) => widget.id);
  const byId = new Map(shown.map((widget) => [widget.id, widget]));
  const ordered = ids.flatMap((id) => byId.get(id) ?? []);
  const side = halves(ordered, board.columns);

  const onGrip = (id: string) => (event: PointerEvent<HTMLElement>) => {
    if (event.button !== 0) return;
    event.preventDefault();
    const { pointerId } = event;
    let order: readonly string[] = ids;
    setDrag({ id, ids: order });
    const move = (at: globalThis.PointerEvent) => {
      if (at.pointerId !== pointerId) return;
      // Near the top or bottom of the window, the page follows the finger.
      if (at.clientY < 90) window.scrollBy(0, -12);
      else if (at.clientY > window.innerHeight - 110) window.scrollBy(0, 12);
      const over = [...(list.current?.children ?? [])].find((child) => {
        const box = child.getBoundingClientRect();
        return (
          at.clientX >= box.left - gap / 2 &&
          at.clientX <= box.right + gap / 2 &&
          at.clientY >= box.top &&
          at.clientY <= box.bottom
        );
      }) as HTMLElement | undefined;
      const target = over?.dataset.phoneItem;
      if (!target || target === id) return;
      order = moved(order, id, target);
      setDrag({ id, ids: order });
    };
    const stop = (at: globalThis.PointerEvent) => {
      if (at.pointerId !== pointerId) return;
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', stop);
      window.removeEventListener('pointercancel', stop);
      setDrag(null);
      if (order !== ids) orderOnPhone(order, group);
    };
    // On the window: the card (and the handle in it) moves in the page as the order changes, and an
    // element that moves loses the pointer it had captured.
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', stop);
    window.addEventListener('pointercancel', stop);
  };
  const onKeys = (widget: HomeWidget) => (event: KeyboardEvent) => {
    const step = { ArrowUp: -1, ArrowLeft: -1, ArrowDown: 1, ArrowRight: 1 }[event.key];
    const over = step ? ids[ids.indexOf(widget.id) + step] : undefined;
    if (!step) return;
    event.preventDefault();
    if (over) orderOnPhone(moved(ids, widget.id, over), group);
  };

  return (
    <div className="board-stack" ref={list}>
      {ordered.map((widget) => (
        <div
          key={widget.id}
          data-phone-item={widget.id}
          className={`board-stack-item${side.has(widget.id) ? ' is-half' : ''}${drag?.id === widget.id ? ' is-dragged' : ''}`}
        >
          {isGroup(widget) ? (
            <section
              className={`board-stack-group${isCollapsed(widget) && !editing ? ' is-collapsed' : ''}`}
              data-colour={colourOf(widget)}
            >
              <GroupHead
                widget={widget}
                board={board}
                onConfigure={onConfigure}
                onKeys={onKeys}
                onGrip={onGrip(widget.id)}
                stacked
              />
              {!(isCollapsed(widget) && !editing) && (
                <PhoneStack
                  board={board}
                  widgets={widget.children ?? []}
                  group={widget.id}
                  picked={picked}
                  onConfigure={onConfigure}
                />
              )}
            </section>
          ) : (
            <WidgetCard
              widget={widget}
              board={board}
              current={widget.id === picked}
              stacked
              half={side.has(widget.id)}
              onConfigure={onConfigure}
              onKeys={onKeys}
              onGrip={onGrip(widget.id)}
            />
          )}
        </div>
      ))}
    </div>
  );
}
