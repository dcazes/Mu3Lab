import type { HomeWidget, HomeWidgetKind } from '../../../api';
import { limitsFor, scaled } from './useBoard';

export interface Size {
  label: 'Small' | 'Medium' | 'Wide';
  w: number;
  h: number;
}

/**
 * The sizes a widget is offered in, on a board of `columns`: small for its one figure, medium (how it
 * starts) for a few lines, wide for all of it. Any size between can still be dragged. Sizes that come
 * out the same for a kind are offered once.
 */
export function sizesOf(kind: HomeWidgetKind, columns: number, base: number): Size[] {
  const limit = limitsFor(kind, columns, base);
  const fit = (label: Size['label'], w: number, h: number): Size => ({
    label,
    w: Math.max(limit.minW, Math.min(limit.maxW, scaled(w, columns, base))),
    h: Math.max(limit.minH, Math.min(limit.maxH, h)),
  });
  const medium = fit('Medium', kind.w, kind.h);
  const others = [fit('Small', Math.min(3, kind.w), 2), fit('Wide', Math.max(8, kind.w * 2), kind.h)];
  const [small, wide] = others.map((size) => (size.w === medium.w && size.h === medium.h ? null : size));
  return [small, medium, wide].filter((size) => size !== null);
}

/** Half as wide on a phone, beside another small one: the person's choice, else a widget that is small already. */
export function halfOnPhone(widget: HomeWidget, columns: number) {
  return widget.phone_half ?? (widget.w / columns <= 0.25 && widget.h <= 2);
}
