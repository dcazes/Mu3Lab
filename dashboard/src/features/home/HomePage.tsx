import { ArrowRight, Check, ChevronDown, ChevronUp, LayoutGrid, Pencil, Plus, Redo2, Undo2, X } from 'lucide-react';
import { useEffect, useState } from 'react';
import { Button } from '../../components/Button';
import { useConfirm } from '../../components/Dialog';
import { Segmented } from '../../components/Segmented';
import { Link, navigate, setLeaveGuard } from '../../lib/router';
import { jobQueue, JobQueueNotice } from '../apps/JobQueue';
import { useDashboard } from '../../state/dashboard';
import { BoardView, type Panel, usePanelRoom } from './board/Board';
import { BoardTabs } from './board/BoardTabs';
import { LookPanel } from './board/LookPanel';
import { type Board, useBoard } from './board/useBoard';
import { MachineBanner } from '../machines/MachineBanner';
import { CoreSetupProgress } from './CoreSetupProgress';
import { GetStarted } from './GetStarted';
import { SystemStatus } from './SystemStatus';
import { useHomeNotices } from './warnings';

function greeting() {
  const hour = new Date().getHours();
  return hour < 5 ? 'Good evening' : hour < 12 ? 'Good morning' : hour < 18 ? 'Good afternoon' : 'Good evening';
}

export function Attention() {
  const { notices, working, dismiss } = useHomeNotices();
  const queue = jobQueue(working);
  // The Fold Rule: the first two lead, the rest wait behind "N more" so the board stays in view.
  const [all, setAll] = useState(false);
  const folded = all ? 0 : Math.max(0, notices.length - 2);
  if (!notices.length && !queue.now.length && !queue.waiting.length) return null;
  return (
    <section className="attention" aria-label="Needs attention">
      {notices.slice(0, notices.length - folded).map(({ key, warnings, icon: Icon, tone, text, more, to }) => (
        <div key={key} className="attention-row">
          <Link to={to} className={`attention-item attention-${tone}`}>
            <Icon />
            <span>
              {text}
              {more > 0 && <small className="attention-more"> +{more} more</small>}
            </span>
            <ArrowRight className="attention-arrow" />
          </Link>
          {warnings.length > 0 && (
            <button
              type="button"
              className="btn btn-ghost btn-sm btn-icon"
              aria-label="Hide this warning until it changes"
              title="Hide until it changes"
              onClick={() => dismiss(warnings)}
            >
              <X />
            </button>
          )}
        </div>
      ))}
      {(folded > 0 || (all && notices.length > 2)) && (
        <button type="button" className="attention-fold" aria-expanded={all} onClick={() => setAll(!all)}>
          {all ? <ChevronUp aria-hidden="true" /> : <ChevronDown aria-hidden="true" />}
          {all ? 'Show fewer' : `${folded} more ${folded === 1 ? 'needs' : 'need'} you`}
        </button>
      )}
      <JobQueueNotice services={working} />
    </section>
  );
}

// The grid's three sizes: big tiles, the usual, or fine placement.
const GRIDS: Record<number, string> = { 6: 'Big', 12: 'Standard', 24: 'Fine' };

/**
 * Edit mode's toolbar, kept in view while scrolling: how the board is laid out (the grid's size, free
 * or gravity), how it looks, undo and redo, then adding widgets and finishing.
 */
function EditBar({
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
    <div className="board-editbar" role="toolbar" aria-label="Arrange your board">
      {/* A stacked (phone-width) board can't be moved or resized, so only what still works shows there. */}
      <Segmented
        label="Grid"
        className="board-editbar-layout"
        value={String(board.columns)}
        options={board.columnChoices.map((count) => ({
          value: String(count),
          label: GRIDS[count] ?? `${count} columns`,
          title: `${count} columns across the board`,
        }))}
        onChange={(count) => board.setColumns(Number(count))}
      />
      <Segmented
        label="How widgets sit"
        className="board-editbar-layout"
        value={board.placement}
        options={[
          { value: 'free', label: 'Free', title: 'Widgets stay where you put them; ones pushed aside slide back' },
          { value: 'gravity', label: 'Gravity', title: 'Widgets always pack up to the top' },
        ]}
        onChange={board.setPlacement}
      />
      {board.placement === 'free' && (
        <Button
          variant="ghost"
          size="sm"
          icon={LayoutGrid}
          title="Move every widget up as far as it goes, closing the gaps"
          className="board-editbar-layout"
          onClick={board.tidy}
        >
          Tidy up
        </Button>
      )}
      <LookPanel board={board} />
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
      <span className="board-editbar-end">
        <Button variant="secondary" size="sm" icon={Plus} onClick={onAdd}>
          Add widget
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
      const onBoard = Boolean(link.closest('.board, .board-panel'));
      if (!onBoard) return; // leaving Home goes through the guard below
      event.preventDefault();
      event.stopPropagation();
    };
    // Links, Back and buttons that change page all ask first while there are changes.
    setLeaveGuard((to) => {
      if (!changed) return true;
      void confirm({ title: 'Save changes to this board first?', confirmLabel: 'Save and leave' }).then(async (yes) => {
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
  const { home, covered } = usePanelRoom(board.editing && panel === 'add');
  const confirm = useConfirm();
  const cancel = async () => {
    if (
      board.changed &&
      !(await confirm({
        title: 'Throw away your changes to this board?',
        description: 'The board goes back to how it was before you chose Edit.',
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
    <div className="home" ref={home}>
      <header className="home-header">
        <div>
          <h1>
            {greeting()}
            {name ? `, ${name}` : ''}
          </h1>
          <p>{new Date().toLocaleDateString(undefined, { weekday: 'long', month: 'long', day: 'numeric' })}</p>
        </div>
        <SystemStatus />
        <div className="home-edit">
          {!board.editing && (
            <Button
              variant="ghost"
              size="sm"
              icon={Pencil}
              disabled={!board.loaded}
              onClick={() => {
                // Edit only arranges the board; Add widget opens the list.
                board.startEditing();
                setPanel('closed');
              }}
            >
              Edit
            </Button>
          )}
        </div>
      </header>
      {board.editing && <EditBar board={board} onAdd={() => setPanel('add')} onCancel={cancel} onDone={done} />}
      <MachineBanner />
      <Attention />
      <CoreSetupProgress />
      {!board.editing && <GetStarted />}
      <BoardTabs board={board} />
      <section aria-label="Your board">
        <BoardView
          board={board}
          panel={panel}
          setPanel={setPanel}
          finish={covered ? { cancel: () => void cancel(), done } : undefined}
        />
      </section>
    </div>
  );
}
