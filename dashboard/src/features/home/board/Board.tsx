import { type ReactNode, useCallback, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Plus } from 'lucide-react';
import { Button } from '../../../components/Button';
import { EmptyState } from '../../../components/Layout';
import { Backdrop, slideshowKind } from './Backdrop';
import { BoardDataProvider } from './boardData';
import { type CardContext, Cards } from './cards';
import { Gallery } from './Gallery';
import { GridBoard } from './GridBoard';
import { PhoneStack } from './PhoneStack';
import { useKeyboardArrange } from './keyboard';
import { SettingsPanel } from './SettingsPanel';
import { type Board as BoardState, locate } from './useBoard';
import { useAppearance } from '../../../lib/theme';

/**
 * The Home board, in parts:
 *
 * * ``GridBoard``: the board on gridstack (moving, resizing, groups' own grids);
 * * ``PhoneStack``: the same board on a phone, in the phone's own order;
 * * ``WidgetCard``, ``GroupCard`` and ``ComputerWidget``: a widget's, a group's or a computer's card;
 * * ``Gallery``: the widgets to add, as they would look;
 * * ``SettingsPanel``: a widget's settings, beside it;
 * * ``boardData``: every widget's data, read for the whole board at once, and how old it is;
 * * ``Backdrop``: what the board shows behind its widgets (its look).
 */

// A board narrower than this shows its widgets in one column, in the phone's order.
const STACKED = 700;

/** What is open beside the board: nothing, the gallery, or one widget's settings (its id). */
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

/** The person's board: widgets where they put them. Adding, sizing and settings work any time; Arrange moves them. */
export function BoardView({
  board,
  panel,
  setPanel,
}: {
  board: BoardState;
  panel: Panel;
  setPanel: (panel: Panel) => void;
}) {
  const [frame, width] = useWidth();
  const onKeys = useKeyboardArrange(board);
  const { resolved } = useAppearance();
  const picked = locate(board.widgets, panel)?.widget;
  const configure = useCallback((id: string) => setPanel(id), [setPanel]);
  const close = useCallback(() => setPanel('closed'), [setPanel]);
  // A phone-width board. (Before it has a width at all, which only happens without a real page layout,
  // it is drawn the same way.)
  const stacked = width < STACKED;
  const context = useMemo<CardContext>(
    () => ({ board, picked: picked?.id, onConfigure: configure, onKeys }),
    [board, picked?.id, configure, onKeys],
  );
  const look = board.look;
  const tile = look.tile === 'theme' ? resolved.tile : look.tile;
  let content: ReactNode;
  if (!board.loaded)
    content = board.error ? (
      <EmptyState title="Your page could not be loaded">{board.error}</EmptyState>
    ) : (
      <BoardSkeleton />
    );
  else if (stacked)
    content = <PhoneStack board={board} widgets={board.widgets} picked={picked?.id} onConfigure={configure} />;
  else
    content = (
      <>
        {/* The grid stays mounted while empty, so the first widget added has somewhere to go. Each board
            (tab) gets a grid of its own, and so does a new density (its rows and gaps are the grid's own). */}
        <GridBoard key={`${board.tab}:${resolved.density}`} board={board} />
      </>
    );
  const empty = board.loaded && !board.widgets.length && (
    <EmptyState title="Nothing on this page yet">
      <Button variant="primary" icon={Plus} onClick={() => setPanel('add')}>
        Add a widget
      </Button>
    </EmptyState>
  );
  return (
    <div ref={frame} className="board-frame">
      <Backdrop look={look} theme={resolved.theme} slideshow={slideshowKind(board.kinds)} />
      <BoardDataProvider tab={board.tab} widgets={board.savedWidgets}>
        <Cards.Provider value={context}>
          <div
            className={`board${board.editing ? ' is-editing' : ''}`}
            data-tile={tile}
            style={{ '--see-through': `${look.see_through || resolved.seeThrough}%` } as React.CSSProperties}
          >
            {content}
          </div>
          {empty}
          {panel === 'add' && board.loaded && <Gallery board={board} onClose={close} onConfigure={configure} />}
          {picked && <SettingsPanel key={picked.id} board={board} widget={picked} onClose={close} />}
        </Cards.Provider>
      </BoardDataProvider>
    </div>
  );
}

/** Cards where the widgets will be, on a device that has not shown this board before. */
function BoardSkeleton() {
  return (
    <div className="board-skeleton" role="status">
      <span className="sr-only">Loading your page…</span>
      {[0, 1, 2, 3, 4].map((index) => (
        <span key={index} className="widget" aria-hidden />
      ))}
    </div>
  );
}
