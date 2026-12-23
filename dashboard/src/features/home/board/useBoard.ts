import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'sonner';
import {
  api,
  deleteApi,
  type HomeBoard,
  type HomeBoardLook,
  type HomeBoardTab,
  type HomeBoardTabs,
  type HomeWidget,
  type HomeWidgetKind,
  postApi,
  postJsonApi,
  putJsonApi,
} from '../../../api';
import { errorText } from '../../../lib/format';
import { useApi } from '../../../lib/useApi';

export type Widget = HomeWidget;
export type WidgetKind = HomeWidgetKind;
/** free: widgets stay where they are put (gaps allowed); gravity: they pack to the top. */
export type Placement = HomeBoard['placement'];
export type Look = Required<HomeBoardLook>;
const lookOf = (look?: HomeBoardLook): Look => ({ ...PLAIN_LOOK, ...look });

/** A board's look before the server says otherwise: the theme's backdrop and tiles. */
export const PLAIN_LOOK: Look = {
  background: 'theme',
  gradient: 'aurora',
  picture: '',
  album: '',
  blur: 0,
  dim: 20,
  see_through: 0,
  tile: 'theme',
};

// Ids are lowercase letters, digits and dashes (an app's kind, "app:widget", has a colon).
const newId = (kind: string) =>
  `${kind.replace(/[^a-z0-9-]/g, '-').slice(0, 30)}-${Math.random().toString(16).slice(2, 8)}`;
const BASE = 12;
// Undo remembers this many steps of one editing session.
const HISTORY = 100;
// The grid reports one drag as a few changes in a row (the widget, the ones it pushed, the group it
// left): changes this close together join one step.
const JOINED = 300;
// Outside arranging, a change is saved right away; typing (a widget's name) waits for a short pause.
const TYPING = 500;

/** A board route's address: the board's own machine and, when given, its tab (``?machine=&tab=``). */
export function boardPath(route: string, machine: string, tab = '') {
  const query = new URLSearchParams();
  if (machine) query.set('machine', machine);
  if (tab) query.set('tab', tab);
  return `/api/v1/home/${route}${query.size ? `?${query}` : ''}`;
}

/** A width written for the kinds' 12-column grid, on a board of `columns`. */
export function scaled(width: number, columns: number, base = BASE, up = false) {
  const exact = (width * columns) / base;
  return Math.max(1, Math.min(columns, up ? Math.ceil(exact) : Math.round(exact)));
}

/** A kind's size limits on a board of `columns` (the server's ``home_board.limits``). */
export function limitsFor(kind: WidgetKind, columns: number, base = BASE) {
  return {
    minW: scaled(kind.min_w, columns, base, true),
    maxW: scaled(kind.max_w, columns, base),
    minH: kind.min_h,
    maxH: kind.max_h,
  };
}

export interface Box {
  x: number;
  y: number;
  w: number;
  h: number;
}

export const overlaps = (a: Box, b: Box) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;

/** The first space, row by row from the top, where a w×h widget fits without covering another. */
export function firstFree(widgets: readonly Box[], w: number, h: number, columns: number) {
  for (let y = 0; ; y += 1) {
    for (let x = 0; x + w <= columns; x += 1) {
      const spot = { x, y, w, h };
      if (!widgets.some((other) => overlaps(other, spot))) return spot;
    }
  }
}

/** A group: a titled card holding widgets on a small grid of its own (``children``). */
export const GROUP = 'group';
export const isGroup = (widget: Pick<Widget, 'kind'>) => widget.kind === GROUP;
/** A group's name, shown in its title bar. */
export const groupTitle = (widget: Widget) => String((widget.settings as { title?: string }).title || 'Group');
// The group's title takes one row; an empty group keeps one row to drop widgets into.
const GROUP_MIN_H = 2;

