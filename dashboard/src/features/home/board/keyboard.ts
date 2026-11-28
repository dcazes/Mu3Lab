import type { KeyboardEvent } from 'react';
import type { HomeWidget } from '../../../api';
import { type Board, isGroup, limitsFor, locate, overlaps } from './useBoard';

/** A group is at least as wide as its widgets reach. */
export function groupMinW(group: { children?: readonly { x: number; w: number }[] }, floor = 1) {
  return Math.max(floor, ...(group.children ?? []).map((child) => child.x + child.w));
}

/** Arrow keys on a widget's grip: move it one cell, or with Shift resize it, when nothing is in the way. */
export function useKeyboardArrange(board: Board) {
  const { kindOf, update } = board;
  return (widget: HomeWidget) => (event: KeyboardEvent) => {
    const step = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[event.key];
    const kind = kindOf(widget.kind);
    if (!step || !kind) return;
    event.preventDefault();
    // In a group, it moves among the group's widgets, within the group's width.
    const group = locate(board.widgets, widget.id)?.group;
    const widgets = group?.children ?? board.widgets;
    const columns = group?.w ?? board.columns;
    const fixed = limitsFor(kind, board.columns, board.base);
    // A group is never narrower than its widgets reach.
    const limit = isGroup(widget) ? { ...fixed, minW: groupMinW(widget, fixed.minW) } : fixed;
    const next = event.shiftKey
      ? {
          ...widget,
          w: Math.max(limit.minW, Math.min(limit.maxW, columns - widget.x, widget.w + step[0])),
          // A group's height follows its widgets.
          h: isGroup(widget) ? widget.h : Math.max(limit.minH, Math.min(limit.maxH, widget.h + step[1])),
        }
      : {
          ...widget,
          x: Math.max(0, Math.min(columns - widget.w, widget.x + step[0])),
          y: Math.max(0, widget.y + step[1]),
        };
    if (widgets.some((other) => other.id !== widget.id && overlaps(other, next))) return;
    update(widget.id, { x: next.x, y: next.y, w: next.w, h: next.h });
  };
}
