import type { MapNode } from "./types";

/** One loaded node: its children so far (`loaded` of them came in page order from the start;
 * a deep link may have added one from further down). */
export interface MapPage {
  node: MapNode;
  children: MapNode[];
  loaded: number;
}

export interface MapItem {
  /** The node's path, or `<parent path>/more` for the "show more" card. */
  id: string;
  parent: string | null;
  /** Null for the "show more" card. */
  node: MapNode | null;
  /** Children not shown yet (the "show more" card). */
  hidden: number;
  open: boolean;
  level: number;
  x: number;
  y: number;
  h: number;
}

export interface MapLayout {
  items: MapItem[];
  byId: Map<string, MapItem>;
  width: number;
  height: number;
}

export const CARD_W = 196;
const COL = CARD_W + 64;
const GROUP_H = 54;
const LEAF_H = 32;
const GAP = 10;
const PAD = 16;

/** Left to right, one column per level: every open node's children stack in the next column
 * and the node sits at their middle. `items` is in tree order (a node before its subtree). */
export function layoutMap(root: string, pages: Map<string, MapPage>, expanded: Set<string>): MapLayout {
  const items: MapItem[] = [];
  let levels = 0;

  const add = (node: MapNode | null, id: string, parent: string | null, hidden: number, level: number, top: number): number => {
    const h = node && node.kind !== "host" ? GROUP_H : LEAF_H;
    const page = node ? pages.get(node.path) : undefined;
    const open = Boolean(page && page.node.counts.children > 0 && expanded.has(id));
    const item: MapItem = { id, parent, node, hidden, open, level, x: PAD + level * COL, y: top, h };
    items.push(item);
    levels = Math.max(levels, level + 1);
    if (!open || !page) return h;

    const first = items.length;
    let bottom = top;
    for (const c of page.children) bottom += add(c, c.path, id, 0, level + 1, bottom) + GAP;
    const rest = page.node.counts.children - page.children.length;
    if (rest > 0) bottom += add(null, `${id}/more`, id, rest, level + 1, bottom) + GAP;
    const used = bottom - GAP - top;
    if (used < h) {
      // The children are shorter than the card itself: centre them on it.
      for (let i = first; i < items.length; i++) items[i].y += (h - used) / 2;
      return h;
    }
    const kids = items.slice(first).filter((i) => i.parent === id);
    const mid = (i: MapItem) => i.y + i.h / 2;
    item.y = Math.min(Math.max((mid(kids[0]) + mid(kids[kids.length - 1])) / 2 - h / 2, top), top + used - h);
    return used;
  };

  const start = pages.get(root);
  const height = start ? add(start.node, root, null, 0, 0, PAD) : 0;
  return { items, byId: new Map(items.map((i) => [i.id, i])), width: PAD * 2 + levels * COL - (COL - CARD_W), height: height + PAD * 2 };
}
