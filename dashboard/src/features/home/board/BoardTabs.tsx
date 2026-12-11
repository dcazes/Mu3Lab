import { ArrowLeft, ArrowRight, House, LayoutGrid, Pencil, Plus, RotateCcw, Trash2, Undo2 } from 'lucide-react';
import { useState } from 'react';
import type { HomeBoardTab } from '../../../api';
import { useConfirm } from '../../../components/Dialog';
import { Menu } from '../../../components/Menu';
import { useIsAdmin } from '../../../state/dashboard';
import type { Board } from './useBoard';

/**
 * The person's boards as tabs above Home, edit mode or not: the board on screen has a menu to rename,
 * move, refill or remove it, and "+" adds an empty board or brings back a ready-made one (Media,
 * Money…) that was removed. Ready-made boards fill themselves as apps are installed until changed.
 */
export function BoardTabs({ board }: { board: Board }) {
  const confirm = useConfirm();
  const isAdmin = useIsAdmin();
  const { tabs, tab, editing } = board;
  // The name being typed for the board on screen; saved when the field is left.
  const [naming, setNaming] = useState<string | null>(null);
  if (!board.loaded) return null;

  const save = (next: HomeBoardTab[]) => void board.saveTabs(next);
  const index = tabs.findIndex((item) => item.id === tab);
  const rename = () => {
    if (naming === null) return;
    const name = naming.trim();
    setNaming(null);
    if (name && name !== tabs[index]?.name) save(tabs.map((item) => (item.id === tab ? { ...item, name } : item)));
  };
  const move = (by: number) => {
    const next = [...tabs];
    const [moved] = next.splice(index, 1);
    next.splice(index + by, 0, moved);
    save(next);
  };
  const remove = async () => {
    const current = tabs[index];
    if (
      !current ||
      !(await confirm({
        title: `Remove “${current.name}”?`,
        description: 'Its widgets go with it. Your other boards stay as they are.',
        confirmLabel: 'Remove board',
        tone: 'danger',
      }))
    )
      return;
    save(tabs.filter((item) => item.id !== tab));
  };
  const share = async () => {
    if (
      await confirm({
        title: 'Share this board with the household?',
        description:
          'New people start from it, and anyone can go back to it. Its layout and settings are shared; each widget still shows only what that person may see. Your board is saved first.',
        confirmLabel: 'Share board',
      })
    )
      await board.shareHousehold();
  };
  const add = async (preset?: { id: string; name: string }) => {
    const result = await board.saveTabs([
      ...tabs,
      preset ? { name: preset.name, preset: preset.id } : { name: `Board ${tabs.length + 1}` },
    ]);
    const made = result?.[result.length - 1];
    if (made?.id) await board.switchTab(made.id);
  };
  const current = tabs[index];
  const actions = [
    { label: 'Rename', icon: Pencil, onSelect: () => setNaming(current?.name ?? '') },
    ...(index > 0 ? [{ label: 'Move left', icon: ArrowLeft, onSelect: () => move(-1) }] : []),
    ...(index < tabs.length - 1 ? [{ label: 'Move right', icon: ArrowRight, onSelect: () => move(1) }] : []),
    ...(current?.preset && !current.auto
      ? [{ label: 'Fill it again from my apps', icon: RotateCcw, onSelect: () => void board.reset() }]
      : []),
    ...(isAdmin ? [{ label: 'Share with the household', icon: House, onSelect: () => void share() }] : []),
    ...(isAdmin && board.household
      ? [{ label: 'Stop sharing the household board', icon: Undo2, onSelect: () => void board.stopHousehold() }]
      : []),
    ...(tabs.length > 1 ? [{ label: 'Remove board', icon: Trash2, danger: true, onSelect: () => void remove() }] : []),
  ];

  return (
    <nav className="board-tabs" aria-label="Your boards">
      <div className="board-tabs-list" role="tablist">
        {tabs.map((item) => {
          const shown = item.id === tab;
          if (shown && naming !== null)
            return (
              <span key={item.id} className="board-tab is-current is-editing" role="tab" aria-selected>
                <input
                  className="board-tab-name"
                  aria-label="Board name"
                  maxLength={30}
                  autoFocus
                  value={naming}
                  size={Math.max(4, naming.length + 1)}
                  onChange={(event) => setNaming(event.target.value)}
                  onBlur={rename}
                  onKeyDown={(event) => {
                    if (event.key === 'Enter') event.currentTarget.blur();
                    if (event.key === 'Escape') setNaming(null);
                  }}
                />
              </span>
            );
          return (
            <span key={item.id} className={`board-tab-wrap${shown ? ' is-current' : ''}`}>
              <button
                type="button"
                role="tab"
                aria-selected={shown}
                className={`board-tab${shown ? ' is-current' : ''}`}
                disabled={board.saving}
                title={editing && !shown ? 'Saves this board, then arranges that one' : undefined}
                onClick={() => void board.switchTab(item.id ?? '')}
                onDoubleClick={() => shown && setNaming(item.name)}
              >
                {item.name}
              </button>
              {shown && <Menu compact label={`${item.name} actions`} items={actions} />}
            </span>
          );
        })}
      </div>
      {tabs.length < 12 && (
        <Menu
          label="Add a board"
          items={[
            { label: 'Empty board', icon: Plus, onSelect: () => void add() },
            ...board.addable.map((preset, position) => ({
              label: preset.name,
              icon: LayoutGrid,
              detail: 'fills itself from your apps',
              divider: position === 0,
              onSelect: () => void add(preset),
            })),
          ]}
          trigger={{ className: 'board-tab board-tab-add', title: 'Add a board', children: <Plus aria-hidden /> }}
        />
      )}
    </nav>
  );
}

