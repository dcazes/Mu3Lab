import { ChevronDown, Copy, Settings2, Ungroup } from 'lucide-react';
import { type KeyboardEvent, type PointerEvent, useLayoutEffect, useRef } from 'react';
import type { HomeWidget } from '../../../api';
import { Menu } from '../../../components/Menu';
import { type Board, groupTitle, isCollapsed } from './useBoard';
import { Grip, PhoneFlag } from './WidgetCard';

const colourOf = (widget: HomeWidget) => String((widget.settings as { colour?: string }).colour || '') || undefined;

/**
 * A group's title bar, the same on the grid and on a phone: fold it outside edit mode; rename it,
 * open its settings, copy it or ungroup it while arranging.
 */
export function GroupHead({
  widget,
  board,
  onConfigure,
  onKeys,
  onGrip,
  stacked,
}: {
  widget: HomeWidget;
  board: Board;
  onConfigure: (id: string) => void;
  onKeys: (widget: HomeWidget) => (event: KeyboardEvent) => void;
  onGrip?: (event: PointerEvent<HTMLElement>) => void;
  stacked: boolean;
}) {
  const { editing } = board;
  const title = groupTitle(widget);
  const collapsed = isCollapsed(widget) && !editing;
  const count = widget.children?.length ?? 0;
  return (
    <header className={stacked ? 'board-stack-group-head' : 'widget-head'}>
      {editing && (
        <Grip
          title={title}
          hint="Drag the title bar to move the group and everything in it. Arrow keys move it."
          onKeyDown={onKeys(widget)}
          onPointerDown={onGrip}
        />
      )}
      {!editing && (
        <button
          type="button"
          className="widget-tool widget-group-fold"
          aria-expanded={!collapsed}
          aria-label={collapsed ? `Show ${title}` : `Fold ${title}`}
          title={collapsed ? 'Show the widgets in this group' : 'Fold this group to its title'}
          onClick={() => board.setSetting(widget.id, { collapsed: !collapsed })}
        >
          <ChevronDown />
        </button>
      )}
      {editing ? (
        // Renamed right here: the field is only as wide as the name, so the rest of the bar still moves the group.
        <input
          className="widget-group-title"
          aria-label="Group name"
          maxLength={40}
          value={String((widget.settings as { title?: string }).title ?? '')}
          placeholder="Group"
          size={stacked ? undefined : Math.max(4, title.length + 1)}
          onChange={(event) => board.update(widget.id, { settings: { ...widget.settings, title: event.target.value } })}
          onKeyDown={(event) => {
            if (event.key === 'Enter') event.currentTarget.blur();
          }}
        />
      ) : (
        <h3>{title}</h3>
      )}
      {collapsed && count > 0 && (
        <span className="widget-group-count muted">
          {count} widget{count === 1 ? '' : 's'}
        </span>
      )}
      {editing && widget.hide_on_phone && <PhoneFlag />}
      <Menu
        items={[
          { label: 'Settings', icon: Settings2, onSelect: () => onConfigure(widget.id) },
          { label: 'Duplicate', icon: Copy, onSelect: () => board.duplicate(widget.id) },
          {
            label: 'Remove the group',
            icon: Ungroup,
            detail: 'its widgets stay',
            divider: true,
            onSelect: () => board.remove(widget.id),
          },
        ]}
        label={`${title} actions`}
        compact
      />
    </header>
  );
}

/**
 * A group's card: its title bar (which moves it in edit mode) over a grid of its own, which gridstack
 * draws in the same cell (``subGridOpts`` in GridBoard's ``nodesOf``). The card is kept first in the
 * cell, so the title bar, not a widget inside, is the group's handle.
 */
export function GroupCard({
  widget,
  board,
  current,
  onConfigure,
  onKeys,
}: {
  widget: HomeWidget;
  board: Board;
  current: boolean;
  onConfigure: (id: string) => void;
  onKeys: (widget: HomeWidget) => (event: KeyboardEvent) => void;
}) {
  const card = useRef<HTMLElement>(null);
  const { editing } = board;
  useLayoutEffect(() => {
    const element = card.current;
    const cell = element?.parentElement;
    if (element && cell && cell.firstElementChild !== element) cell.prepend(element);
  });
  const empty = !widget.children?.length;
  // Folded outside edit mode only: while arranging, every group is open, as it really is.
  const collapsed = isCollapsed(widget) && !editing;
  const classes = [
    'widget',
    'widget-group',
    editing && 'is-editing',
    current && 'is-current',
    collapsed && 'is-collapsed',
  ]
    .filter(Boolean)
    .join(' ');
  return (
    <article
      ref={card}
      className={classes}
      data-widget-id={widget.id}
      data-colour={colourOf(widget)}
      aria-label={groupTitle(widget)}
    >
      <GroupHead widget={widget} board={board} onConfigure={onConfigure} onKeys={onKeys} stacked={false} />
      {empty && !collapsed && (
        <p className="muted widget-group-empty">
          {editing ? 'Drag widgets here by their title bar.' : 'Nothing in this group yet.'}
        </p>
      )}
    </article>
  );
}
