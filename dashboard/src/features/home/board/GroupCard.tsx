import { ChevronDown, Copy, Ungroup } from 'lucide-react';
import { type KeyboardEvent, useLayoutEffect, useRef } from 'react';
import type { HomeWidget } from '../../../api';
import { Menu } from '../../../components/Menu';
import { type Board, groupTitle, isCollapsed } from './useBoard';
import { Grip, PhoneFlag, SettingsGear, WidgetCard } from './WidgetCard';

const colourOf = (widget: HomeWidget) => String((widget.settings as { colour?: string }).colour || '') || undefined;

/**
 * A group's title bar, the same on the grid and on a phone: fold it outside edit mode; rename it,
 * open its settings, copy it or ungroup it while arranging.
 */
function GroupHead({
  widget,
  board,
  current,
  onPick,
  onKeys,
  stacked,
}: {
  widget: HomeWidget;
  board: Board;
  current: boolean;
  onPick: (id: string) => void;
  onKeys?: (widget: HomeWidget) => (event: KeyboardEvent) => void;
  stacked: boolean;
}) {
  const { editing } = board;
  const title = groupTitle(widget);
  const collapsed = isCollapsed(widget) && !editing;
  const count = widget.children?.length ?? 0;
  return (
    <header className={stacked ? 'board-stack-group-head' : 'widget-head'}>
      {editing && onKeys && (
        <Grip
          title={title}
          hint="Drag the title bar to move the group and everything in it. Arrow keys move it."
          onKeyDown={onKeys(widget)}
        />
      )}
      {!editing && (
        <button
          type="button"
          className="widget-tool widget-group-fold"
          aria-expanded={!collapsed}
          aria-label={collapsed ? `Show ${title}` : `Fold ${title}`}
          title={collapsed ? 'Show the widgets in this group' : 'Fold this group to its title'}
          onClick={() => void board.setSetting(widget.id, { collapsed: !collapsed })}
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
      {editing && <SettingsGear widget={widget} title={title} current={current} onPick={onPick} />}
      {editing && !stacked && (
        <Menu
          items={[{ label: 'Duplicate', icon: Copy, onSelect: () => board.duplicate(widget.id) }]}
          label={`${title} actions`}
          compact
        />
      )}
      {editing && !stacked && (
        <button
          type="button"
          className="widget-tool"
          aria-label={`Ungroup ${title}`}
          title="Remove the group; its widgets stay on the board"
          onClick={() => board.remove(widget.id)}
        >
          <Ungroup />
        </button>
      )}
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
  onPick,
  onKeys,
}: {
  widget: HomeWidget;
  board: Board;
  current: boolean;
  onPick: (id: string) => void;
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
      <GroupHead widget={widget} board={board} current={current} onPick={onPick} onKeys={onKeys} stacked={false} />
      {empty && !collapsed && (
        <p className="muted widget-group-empty">
          {editing ? 'Drag widgets here by their title bar.' : 'Nothing in this group yet.'}
        </p>
      )}
    </article>
  );
}

/** A group on a phone: its title, then its widgets one under another. */
export function GroupStack({
  widget,
  board,
  picked,
  onPick,
  onConfigure,
  onKeys,
}: {
  widget: HomeWidget;
  board: Board;
  picked?: string;
  onPick: (id: string) => void;
  onConfigure: (id: string) => void;
  onKeys: (widget: HomeWidget) => (event: KeyboardEvent) => void;
}) {
  const collapsed = isCollapsed(widget) && !board.editing;
  const children = collapsed
    ? []
    : [...(widget.children ?? [])]
        .filter((child) => board.editing || !child.hide_on_phone)
        .sort((a, b) => a.y - b.y || a.x - b.x);
  return (
    <section
      className={`board-stack-group${collapsed ? ' is-collapsed' : ''}`}
      data-colour={colourOf(widget)}
      aria-label={groupTitle(widget)}
    >
      <GroupHead widget={widget} board={board} current={picked === widget.id} onPick={onPick} stacked />
      {children.map((child) => (
        <WidgetCard
          key={child.id}
          widget={child}
          board={board}
          current={child.id === picked}
          stacked
          onPick={onPick}
          onConfigure={onConfigure}
          onKeys={onKeys}
        />
      ))}
    </section>
  );
}