/** A widget wherever it is: on the board, or in a group (then `group` is that group). */
export function locate(widgets: readonly Widget[], id: string): { widget: Widget; group?: Widget } | undefined {
  for (const widget of widgets) {
    if (widget.id === id) return { widget };
    const child = widget.children?.find((item) => item.id === id);
    if (child) return { widget: child, group: widget };
  }
  return undefined;
}

/** Every widget on the board, the ones in groups included. */
export const everyWidget = (widgets: readonly Widget[]) =>
  widgets.flatMap((widget) => [widget, ...(widget.children ?? [])]);

/** A group's height: its title row, then as far down as its widgets reach. */
export const groupHeight = (children: readonly Box[]) =>
  Math.max(GROUP_MIN_H, 1 + Math.max(0, ...children.map((child) => child.y + child.h)));

/** A group shows only its title bar, and the widgets below it move up while it stays that way. */
export const isCollapsed = (widget: Widget) =>
  isGroup(widget) && (widget.settings as { collapsed?: boolean }).collapsed === true;

/**
 * The board as Home draws it outside edit mode: each collapsed group one row tall, and every widget
 * moved up as far as the rows it freed allow, top first, without touching another. A widget can always
 * fall back to its own place (nothing moved there, as everything only moved up), so nothing overlaps,
 * and expanding the group puts every widget back where it was.
 */
export function collapsedLayout(widgets: readonly Widget[]): Widget[] {
  if (!widgets.some(isCollapsed)) return [...widgets];
  const sorted = [...widgets].sort((a, b) => a.y - b.y || a.x - b.x);
  const settled: Widget[] = [];
  for (const widget of sorted) {
    const own = isCollapsed(widget) ? { ...widget, h: 1 } : widget;
    let y = own.y;
    while (y > 0 && !settled.some((other) => overlaps(other, { ...own, y: y - 1 }))) y -= 1;
    settled.push({ ...own, y });
  }
  const at = new Map(settled.map((widget) => [widget.id, widget]));
  return widgets.map((widget) => at.get(widget.id) ?? widget);
}

/** Widgets that the `fixed` ones now cover move down, as far as they must; so does anything they then cover. */
function pushedAside(widgets: Widget[], ...fixed: string[]): Widget[] {
  const settled = widgets.filter((widget) => fixed.includes(widget.id));
  const rest = widgets.filter((widget) => !fixed.includes(widget.id)).sort((a, b) => a.y - b.y || a.x - b.x);
  for (const widget of rest) {
    let spot = widget;
    while (settled.some((other) => overlaps(other, spot))) spot = { ...spot, y: spot.y + 1 };
    settled.push(spot);
  }
  const at = new Map(settled.map((widget) => [widget.id, widget]));
  return widgets.map((widget) => at.get(widget.id) ?? widget);
}

/**
 * The board with one list of widgets changed: the board's own (no `group`), or a group's. A group
 * then takes the height its widgets need, and whatever it now covers moves down.
 */
function changeList(widgets: Widget[], group: string | undefined, change: (list: Widget[]) => Widget[]): Widget[] {
  if (!group) return change(widgets);
  let grown = false;
  const next = widgets.map((widget) => {
    if (widget.id !== group) return widget;
    const children = change(widget.children ?? []);
    const h = groupHeight(children);
    grown = h > widget.h;
    return { ...widget, children, h };
  });
  return grown ? pushedAside(next, group) : next;
}

/**
 * One widget in a new size: it keeps its corner when it can, the widgets it now covers line up in the
 * rows right under it, from the left, and everything below makes room.
 */
