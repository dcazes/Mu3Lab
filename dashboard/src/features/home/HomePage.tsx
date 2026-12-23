import { Check, LayoutGrid, Move, Plus, Redo2, SlidersHorizontal, Sparkles, Undo2 } from 'lucide-react';
import { useEffect, useState } from 'react';
import { Button } from '../../components/Button';
import { useConfirm } from '../../components/Dialog';
import { Menu } from '../../components/Menu';
import { navigate, setLeaveGuard } from '../../lib/router';
import { useDashboard } from '../../state/dashboard';
import { BoardView, type Panel } from './board/Board';
import { BoardTabs } from './board/BoardTabs';
import { LookPanel } from './board/LookPanel';
import { type Board, useBoard } from './board/useBoard';
import { MachineBanner } from '../machines/MachineBanner';
import { CoreSetupProgress } from './CoreSetupProgress';
import { GetStarted } from './GetStarted';
import { NeedsYou } from './NeedsYou';
import { SystemStatus } from './SystemStatus';

function greeting() {
  const hour = new Date().getHours();
  return hour < 5 ? 'Good evening' : hour < 12 ? 'Good morning' : hour < 18 ? 'Good afternoon' : 'Good evening';
}

// The grid's three sizes: big tiles, the usual, or fine placement.
const GRIDS: Record<number, string> = { 6: 'Large steps', 12: 'Usual steps', 24: 'Fine steps' };

/**
 * The toolbar while arranging, kept in view while scrolling: undo and redo, how widgets sit and how
 * the page looks, adding, and finishing.
 */
function ArrangeBar({
  board,
  onAdd,
  onCancel,
  onDone,
}: {
  board: Board;
  onAdd: () => void;
  onCancel: () => void | Promise<void>;
  onDone: () => void;
}) {
  const { undo, redo } = board;
  // Ctrl+Z undoes and Ctrl+Shift+Z (or Ctrl+Y) redoes, except while typing in a field.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const typing =
        event.target instanceof Element && event.target.closest('input, textarea, select, [contenteditable]');
      if (!(event.ctrlKey || event.metaKey) || typing) return;
      const key = event.key.toLowerCase();
      if (key === 'z' && !event.shiftKey) undo();
      else if ((key === 'z' && event.shiftKey) || key === 'y') redo();
      else return;
      event.preventDefault();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [undo, redo]);
  return (
    <div className="board-editbar" role="toolbar" aria-label="Arrange this page">
      <span className="board-editbar-history">
        <Button
          variant="ghost"
          size="sm"
          icon={Undo2}
          className="btn-icon"
          aria-label="Undo"
          title="Undo (Ctrl+Z)"
          disabled={!board.canUndo}
          onClick={undo}
        />
        <Button
          variant="ghost"
          size="sm"
          icon={Redo2}
          className="btn-icon"
          aria-label="Redo"
          title="Redo (Ctrl+Shift+Z)"
          disabled={!board.canRedo}
          onClick={redo}
        />
      </span>
      {/* A phone has its own order and no grid, so only the page's look shows there. */}
      <span className="board-editbar-layout">
        <Menu
          label="How widgets sit"
          items={[
            {
              label: 'Tidy up',
              icon: LayoutGrid,
              detail: 'closes the gaps',
              disabled: board.placement === 'gravity',
              onSelect: board.tidy,
            },
            {
              label: 'Stay where I put them',
              checked: board.placement === 'free',
              divider: true,
              onSelect: () => board.setPlacement('free'),
            },
            {
              label: 'Always pack to the top',
              checked: board.placement === 'gravity',
              onSelect: () => board.setPlacement('gravity'),
            },
            ...board.columnChoices.map((count, index) => ({
              label: GRIDS[count] ?? `${count} columns`,
              detail: `${count} across`,
              checked: board.columns === count,
              divider: index === 0,
              onSelect: () => board.setColumns(count),
            })),
          ]}
          trigger={{
            className: 'btn btn-ghost btn-sm',
            children: (
              <>
                <SlidersHorizontal aria-hidden />
                Layout
              </>
            ),
          }}
        />
      </span>
      <LookPanel board={board} />
      <span className="muted board-editbar-hint">Drag to move, pull a corner to resize</span>
      <span className="board-editbar-end">
        <Button variant="secondary" size="sm" icon={Plus} onClick={onAdd}>
          Add
        </Button>
        <Button variant="ghost" size="sm" onClick={() => void onCancel()}>
          Cancel
        </Button>
        <Button variant="primary" size="sm" icon={Check} loading={board.saving} onClick={onDone}>
          Done
        </Button>
      </span>
    </div>
  );
}

