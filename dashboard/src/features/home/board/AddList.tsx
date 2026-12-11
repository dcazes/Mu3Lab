import { Check, ChevronRight, Plus, RotateCcw, Search, X } from 'lucide-react';
import { GridStack as Grid } from 'gridstack';
import { type ReactNode, useEffect, useRef, useState } from 'react';
import type { HomeWidget, HomeWidgetKind } from '../../../api';
import { Button } from '../../../components/Button';
import { CATEGORIES, categoryLabel } from '../../../lib/services';
import { useDashboard } from '../../../state/dashboard';
import { heightOf, ONCE, useSpacing } from './cards';
import { BoxContext } from './size';
import { type Board as BoardState, everyWidget, GROUP, scaled } from './useBoard';
import { WidgetBoundary } from './WidgetCard';
import { widgetInfo } from './widgets';

/** Edit mode's side panel: the widgets to add. (A widget's own settings drop down from its gear.) */
export function EditPanel({
  board,
  onPick,
  onClose,
  finish,
}: {
  board: BoardState;
  onPick: (id: string | null) => void;
  onClose: () => void;
  /** Cancel and Done in the panel itself, when it covers the page's own (a narrow window). */
  finish?: { cancel: () => void; done: () => void };
}) {
  const footer = finish && (
    <div className="board-panel-finish">
      <Button variant="ghost" size="sm" onClick={finish.cancel}>
        Cancel
      </Button>
      <Button variant="primary" size="sm" icon={Check} loading={board.saving} onClick={finish.done}>
        Done
      </Button>
    </div>
  );
  return <AddList board={board} onPick={onPick} onClose={onClose} footer={footer} />;
}

// Widgets whose preview would do something (the camera starts its stream), or show nothing on their
// own (a group), show their description only.
const NO_PREVIEW = new Set(['camera', 'machine', GROUP]);

// The preview's width in the panel, and the board column it is drawn at (a little narrower than a big
// screen's, so it shrinks less and stays readable).
const PREVIEW_WIDTH = 248;
const PREVIEW_COLUMN = 90;
// A widget's frame around its body: padding, and the title above it.
const FRAME_X = 28;
const FRAME_Y = 26 + 32;

/** A widget as it would look when added, shrunk to fit the panel; nothing in it can be clicked. */
function Preview({ kind, board }: { kind: HomeWidgetKind; board: BoardState }) {
  const info = widgetInfo(kind.kind, board.kinds);
  const Icon = info.icon;
  const { row, gap } = useSpacing();
  const width = kind.w * PREVIEW_COLUMN - gap;
  const height = heightOf(kind.h, row, gap);
  const scale = Math.min(1, PREVIEW_WIDTH / width);
  const sample: HomeWidget = {
    id: `preview-${kind.kind.replace(/[^a-z0-9-]/g, '-')}`,
    kind: kind.kind,
    x: 0,
    y: 0,
    w: scaled(kind.w, board.columns, board.base),
    h: kind.h,
    hide_on_phone: false,
    settings: {},
  };
  return (
    // inert: nothing in a preview can be focused or clicked (set directly; React 18 does not know it).
    <div
      className="board-kind-preview"
      style={{ height: height * scale }}
      aria-hidden
      ref={(element) => element?.setAttribute('inert', '')}
    >
      <div className="widget" style={{ width, height, transform: `scale(${scale})` }}>
        <header className="widget-head">
          <Icon className="widget-icon" aria-hidden />
          <h3>{info.title}</h3>
        </header>
        <div className="widget-body">
          <BoxContext.Provider value={{ width: width - FRAME_X, height: height - FRAME_Y }}>
            <WidgetBoundary>
              <info.Component widget={sample} kind={kind} onConfigure={() => undefined} />
            </WidgetBoundary>
          </BoxContext.Provider>
        </div>
      </div>
    </div>
  );
}

interface KindGroup {
  id: string;
  label: string;
  kinds: HomeWidgetKind[];
}

// Mu3Lab's own widgets in two groups: about the server and its apps, and everyday ones.
const SERVER_KINDS = new Set(['apps', 'resources', 'machine', 'ask', 'search', 'group']);
const OWN_GROUPS: Record<string, string> = { mu3lab: 'Mu3Lab and your apps', everyday: 'Everyday' };

/**
 * "Add a widget": a short list of names, grouped as the Apps page groups apps (Mu3Lab's own first),
 * with a search box. Choosing a name shows its preview, what it does and Add; any name can also be
 * dragged straight onto the board.
 */