export function resized(widgets: Widget[], id: string, size: { w: number; h: number }, columns: number): Widget[] {
  const old = widgets.find((widget) => widget.id === id);
  if (!old) return widgets;
  const w = Math.min(columns, size.w);
  const next = { ...old, w, h: size.h, x: Math.max(0, Math.min(columns - w, old.x)) };
  const covered = widgets
    .filter((widget) => widget.id !== id && overlaps(widget, next))
    .sort((a, b) => a.y - b.y || a.x - b.x);
  const under: Widget[] = [];
  for (const widget of covered) {
    const spot = firstFree(under, widget.w, widget.h, columns);
    under.push({ ...widget, x: spot.x, y: spot.y });
  }
  const at = new Map(under.map((widget) => [widget.id, { ...widget, y: widget.y + next.y + next.h }]));
  return pushedAside(
    widgets.map((widget) => (widget.id === id ? next : (at.get(widget.id) ?? widget))),
    id,
    ...at.keys(),
  );
}

/** Every widget moved up as far as it goes, top first: what gravity keeps true. */
function packed(widgets: Widget[]): Widget[] {
  const settled: Widget[] = [];
  for (const widget of [...widgets].sort((a, b) => a.y - b.y || a.x - b.x)) {
    let y = widget.y;
    while (y > 0 && !settled.some((other) => overlaps(other, { ...widget, y: y - 1 }))) y -= 1;
    settled.push({ ...widget, y });
  }
  const at = new Map(settled.map((widget) => [widget.id, widget]));
  return widgets.map((widget) => at.get(widget.id) ?? widget);
}

/** Widgets in the order a phone shows them: the person's own, else the computer's, top-left first. */
export const phoneOrder = <T extends Pick<Widget, 'x' | 'y' | 'phone_order'>>(widgets: readonly T[]): T[] =>
  [...widgets].sort((a, b) => (a.phone_order ?? Infinity) - (b.phone_order ?? Infinity) || a.y - b.y || a.x - b.x || 0);

/** How many columns a list of widgets has: the board's, or a group's width. */
const columnsOf = (draft: Draft, group?: string) =>
  group ? (draft.widgets.find((widget) => widget.id === group)?.w ?? draft.columns) : draft.columns;

const withNewIds = (widget: Widget): Widget => ({
  ...widget,
  id: newId(widget.kind),
  children: widget.children?.map((child) => ({ ...child, id: newId(child.kind) })),
});

export interface Draft {
  columns: number;
  placement: Placement;
  widgets: Widget[];
  look: Look;
}

/** Where each widget is: what the grid reports after a move or resize. */
export interface Spot extends Box {
  id: string;
}

interface Editor {
  draft: Draft | null;
  past: Draft[];
  future: Draft[];
  /** Bumped whenever the grid must be redrawn from this state (undo, cancel, add…), never after a drag. */
  revision: number;
  /** When the last step was taken (performance.now()), for joining a drag's reports into one step. */
  stamp: number;
}

/**
 * The signed-in person's board. Edit mode works on a copy: Done saves it, Cancel drops it, so a
 * half-made arrangement never reaches the server or another screen. Every change while editing can be
 * undone and redone. Home opens on the board the person had open last, on any device (the server
 * remembers it).
 */
