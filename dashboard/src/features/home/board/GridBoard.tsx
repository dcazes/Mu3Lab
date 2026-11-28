import type { GridItemHTMLElement, GridStackNode, GridStackWidget } from 'gridstack';
import 'gridstack/dist/gridstack.css';
import { DDManager, GridStack as Grid } from 'gridstack';
import { type ComponentMap, GridStack, type GridStackHandle, type GridStackOptions } from 'gridstack/dist/react';
import { useCallback, useContext, useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { HomeWidget } from '../../../api';
import { Cards, useSpacing } from './cards';
import './dragScroll';
import { SwappingEngine } from './gridEngine';
import { GroupCard } from './GroupCard';
import { groupMinW } from './keyboard';
import {
  type Board as BoardState,
  collapsedLayout,
  GROUP,
  isCollapsed,
  isGroup,
  limitsFor,
  locate,
  type Spot,
} from './useBoard';
import { WidgetCard } from './WidgetCard';

/** One grid cell: the grid knows only the widget's id, and the card finds the rest on the board. */
function Cell({ id }: { id?: unknown }) {
  const context = useContext(Cards);
  const widget = context && locate(context.board.widgets, String(id))?.widget;
  if (!context || !widget) return null;
  if (isGroup(widget))
    return (
      <GroupCard
        widget={widget}
        board={context.board}
        current={widget.id === context.picked}
        onPick={context.onPick}
        onKeys={context.onKeys}
      />
    );
  return (
    <WidgetCard
      widget={widget}
      board={context.board}
      current={widget.id === context.picked}
      stacked={false}
      onPick={context.onPick}
      onConfigure={context.onConfigure}
      onKeys={context.onKeys}
    />
  );
}

const CELLS = { Cell } as ComponentMap;

/**
 * The board on gridstack. Other widgets move only once the dragged one covers more than half of them,
 * a widget dropped onto one of the same size swaps with it, and in free placement the ones pushed aside
 * slide back when it moves away. The grid owns positions while someone drags; every change it reports
 * is one undoable step, and anything else (undo, cancel, adding) is drawn back into the grid.
 */
// What each grid takes when something is dragged onto it: the board takes widgets from the Add list
// and from groups; a group takes them too, but never another group.
const ontoBoard = (element: Element) =>
  element.hasAttribute('data-kind') || element.classList.contains('grid-stack-item');
const intoGroup = (element: Element) =>
  element.hasAttribute('data-kind')
    ? element.getAttribute('data-kind') !== GROUP
    : element.classList.contains('grid-stack-item') && !element.classList.contains('board-group-item');

/** After its widgets moved or resized, a group's narrowest width follows them. */
function refitGroupMin(grid: Grid | undefined) {
  const parent = grid?.parentGridNode;
  if (!grid || !parent?.el || !parent.grid) return;
  const reach = Math.max(1, ...grid.engine.nodes.map((node) => (node.x ?? 0) + (node.w ?? 1)));
  if (parent.minW !== reach) parent.grid.update(parent.el, { minW: reach });
}

/** What the grid draws: the board as it is while arranging, else with folded groups' room given back. */
const shownOf = (board: BoardState) => (board.editing ? board.widgets : collapsedLayout(board.widgets));

/** The board's widgets as gridstack nodes: where each sits, its size limits, and the cell that draws it. */
function nodesOf(board: BoardState, widgets: readonly HomeWidget[] = shownOf(board)): GridStackWidget[] {
  return widgets.map((widget) => {
    const kind = board.kindOf(widget.kind);
    const limit = kind ? limitsFor(kind, board.columns, board.base) : undefined;
    const node: GridStackWidget = {
      id: widget.id,
      x: widget.x,
      y: widget.y,
      w: widget.w,
      h: widget.h,
      ...limit,
      component: 'Cell',
      props: { id: widget.id },
    } as GridStackWidget;
    if (!isGroup(widget)) return node;
    // Folded (outside edit mode): one row, its title bar; its widgets are hidden with it.
    if (isCollapsed(widget) && !board.editing)
      return {
        ...node,
        h: 1,
        minH: 1,
        sizeToContent: false,
        class: 'board-group-item',
        subGridOpts: {
          children: nodesOf(board, widget.children ?? []),
          column: 'auto',
          layout: 'none',
          minRow: 1,
          class: 'board-subgrid',
          acceptWidgets: intoGroup,
        },
      } as GridStackWidget;
    // A group is as tall as its title and its widgets (sizeToContent); its grid has as many columns
    // as the group is wide, so a widget is the same size in it as on the board. Resizing the group
    // leaves its widgets where they are and as big as they are ('none'), and it never gets narrower
    // than the widgets in it.
    return {
      ...node,
      minW: groupMinW(widget, node.minW),
      sizeToContent: true,
      class: 'board-group-item',
      subGridOpts: {
        children: nodesOf(board, widget.children ?? []),
        column: 'auto',
        layout: 'none',
        minRow: 1,
        class: 'board-subgrid',
        acceptWidgets: intoGroup,
      },
    };
  });
}

/**
 * A group grows and shrinks to fit its widgets, but not while a widget is being dragged: it would grow
 * under a widget dragged down through it, and the widget could never leave it that way. It fits its
 * widgets again as soon as the drag ends.
 */
const heldGroups = new Set<GridItemHTMLElement>();
Grid.resizeToContentCB = (element: GridItemHTMLElement) => {
  const node = element.gridstackNode;
  // A group whose grid is not made yet (it is being added) has nothing to measure.
  if (node?.subGridOpts && !node.subGrid) return;
  if (DDManager.dragElement) {
    heldGroups.add(element);
    return;
  }
  node?.grid?.resizeToContent(element);
};
const fitHeldGroups = () =>
  window.setTimeout(() => {
    for (const element of heldGroups) if (element.isConnected) element.gridstackNode?.grid?.resizeToContent(element);
    heldGroups.clear();
  }, 0);
if (typeof document !== 'undefined') {
  document.addEventListener('mouseup', fitHeldGroups, true);
  document.addEventListener('touchend', fitHeldGroups, true);
}

/** Which grid each widget is in now: '' for the board, else its group's id. */
function membersOf(grid: Grid) {
  const found = new Map<string, string>();
  for (const node of grid.engine.nodes) {
    found.set(String(node.id), '');
    for (const child of node.subGrid?.engine.nodes ?? []) found.set(String(child.id), String(node.id));
  }
  return found;
}

const membersWanted = (widgets: readonly HomeWidget[]) => {
  const found = new Map<string, string>();
  for (const widget of widgets) {
    found.set(widget.id, '');
    for (const child of widget.children ?? []) found.set(child.id, widget.id);
  }
  return found;
};

const sameMembers = (a: Map<string, string>, b: Map<string, string>) =>
  a.size === b.size && [...a].every(([id, group]) => b.get(id) === group);

/** The group a grid belongs to (its id), or undefined for the board itself. */
const groupOfGrid = (grid: Grid | undefined) => {
  const parent = grid?.parentGridNode;
  return parent ? String(parent.id) : undefined;
};

/** Every grid on the board: the board's own, then each group's. */
const allGrids = (grid: Grid) => [grid, ...grid.engine.nodes.flatMap((node) => (node.subGrid ? [node.subGrid] : []))];

export function GridBoard({ board }: { board: BoardState }) {
  const { row, gap } = useSpacing();
  const handle = useRef<GridStackHandle>(null);
  // Changes the grid reports while it is being redrawn from the board are not the person's.
  const redrawing = useRef(false);
  const latest = useRef(board);
  useLayoutEffect(() => {
    latest.current = board;
  });
  const { placement, editing, revision, tidyRequest } = board;

  // Read once: from then on the grid is told about changes, never rebuilt.
  const [options] = useState<GridStackOptions>(() => ({
    column: board.columns,
    // Spacing follows the person's density; the board draws a new grid when it changes (Board.tsx).
    cellHeight: row + gap,
    margin: gap / 2,
    staticGrid: !board.editing,
    mode: board.placement === 'gravity' ? 'top' : 'float',
    // The page scrolls under a dragged widget by the pointer alone (dragScroll.ts), not gridstack's way.
    draggable: { handle: '.widget-head', cancel: 'button, a, input, select, textarea', scroll: false },
    resizable: { handles: 'e,se,s' },
    engineClass: SwappingEngine,
    // Widgets dragged in from the Add list (AddList) or out of a group; see `added` below.
    acceptWidgets: ontoBoard,
    children: nodesOf(board),
  }));

  const grid = () => handle.current?.getGrid() ?? null;

  useEffect(() => {
    grid()?.setStatic(!editing);
  }, [editing]);

  useEffect(() => {
    const current = grid();
    if (current) for (const each of allGrids(current)) each.mode(placement === 'gravity' ? 'top' : 'float');
  }, [placement]);

  // Undo, redo, cancel, adding and removing: the grid takes the board as it now is. When a widget is
  // in a different grid than before (Undo after dragging it into a group), the grid is drawn afresh.
  const drawn = useRef(revision);
  useEffect(() => {
    const current = grid();
    if (!current || drawn.current === revision) return;
    drawn.current = revision;
    const now = latest.current;
    redrawing.current = true;
    try {
      current.batchUpdate();
      if (current.getColumn() !== now.columns) current.column(now.columns, 'none');
      if (!sameMembers(membersOf(current), membersWanted(now.widgets))) current.removeAll(true);
      current.load(nodesOf(now), true);
      current.batchUpdate(false);
    } finally {
      redrawing.current = false;
    }
  }, [revision]);

  // Folding or unfolding a group outside edit mode, and starting or ending edit mode while one is
  // folded: the grid takes the layout as Home now shows it (every widget slides to its place).
  const folded = board.editing
    ? ''
    : board.widgets
        .filter(isCollapsed)
        .map((widget) => widget.id)
        .join(',');
  const foldedDrawn = useRef(folded);
  useEffect(() => {
    const current = grid();
    if (!current || foldedDrawn.current === folded) return;
    foldedDrawn.current = folded;
    redrawing.current = true;
    try {
      // Same widgets, new places and heights: gridstack moves each one (animated), nothing is redrawn.
      // It handles one change at a time and pushes aside whatever is in the way, so the order matters:
      // first what shrinks or moves up, top first (into room already freed), then what grows or moves
      // down, bottom first (into room already left). Neither order ever lands on another widget.
      const at = new Map(current.engine.nodes.map((node) => [String(node.id), node]));
      const up: [GridStackNode, GridStackWidget][] = [];
      const down: [GridStackNode, GridStackWidget][] = [];
      for (const wanted of nodesOf(latest.current)) {
        const node = at.get(String(wanted.id));
        if (!node?.el) continue;
        const rising = (wanted.y ?? 0) <= (node.y ?? 0) && (wanted.h ?? 1) <= (node.h ?? 1);
        (rising ? up : down).push([node, wanted]);
      }
      up.sort(([a], [b]) => (a.y ?? 0) - (b.y ?? 0));
      down.sort(([, a], [, b]) => (b.y ?? 0) - (a.y ?? 0));
      current.batchUpdate();
      for (const [node, wanted] of [...up, ...down])
        if (node.el)
          current.update(node.el, {
            x: wanted.x,
            y: wanted.y,
            w: wanted.w,
            h: wanted.h,
            minH: wanted.minH,
            sizeToContent: wanted.sizeToContent,
          });
      current.batchUpdate(false);
    } finally {
      redrawing.current = false;
    }
  }, [folded]);

  // Tidy up: every widget moves straight up as far as it goes, closing the gaps but never changing
  // columns (one undoable step). Packing to the top for a moment does exactly that, in groups too.
  const tidied = useRef(tidyRequest);
  useEffect(() => {
    if (tidied.current === tidyRequest) return;
    tidied.current = tidyRequest;
    const current = grid();
    if (current) for (const each of allGrids(current)) each.mode('top').mode('float');
  }, [tidyRequest]);

  // The board's grid and each group's report here (gridstack sends a group's events to the board).
  // Each report is one list: the board's, or one group's.
  const report = useCallback((_event: Event, changed: GridStackNode[]) => {
    if (redrawing.current || !latest.current.editing) return;
    const lists = new Map<string | undefined, Spot[]>();
    const grids = new Set<Grid>();
    for (const node of changed) {
      if (node.id === undefined || !node.grid) continue;
      const group = groupOfGrid(node.grid);
      const spot = { id: String(node.id), x: node.x ?? 0, y: node.y ?? 0, w: node.w ?? 1, h: node.h ?? 1 };
      lists.set(group, [...(lists.get(group) ?? []), spot]);
      if (group !== undefined) grids.add(node.grid);
    }
    for (const [group, spots] of lists) latest.current.place(spots, true, group);
    for (const each of grids) refitGroupMin(each);
  }, []);

  // Something arrived in a grid. From the Add list, gridstack drops a stand-in where it landed: the
  // board adds the real widget there and the stand-in goes. A widget dragged into a group, out of one
  // or between two moves there. Both join the step the drag already made (one Undo takes it back).
  const added = useCallback((_event: Event, nodes: GridStackNode[]) => {
    const now = latest.current;
    if (redrawing.current || !now.editing) return;
    for (const node of nodes) {
      const id = String(node.id ?? '');
      const target = node.grid;
      const group = groupOfGrid(target);
      if (id.startsWith('drop:')) {
        const kind = now.kinds.find((item) => item.kind === id.slice(5));
        const at = { x: node.x ?? 0, y: node.y ?? 0 };
        // After gridstack has finished the drop it is reporting.
        queueMicrotask(() => {
          if (node.el) target?.removeWidget(node.el, true, false);
          if (kind && latest.current.editing) latest.current.add(kind, at, true, group);
        });
        continue;
      }
      const found = locate(now.widgets, id);
      if (found && found.group?.id !== group)
        now.move(id, group, { x: node.x ?? 0, y: node.y ?? 0, w: node.w ?? 1, h: node.h ?? 1 }, true);
    }
    // A widget joined one group and may have left another: both groups' narrowest widths follow.
    const root = handle.current?.getGrid();
    if (root) for (const each of allGrids(root).slice(1)) refitGroupMin(each);
  }, []);

  return (
    <GridStack
      ref={handle}
      options={options}
      components={CELLS}
      onChange={report}
      onAdded={added}
      className="board-grid"
    />
  );
}