function AddList({
  board,
  onPick,
  onClose,
  footer,
}: {
  board: BoardState;
  onPick: (id: string | null) => void;
  onClose: () => void;
  footer: ReactNode;
}) {
  const [query, setQuery] = useState('');
  // The one name showing its preview, and the groups opened (Mu3Lab's own two start open).
  const [chosen, setChosen] = useState<string | null>(null);
  const [opened, setOpened] = useState<ReadonlySet<string>>(() => new Set(['mu3lab', 'everyday']));
  const services = useDashboard().data.services.services;
  const list = useRef<HTMLElement>(null);
  const onBoard = new Map<string, number>();
  for (const widget of everyWidget(board.widgets)) onBoard.set(widget.kind, (onBoard.get(widget.kind) ?? 0) + 1);
  const wanted = query.trim().toLowerCase();

  const groups: KindGroup[] = [];
  const byId = new Map<string, KindGroup>();
  const order = ['mu3lab', 'everyday', ...CATEGORIES.map((category) => category.id)];
  for (const kind of board.kinds) {
    const info = widgetInfo(kind.kind, board.kinds);
    const text = `${info.title} ${info.description} ${info.appName ?? 'Mu3Lab'}`.toLowerCase();
    if (wanted && !text.includes(wanted)) continue;
    const category = info.appId
      ? services.find((service) => service.id === info.appId)?.category || 'other'
      : SERVER_KINDS.has(kind.kind)
        ? 'mu3lab'
        : 'everyday';
    let group = byId.get(category);
    if (!group) {
      group = { id: category, label: OWN_GROUPS[category] ?? categoryLabel(category), kinds: [] };
      byId.set(category, group);
      groups.push(group);
    }
    group.kinds.push(kind);
  }
  const rank = (id: string) => (order.includes(id) ? order.indexOf(id) : order.length);
  groups.sort((a, b) => rank(a.id) - rank(b.id) || a.label.localeCompare(b.label));
  const isOpen = (group: KindGroup) => Boolean(wanted) || opened.has(group.id);

  // Every name can be dragged onto the board, at the size it would be added at.
  const openKey = groups
    .filter(isOpen)
    .map((group) => group.id)
    .join(',');
  useEffect(() => {
    const entries = [...(list.current?.querySelectorAll<HTMLElement>('li[data-kind]') ?? [])].filter(
      (entry) => !entry.hasAttribute('data-added'),
    );
    if (!entries.length) return;
    Grid.setupDragIn(
      entries,
      { appendTo: 'body', helper: 'clone', handle: '.board-kind-row' },
      entries.map((entry) => {
        const kind = board.kinds.find((item) => item.kind === entry.dataset.kind);
        return {
          id: `drop:${entry.dataset.kind}`,
          w: kind ? scaled(kind.w, board.columns, board.base) : 3,
          h: kind?.h ?? 2,
        };
      }),
    );
  }, [board.kinds, board.columns, board.base, wanted, openKey, chosen, onBoard.size]);

  // A preview opened near the bottom would leave its Add button below the panel's fold.
  useEffect(() => {
    list.current?.querySelector('li.is-chosen')?.scrollIntoView?.({ block: 'nearest' });
  }, [chosen]);

  const toggle = (id: string) =>
    setOpened((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  return (
    <aside ref={list} className="details-card board-panel" aria-label="Add a widget">
      <header className="board-panel-head">
        <h3>Add a widget</h3>
        <Button variant="ghost" size="sm" icon={X} className="btn-icon" aria-label="Close" onClick={onClose} />
      </header>
      <label className="board-kinds-search">
        <Search aria-hidden />
        <input
          type="search"
          value={query}
          placeholder="Search widgets"
          aria-label="Search widgets"
          onChange={(event) => setQuery(event.target.value)}
        />
      </label>
      <p className="muted board-kinds-hint">Choose one to see it, or drag it onto your board.</p>
      {groups.length === 0 && <p className="muted">No widget matches “{query}”.</p>}
      <div className="board-kinds-groups">
        {groups.map((group) => {
          const open = isOpen(group);
          return (
            <section key={group.id} className="board-kinds-group" aria-label={group.label}>
              <button
                type="button"
                className="board-kinds-head"
                aria-expanded={open}
                disabled={Boolean(wanted)}
                onClick={() => toggle(group.id)}
              >
                <ChevronRight className="board-kinds-chevron" aria-hidden />
                <span>{group.label}</span>
                <small>{group.kinds.length}</small>
              </button>
              {open && (
                <ul className="board-kinds">
                  {group.kinds.map((kind) => {
                    const info = widgetInfo(kind.kind, board.kinds);
                    const Icon = info.icon;
                    const count = onBoard.get(kind.kind) ?? 0;
                    const added = ONCE.has(kind.kind) && count > 0;
                    const shown = chosen === kind.kind;
                    return (
                      <li
                        key={kind.kind}
                        data-kind={kind.kind}
                        data-added={added ? '' : undefined}
                        className={shown ? 'is-chosen' : undefined}
                      >
                        <button
                          type="button"
                          className="board-kind-row"
                          aria-expanded={shown}
                          title={added ? undefined : 'Choose to see it, or drag it onto your board'}
                          onClick={() => setChosen(shown ? null : kind.kind)}
                        >
                          <Icon className="board-kind-icon" aria-hidden />
                          <span className="board-kind-name">
                            {info.title}
                            {info.appName && <small>{info.appName}</small>}
                          </span>
                          {count > 0 && (
                            <span className="board-kind-count" title="On your board">
                              {count > 1 ? `${count} on board` : 'On board'}
                            </span>
                          )}
                        </button>
                        {shown && (
                          <div className="board-kind-detail">
                            {NO_PREVIEW.has(kind.kind) ? null : <Preview kind={kind} board={board} />}
                            <p>{info.description}</p>
                            <Button
                              variant="primary"
                              size="sm"
                              icon={added ? undefined : Plus}
                              disabled={added}
                              onClick={() => {
                                const id = board.add(kind);
                                if ((info.Settings || kind.fields?.length) && info.setUpOnAdd !== false) onPick(id);
                              }}
                            >
                              {added ? 'Already on your board' : 'Add to board'}
                            </Button>
                          </div>
                        )}
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>
          );
        })}
      </div>
      <Button
        variant="ghost"
        size="sm"
        icon={RotateCcw}
        className="board-panel-reset"
        onClick={() => void board.reset()}
      >
        {board.household ? 'Start over with the household board' : 'Start over with the starter board'}
      </Button>
      {footer}
    </aside>
  );
}
