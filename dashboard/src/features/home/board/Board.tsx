import { type ReactNode, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { EmptyState } from '../../../components/Layout';
import { EditPanel } from './AddList';
import { Backdrop, slideshowKind } from './Backdrop';
import { BoardDataProvider } from './boardData';
import { type CardContext, Cards } from './cards';
import { GridBoard } from './GridBoard';
import { GroupStack } from './GroupCard';
import { useKeyboardArrange } from './keyboard';
import { SettingsPopover } from './SettingsPopover';
import { type Board as BoardState, isGroup, locate } from './useBoard';
import { WidgetCard } from './WidgetCard';
import { useAppearance } from '../../../lib/theme';

/**
 * The Home board, in parts:
 *
 * * ``GridBoard``: the board on gridstack (moving, resizing, groups' own grids);
 * * ``WidgetCard`` and ``GroupCard``: a widget's or a group's card on it;
 * * ``AddList``: edit mode's list of widgets to add, with previews;
 * * ``SettingsPopover``: a widget's settings, dropped down from its gear;
 * * ``boardData``: every widget's data, read for the whole board at once;
 * * ``Backdrop``: what the board shows behind its widgets (its look).
 */

// A board narrower than this shows its widgets in one column, top-left first.
const STACKED = 700;

/**
 * The edit panel floats over the board's right edge (a bottom sheet on phones): the board keeps its
 * width and columns while the panel opens and closes, so what you arrange is what Home shows after
 * Done. Widgets under the panel can still be reached by scrolling the board or closing the panel.
 * ``covered``: on a computer the panel sits over the toolbar's end, so it carries Cancel and Done itself.
 */
export function usePanelRoom(open: boolean) {
  const home = useRef<HTMLDivElement>(null);
  const [wideWindow, setWideWindow] = useState(() => document.documentElement.clientWidth > 1000);
  useEffect(() => {
    if (!open) return;
    const fit = () => setWideWindow(document.documentElement.clientWidth > 1000);
    fit();
    window.addEventListener('resize', fit);
    return () => window.removeEventListener('resize', fit);
  }, [open]);
  return { home, covered: open && wideWindow };
}

/** What edit mode's side panel shows: nothing, the widgets to add, or one widget's settings (its id). */
export type Panel = 'closed' | 'add' | string;

/** The width of an element, followed as the page or the edit panel changes it. */
function useWidth() {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  // Measured before the first paint, so the board never flashes the wrong layout.
  useLayoutEffect(() => {
    const element = ref.current;
    if (!element) return;
    setWidth(element.clientWidth);
    if (typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.round(entry.contentRect.width)));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return [ref, width] as const;
}

/** The person's Home board: widgets where they put them, and Edit mode to move, resize and add them. */
export function BoardView({
  board,
  panel,
  setPanel,
  finish,
}: {
  board: BoardState;
  panel: Panel;
  setPanel: (panel: Panel) => void;
  finish?: { cancel: () => void; done: () => void };
}) {
  const [frame, width] = useWidth();
  const onKeys = useKeyboardArrange(board);
  const { resolved } = useAppearance();
  const picked = board.editing ? locate(board.widgets, panel)?.widget : undefined;
  // A gear opens its widget's settings, or closes them when they are already open.
  const pick = useCallback(
    (id: string | null) => setPanel(id === null ? 'add' : id === panel ? 'closed' : id),
    [setPanel, panel],
  );
  const { editing, startEditing } = board;
  const configure = useCallback(
    (id: string) => {
      if (!editing) startEditing();
      setPanel(id);
    },
    [editing, startEditing, setPanel],
  );
  // A phone-width board: one column, top-left first, as tall as each widget's rows. (Before it has a
  // width at all, which only happens without a real page layout, it is drawn the same way.)
  const stacked = width < STACKED;
  const ordered = useMemo(
    () =>
      [...board.widgets]
        .filter((widget) => board.editing || !widget.hide_on_phone)
        .sort((a, b) => a.y - b.y || a.x - b.x),
    [board.widgets, board.editing],
  );
  const context = useMemo<CardContext>(
    () => ({ board, picked: picked?.id, onPick: pick, onConfigure: configure, onKeys }),
    [board, picked?.id, pick, configure, onKeys],
  );
  // The side panel is the Add list only; a picked widget's settings drop down from its gear.
  const showPanel = board.editing && panel === 'add';
  const look = board.look;
  const tile = look.tile === 'theme' ? resolved.tile : look.tile;
  let content: ReactNode;
  if (!board.loaded)
    content = board.error ? (
      <EmptyState title="Your board could not be loaded">{board.error}</EmptyState>
    ) : (
      <p className="muted">Loading your board…</p>
    );
  else if (stacked)
    content = (
      <div className="board-stack">
        {ordered.map((widget) =>
          isGroup(widget) ? (
            <GroupStack
              key={widget.id}
              widget={widget}
              board={board}
              picked={picked?.id}
              onPick={pick}
              onConfigure={configure}
              onKeys={onKeys}
            />
          ) : (
            <WidgetCard
              key={widget.id}
              widget={widget}
              board={board}
              current={widget.id === picked?.id}
              stacked
              onPick={pick}
              onConfigure={configure}
              onKeys={onKeys}
            />
          ),
        )}
        {board.editing && <p className="muted board-stack-note">Move and resize widgets on a wider screen.</p>}
      </div>
    );
  else
    content = (
      <>
        {/* The grid stays mounted while empty, so the first widget added has somewhere to go. Each board
            (tab) gets a grid of its own, and so does a new density (its rows and gaps are the grid's own). */}
        <GridBoard key={`${board.tab}:${resolved.density}`} board={board} />
        {!board.widgets.length && (
          <EmptyState title="Your board is empty">
            {board.editing ? 'Add a widget from the list.' : 'Choose Edit to add weather, your calendar and more.'}
          </EmptyState>
        )}
      </>
    );
  return (
    <div ref={frame} className="board-frame">
      <Backdrop look={look} theme={resolved.theme} slideshow={slideshowKind(board.kinds)} />
      <BoardDataProvider tab={board.tab} widgets={board.savedWidgets}>
        <Cards.Provider value={context}>
          <div className={`board-layout${showPanel ? ' has-panel' : ''}`}>
            <div
              className={`board${board.editing ? ' is-editing' : ''}`}
              data-tile={tile}
              style={{ '--see-through': `${look.see_through || resolved.seeThrough}%` } as React.CSSProperties}
            >
              {content}
            </div>
            {/* In the body, over the page: opening it never changes the board's size. */}
            {showPanel &&
              createPortal(
                <EditPanel board={board} onPick={pick} onClose={() => setPanel('closed')} finish={finish} />,
                document.body,
              )}
            {picked && (
              <SettingsPopover key={picked.id} board={board} widget={picked} onClose={() => setPanel('closed')} />
            )}
          </div>
        </Cards.Provider>
      </BoardDataProvider>
    </div>
  );
}