/** The ready-made page has a new layout, and the person arranged theirs before it: theirs stays unless they say so. */
function NewLayout({ board }: { board: Board }) {
  if (!board.newLayout || board.editing) return null;
  return (
    <section className="new-layout" aria-label="New layout">
      <Sparkles aria-hidden />
      <p>
        <b>This page has a new ready-made layout</b>
        <small>Widgets grouped by computer. Yours comes back with Undo.</small>
      </p>
      <Button size="sm" onClick={() => void board.answerLayout(true)}>
        Try it
      </Button>
      <Button size="sm" variant="ghost" onClick={() => void board.answerLayout(false)}>
        Keep mine
      </Button>
    </section>
  );
}

/**
 * While arranging: links on the board do nothing, and leaving Home any way (a link, Back, a button
 * or closing the page) with changes asks first. Leaving with nothing changed just stops arranging.
 */
function useLeaveGuard(board: Board) {
  const confirm = useConfirm();
  const { editing, changed, save } = board;
  useEffect(() => {
    if (!editing) return;
    const click = (event: MouseEvent) => {
      const link = event.target instanceof Element ? event.target.closest<HTMLAnchorElement>('a[href]') : null;
      if (!link || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey) return;
      const onBoard = Boolean(link.closest('.board, .board-settings, .dialog-gallery'));
      if (!onBoard) return; // leaving Home goes through the guard below
      event.preventDefault();
      event.stopPropagation();
    };
    // Links, Back and buttons that change page all ask first while there are changes.
    setLeaveGuard((to) => {
      if (!changed) return true;
      void confirm({ title: 'Save changes to this page first?', confirmLabel: 'Save and leave' }).then(async (yes) => {
        if (!yes || !(await save())) return;
        setLeaveGuard(null);
        navigate(to);
      });
      return false;
    });
    const unload = (event: BeforeUnloadEvent) => {
      if (changed) event.preventDefault();
    };
    // Before the page's own handlers (React's and each link's), so a guarded click goes nowhere.
    window.addEventListener('click', click, true);
    window.addEventListener('beforeunload', unload);
    return () => {
      setLeaveGuard(null);
      window.removeEventListener('click', click, true);
      window.removeEventListener('beforeunload', unload);
    };
  }, [editing, changed, save, confirm]);
}

export function HomePage() {
  const { data } = useDashboard();
  const board = useBoard();
  const [panel, setPanel] = useState<Panel>('closed');
  const confirm = useConfirm();
  const cancel = async () => {
    if (
      board.changed &&
      !(await confirm({
        title: 'Throw away your changes to this page?',
        description: 'It goes back to how it was before you started arranging.',
        confirmLabel: 'Throw away changes',
        tone: 'danger',
      }))
    )
      return;
    board.cancel();
    setPanel('closed');
  };
  const done = () => void board.save().then((saved) => saved && setPanel('closed'));
  useLeaveGuard(board);
  const name = (data.identity.display_name || data.identity.username || '').split(' ')[0];
  return (
    <div className="home">
      <header className="home-header">
        <div>
          <h1>
            {greeting()}
            {name ? `, ${name}` : ''}
          </h1>
          <p>{new Date().toLocaleDateString(undefined, { weekday: 'long', month: 'long', day: 'numeric' })}</p>
        </div>
        <SystemStatus />
      </header>
      <MachineBanner />
      <NeedsYou folds />
      <CoreSetupProgress />
      {!board.editing && <GetStarted />}
      <div className="board-bar">
        <BoardTabs board={board} />
        {!board.editing && board.loaded && (
          <span className="board-bar-actions">
            <Button size="sm" icon={Plus} aria-label="Add a widget" onClick={() => setPanel('add')}>
              Add
            </Button>
            <Button
              size="sm"
              icon={Move}
              title="Move and resize the widgets on this page"
              onClick={() => {
                board.startEditing();
                setPanel('closed');
              }}
            >
              Arrange
            </Button>
          </span>
        )}
      </div>
      {board.editing && <ArrangeBar board={board} onAdd={() => setPanel('add')} onCancel={cancel} onDone={done} />}
      <NewLayout board={board} />
      <section aria-label="Your widgets">
        <BoardView board={board} panel={panel} setPanel={setPanel} />
      </section>
    </div>
  );
}