export function useBoard() {
  // One set of boards on every machine (the home machine's): choosing a machine changes what the
  // machine widgets show, never which boards are there.
  const machine = '';
  const [chosen, setChosen] = useState({ machine, tab: '' });
  const tab = chosen.machine === machine ? chosen.tab : '';
  const setTabState = useCallback((next: string) => setChosen({ machine, tab: next }), [machine]);
  const { data, error, loading, reload } = useApi<HomeBoard>(boardPath('board', machine, tab));
  // Outside arranging, a change (a size, a setting, a widget added or removed) is drawn at once and
  // saved right behind it: this is the board as changed, until the saved one is back.
  const [changing, setChanging] = useState<Draft | null>(null);
  const shownTab = data?.tab ?? '';
  const [editor, setEditor] = useState<Editor>({ draft: null, past: [], future: [], revision: 0, stamp: 0 });
  const [saving, setSaving] = useState(false);
  // Asks the grid to pack every widget up; the grid reports the result as one undoable step.
  const [tidyRequest, setTidyRequest] = useState(0);
  const { draft } = editor;
  const editing = draft !== null;
  const stored: Draft = useMemo(
    () => ({
      columns: data?.columns ?? BASE,
      placement: data?.placement ?? 'free',
      widgets: data?.widgets ?? [],
      look: lookOf(data?.look),
    }),
    [data],
  );
  const saved = changing ?? stored;
  const current = draft ?? saved;
  // Whether leaving edit mode would lose anything: undone back to the start counts as unchanged.
  const changed = useMemo(
    () => draft !== null && editor.past.length > 0 && JSON.stringify(draft) !== JSON.stringify(saved),
    [draft, saved, editor.past.length],
  );
  const savedWidgets = useMemo(() => data?.widgets ?? [], [data]);
  const base = data?.base_columns ?? BASE;
  const kinds = useMemo(() => data?.kinds ?? [], [data]);

  const kindOf = useCallback((kind: string) => kinds.find((item) => item.kind === kind), [kinds]);

  /**
   * One undoable change. `redraw`: the grid must take the new state (it did not make the change itself).
   * `amend`: a report from the grid, which joins the step taken just before it when that was part of the
   * same drag (a widget dropped in, and the ones it pushed aside), so one Undo takes back both.
   */
  const arrange = useCallback((change: (draft: Draft) => Draft | null, redraw = true, amend = false) => {
    setEditor((state) => {
      if (state.draft === null) return state;
      const next = change(state.draft);
      if (next === null || next === state.draft) return state;
      const now = performance.now();
      const joins = amend && state.past.length > 0 && now - state.stamp < JOINED;
      return {
        draft: next,
        past: joins ? state.past : [...state.past, state.draft].slice(-HISTORY),
        future: [],
        revision: redraw ? state.revision + 1 : state.revision,
        stamp: now,
      };
    });
  }, []);

  // What is waiting to be saved, and the saves on their way, one after another.
  const waiting = useRef<Draft | null>(null);
  const timer = useRef(0);
  const sending = useRef<Promise<unknown>>(Promise.resolve());
  const send = useCallback(() => {
    window.clearTimeout(timer.current);
    sending.current = sending.current.then(async () => {
      const next = waiting.current;
      if (!next) return;
      let kept = true;
      try {
        await putJsonApi<HomeBoard>(boardPath('board', machine), { ...next, tab: shownTab });
        await reload();
      } catch (cause) {
        kept = false;
        toast.error(`That was not saved: ${errorText(cause)}`);
      }
      // Something newer changed meanwhile: its own save follows, and the board stays as it shows.
      if (waiting.current !== next) return;
      waiting.current = null;
      setChanging(null);
      if (!kept) setEditor((state) => ({ ...state, revision: state.revision + 1 }));
    });
    return sending.current;
  }, [reload, shownTab, machine]);
  const latestSend = useRef(send);
  useLayoutEffect(() => {
    latestSend.current = send;
  });
  // Leaving Home while a name was just typed: it is saved on the way out.
  useEffect(() => () => void (waiting.current && latestSend.current()), []);

  /** The board now, for a change that offers Undo. */
  const latestBoard = useRef<Draft>(current);
  useLayoutEffect(() => {
    latestBoard.current = current;
  });
  const loaded = Boolean(data);
  const commit = useCallback(
    (change: (draft: Draft) => Draft | null, redraw = true, amend = false, typing = false) => {
      if (editing) {
        arrange(change, redraw, amend);
        return;
      }
      if (!loaded) return;
      const before = waiting.current ?? latestBoard.current;
      const next = change(before);
      if (next === null || next === before) return;
      waiting.current = next;
      setChanging(next);
      if (redraw) setEditor((state) => ({ ...state, revision: state.revision + 1 }));
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => void latestSend.current(), typing ? TYPING : 0);
    },
    [editing, arrange, loaded],
  );

  const startEditing = useCallback(
    () => setEditor((state) => ({ ...state, draft: saved, past: [], future: [] })),
    [saved],
  );
  const cancel = useCallback(
    () => setEditor((state) => ({ ...state, draft: null, past: [], future: [], revision: state.revision + 1 })),
    [],
  );
  const undo = useCallback(
    () =>
      setEditor((state) =>
        state.draft === null || !state.past.length
          ? state
          : {
              ...state,
              draft: state.past[state.past.length - 1],
              past: state.past.slice(0, -1),
              future: [state.draft, ...state.future],
              revision: state.revision + 1,
            },
      ),
    [],
  );
  const redo = useCallback(
    () =>
      setEditor((state) =>
        state.draft === null || !state.future.length
          ? state
          : {
              ...state,
              draft: state.future[0],
              past: [...state.past, state.draft],
              future: state.future.slice(1),
              revision: state.revision + 1,
            },
      ),
    [],
  );

  /** A new widget in the first free space, in the size and with the settings chosen for it. */
  const add = useCallback(
    (kind: WidgetKind, { size, settings }: { size?: { w: number; h: number }; settings?: object } = {}) => {
      const id = newId(kind.kind);
      commit((draft) => {
        const w = Math.min(draft.columns, size?.w ?? scaled(kind.w, draft.columns, base));
        const h = isGroup(kind) ? groupHeight([]) : (size?.h ?? kind.h);
        const widget: Widget = {
          id,
          kind: kind.kind,
          x: 0,
          y: 0,
          w,
          h,
          hide_on_phone: false,
          settings: (isGroup(kind) ? { title: 'Group', ...settings } : { ...settings }) as Widget['settings'],
          ...(isGroup(kind) ? { children: [] } : {}),
        };
        return {
          ...draft,
          widgets: [...draft.widgets, { ...widget, ...firstFree(draft.widgets, w, h, draft.columns) }],
        };
      });
      return id;
    },
    [commit, base],
  );
  /** A copy with the same settings (a group's widgets too), in the first free space beside it. */
  const duplicate = useCallback(
    (id: string) =>
      commit((draft) => {
        const found = locate(draft.widgets, id);
        if (!found) return null;
        const { widget: source, group } = found;
        const columns = columnsOf(draft, group?.id);
        return {
          ...draft,
          widgets: changeList(draft.widgets, group?.id, (list) => [
            ...list,
            { ...withNewIds(source), ...firstFree(list, source.w, source.h, columns) },
          ]),
        };
      }),
    [commit],
  );
  /** Gone from the board. A group goes, but its widgets stay where they were, on the board itself. */
  const remove = useCallback(
    (id: string) =>
      commit((draft) => {
        const found = locate(draft.widgets, id);
        if (!found) return null;
        const { widget, group } = found;
        if (group)
          return {
            ...draft,
            widgets: changeList(draft.widgets, group.id, (list) => list.filter((item) => item.id !== id)),
          };
        const released = (widget.children ?? []).map((child) => ({
          ...child,
          x: widget.x + child.x,
          y: widget.y + 1 + child.y,
        }));
        return { ...draft, widgets: [...draft.widgets.filter((item) => item.id !== id), ...released] };
      }),
    [commit],
  );
  const update = useCallback(
    (id: string, patch: Partial<Widget>) =>
      commit(
        (draft) => {
          const found = locate(draft.widgets, id);
          if (!found) return null;
          return {
            ...draft,
            widgets: changeList(draft.widgets, found.group?.id, (list) =>
              list.map((item) => (item.id === id ? { ...item, ...patch } : item)),
            ),
          };
        },
        ['x', 'y', 'w', 'h'].some((key) => key in patch),
        false,
        'title' in patch || 'settings' in patch,
      ),
    [commit],
  );
  /** A size chosen by name (``resized``). */
  const resize = useCallback(
    (id: string, size: { w: number; h: number }) =>
      commit((draft) => {
        const found = locate(draft.widgets, id);
        if (!found) return null;
        const columns = columnsOf(draft, found.group?.id);
        const widgets = changeList(draft.widgets, found.group?.id, (list) => {
          const next = resized(list, id, size, columns);
          return draft.placement === 'gravity' ? packed(next) : next;
        });
        return { ...draft, widgets };
      }),
    [commit],
  );
  /** The phone's own order: these widgets (the board's, or one group's), first to last. */
  const orderOnPhone = useCallback(
    (ids: readonly string[], group?: string) =>
      commit((draft) => {
        const at = new Map(ids.map((id, index) => [id, index]));
        return {
          ...draft,
          widgets: changeList(draft.widgets, group, (list) =>
            list.map((item) => (at.has(item.id) ? { ...item, phone_order: at.get(item.id) } : item)),
          ),
        };
      }, false),
    [commit],
  );
  /** The grid's arrangement after a drag, a resize or tidying up: of the board, or of one group's widgets. */
  const place = useCallback(
    (spots: readonly Spot[], amend = false, group?: string) =>
      commit(
        (draft) => {
          const at = new Map(spots.map((spot) => [spot.id, spot]));
          let moved = false;
          const widgets = changeList(draft.widgets, group, (list) =>
            list.map((item) => {
              const spot = at.get(item.id);
              if (!spot || (spot.x === item.x && spot.y === item.y && spot.w === item.w && spot.h === item.h))
                return item;
              moved = true;
              // A group's height follows its widgets, whatever the grid measured.
              return { ...item, x: spot.x, y: spot.y, w: spot.w, h: isGroup(item) ? item.h : spot.h };
            }),
          );
          return moved ? { ...draft, widgets } : null;
        },
        false,
        amend,
      ),
    [commit],
  );
  /** A widget dragged into a group, out of one, or between two: it sits at `spot` in its new place. */
  const move = useCallback(
    (id: string, to: string | undefined, spot: Box, amend = false) =>
      commit(
        (draft) => {
          const found = locate(draft.widgets, id);
          if (!found || (to && isGroup(found.widget))) return null;
          const columns = columnsOf(draft, to);
          const w = Math.min(columns, spot.w);
          const moved = { ...found.widget, ...spot, w, x: Math.max(0, Math.min(columns - w, spot.x)) };
          const without = changeList(draft.widgets, found.group?.id, (list) => list.filter((item) => item.id !== id));
          return { ...draft, widgets: changeList(without, to, (list) => [...list, moved]) };
        },
        false,
        amend,
      ),
    [commit],
  );
  /** A finer or coarser grid: every widget keeps its place and its share of the width. */
  const setColumns = useCallback(
    (next: number) =>
      commit((draft) => {
        if (next === draft.columns) return null;
        const ratio = next / draft.columns;
        return {
          ...draft,
          columns: next,
          widgets: draft.widgets.map((item) => {
            const fit = (widget: Widget, columns: number) => {
              const kind = kinds.find((value) => value.kind === widget.kind);
              const limit = kind ? limitsFor(kind, next, base) : { minW: 1, maxW: next };
              const w = Math.min(columns, Math.max(limit.minW, Math.min(limit.maxW, Math.round(widget.w * ratio))));
              return { ...widget, w, x: Math.max(0, Math.min(columns - w, Math.round(widget.x * ratio))) };
            };
            const placed = fit(item, next);
            return placed.children
              ? { ...placed, children: placed.children.map((child) => fit(child, placed.w)) }
              : placed;
          }),
        };
      }),
    [commit, kinds, base],
  );
  const setPlacement = useCallback(
    (placement: Placement) => commit((draft) => (placement === draft.placement ? null : { ...draft, placement })),
    [commit],
  );

  const save = useCallback(async () => {
    if (draft === null) return true;
    setSaving(true);
    try {
      await sending.current;
      await putJsonApi<HomeBoard>(boardPath('board', machine), { ...draft, tab: shownTab });
      await reload();
      setEditor((state) => ({ ...state, draft: null, past: [], future: [], revision: state.revision + 1 }));
      return true;
    } catch (cause) {
      toast.error(`Your page was not saved: ${errorText(cause)}`);
      return false;
    } finally {
      setSaving(false);
    }
  }, [draft, reload, shownTab, machine]);

  /** Back to where this board started. While arranging that is one more step, which Undo takes back. */
  const reset = useCallback(async () => {
    try {
      const fresh = await deleteApi<HomeBoard>(boardPath('board', machine, shownTab));
      await reload();
      const next = {
        columns: fresh.columns,
        placement: fresh.placement,
        widgets: fresh.widgets,
        look: lookOf(fresh.look),
      };
      if (editing) commit(() => next);
      else setEditor((state) => ({ ...state, revision: state.revision + 1 }));
      return true;
    } catch (cause) {
      toast.error(`The page was not reset: ${errorText(cause)}`);
      return false;
    }
  }, [reload, commit, editing, shownTab, machine]);

  /**
   * Change part of one widget's settings right on it (a group folded, the chat the Ask widget uses,
   * the Search widget's mode), so the choice follows the person to every device.
   */
  const setSetting = useCallback(
    (id: string, patch: Record<string, unknown>) =>
      commit((current) => {
        const found = locate(current.widgets, id);
        if (!found) return null;
        const settings = { ...found.widget.settings, ...patch } as Widget['settings'];
        return {
          ...current,
          widgets: changeList(current.widgets, found.group?.id, (list) =>
            list.map((item) => (item.id === id ? { ...item, settings } : item)),
          ),
        };
      }, false),
    [commit],
  );

  /** Put the board back as it was (Undo after a change made outside arranging). */
  const restore = useCallback((before: Draft) => commit(() => before), [commit]);

  /** Take a widget to another of the person's boards, in its first free space there. */
  const sendTo = useCallback(
    async (id: string, target: string) => {
      const found = locate(latestBoard.current.widgets, id);
      if (!found) return false;
      try {
        const other = await api<HomeBoard>(boardPath('board', machine, target));
        const w = scaled(found.widget.w, other.columns, latestBoard.current.columns);
        const moved = { ...withNewIds(found.widget), ...firstFree(other.widgets, w, found.widget.h, other.columns) };
        await putJsonApi<HomeBoard>(boardPath('board', machine), {
          columns: other.columns,
          placement: other.placement,
          widgets: [...other.widgets, { ...moved, phone_order: null }],
          tab: target,
        });
      } catch (cause) {
        toast.error(`It was not moved: ${errorText(cause)}`);
        return false;
      }
      remove(id);
      return true;
    },
    [remove, machine],
  );

  /** Take the new ready-made layout for this board, or keep the person's own; not asked again. */
  const answerLayout = useCallback(
    async (use: boolean) => {
      const before = latestBoard.current;
      try {
        await postJsonApi<HomeBoard>(boardPath('board/layout', machine), { tab: shownTab, use });
        await reload();
        if (!use) return;
        setEditor((state) => ({ ...state, revision: state.revision + 1 }));
        toast.success('This page has the new layout.', { action: { label: 'Undo', onClick: () => restore(before) } });
      } catch (cause) {
        toast.error(`The page was not changed: ${errorText(cause)}`);
      }
    },
    [reload, restore, shownTab, machine],
  );

  /** Show another of the person's boards. While arranging, this board is saved first and arranging goes on there. */
  const switchTab = useCallback(
    async (id: string) => {
      if (id === (shownTab || tab)) return;
      const arranging = draft !== null;
      if (arranging && !(await save())) return;
      await sending.current;
      setTabState(id);
      // Remembered with the person, so Home opens on it next time; only a convenience if it fails.
      putJsonApi(boardPath('board/shown', machine), { tab: id }).catch(() => undefined);
      if (!arranging) return;
      try {
        const next = await api<HomeBoard>(boardPath('board', machine, id));
        setEditor((state) => ({
          ...state,
          draft: { columns: next.columns, placement: next.placement, widgets: next.widgets, look: lookOf(next.look) },
          past: [],
          future: [],
          revision: state.revision + 1,
        }));
      } catch (cause) {
        toast.error(`That page could not be opened for arranging: ${errorText(cause)}`);
      }
    },
    [shownTab, tab, draft, save, machine, setTabState],
  );

  /** Rename, reorder, add or remove boards: the whole list, in order (a new one has no id). */
  const saveTabs = useCallback(
    async (wanted: HomeBoardTab[]) => {
      try {
        const result = await putJsonApi<HomeBoardTabs>(boardPath('board/tabs', machine), { tabs: wanted });
        const shown = shownTab || tab;
        if (!result.tabs.some((item) => item.id === shown)) {
          // The board on screen was removed: show the first one.
          if (draft !== null) cancel();
          setTabState(result.tabs[0].id ?? '');
        } else await reload();
        return result.tabs;
      } catch (cause) {
        toast.error(`Your pages were not changed: ${errorText(cause)}`);
        return null;
      }
    },
    [shownTab, tab, draft, cancel, reload, machine, setTabState],
  );

  /** Part of the board's look (its backdrop, how its widgets sit on it), as one more step. */
  const setLook = useCallback(
    // A slider moved in one go is one step: changes this close together join.
    (patch: Partial<Look>) => commit((current) => ({ ...current, look: { ...current.look, ...patch } }), false, true),
    [commit],
  );

  /** An administrator shares this board with the household (saved first): new people start from it. */
  const shareHousehold = useCallback(async () => {
    if (!(await save())) return false;
    try {
      await postApi<HomeBoard>(boardPath('board/household', machine, shownTab));
      await reload();
      toast.success('This page is now the household page. New people start from it.');
      return true;
    } catch (cause) {
      toast.error(`The page was not shared: ${errorText(cause)}`);
      return false;
    }
  }, [save, reload, shownTab, machine]);

  const stopHousehold = useCallback(async () => {
    try {
      await deleteApi<HomeBoard>(boardPath('board/household', machine));
      await reload();
      toast.success('The household page is no longer shared. New people start from the Today page.');
    } catch (cause) {
      toast.error(`That did not change: ${errorText(cause)}`);
    }
  }, [reload, machine]);

  return {
    tab: shownTab || tab,
    tabs: data?.tabs ?? [],
    /** Ready-made boards "+" can add (removed earlier). */
    addable: data?.addable ?? [],
    switchTab,
    saveTabs,
    setSetting,
    resize,
    orderOnPhone,
    restore,
    sendTo,
    /** The board as it shows now, to put back with ``restore``. */
    now: () => latestBoard.current,
    /** A ready-made layout made since the person arranged this board, not answered yet. */
    newLayout: data?.new_layout ?? false,
    answerLayout,
    setLook,
    shareHousehold,
    stopHousehold,
    household: data?.household ?? false,
    look: current.look,
    /** The board as saved: what its widgets' data was read with (boardData.tsx). */
    savedWidgets,
    widgets: current.widgets,
    columns: current.columns,
    placement: current.placement,
    kinds,
    kindOf,
    base,
    columnChoices: data?.column_choices ?? [6, 12, 24],
    loaded: Boolean(data),
    error: data ? '' : error,
    loading,
    editing,
    changed,
    saving,
    revision: editor.revision,
    canUndo: editor.past.length > 0,
    canRedo: editor.future.length > 0,
    tidyRequest,
    tidy: () => setTidyRequest((count) => count + 1),
    startEditing,
    cancel,
    save,
    undo,
    redo,
    add,
    remove,
    duplicate,
    update,
    place,
    move,
    setColumns,
    setPlacement,
    reset,
  };
}

export type Board = ReturnType<typeof useBoard>;
