import {
  clampBox,
  hitTest,
  moveBox,
  rectFromPoints,
  resizeFromCorner,
  toScreen,
  type Corner,
  type Point,
  type Rect,
  type Viewport,
} from "./geometry";

export const CORNERS: readonly Corner[] = ["nw", "ne", "sw", "se"];
/** Size of a resize handle, in screen pixels. */
export const HANDLE = 6;
/** Smallest box (in screen pixels, per side) that a draw gesture may create. */
export const MIN_BOX_PX = 4;

export type Drag =
  | { kind: "draw"; start: Point; cur: Point }
  | { kind: "move"; index: number; start: Point; orig: Rect; moved: boolean }
  | { kind: "resize"; index: number; corner: Corner; orig: Rect; moved: boolean };

export interface Step {
  drag: Drag;
  /** Box update to dispatch; `amend` is true for every update after the first of a gesture. */
  update: { index: number; box: Rect; amend: boolean } | null;
}

export function cornerPoint(r: Rect, c: Corner, v: Viewport): Point {
  return toScreen(v, {
    x: c === "nw" || c === "sw" ? r.x : r.x + r.w,
    y: c === "nw" || c === "ne" ? r.y : r.y + r.h,
  });
}

/** Decide what a mouse-down at image point `p` starts: resize, move or draw. */
export function beginDrag(
  boxes: readonly Rect[],
  selected: number | null,
  p: Point,
  vp: Viewport,
): { drag: Drag; select: number | null } {
  const sel = selected === null ? undefined : boxes[selected];
  if (selected !== null && sel) {
    const mp = toScreen(vp, p);
    for (const corner of CORNERS) {
      const sp = cornerPoint(sel, corner, vp);
      if (Math.abs(sp.x - mp.x) <= HANDLE && Math.abs(sp.y - mp.y) <= HANDLE) {
        return {
          drag: { kind: "resize", index: selected, corner, orig: sel, moved: false },
          select: selected,
        };
      }
    }
  }
  const hit = hitTest(boxes, p);
  const hitBox = boxes[hit];
  if (hitBox) {
    return {
      drag: { kind: "move", index: hit, start: p, orig: hitBox, moved: false },
      select: hit,
    };
  }
  return { drag: { kind: "draw", start: p, cur: p }, select: null };
}

/** Advance a drag to image point `p`. Move/resize are computed from the gesture's original box. */
export function dragTo(d: Drag, p: Point, width: number, height: number): Step {
  switch (d.kind) {
    case "draw":
      return { drag: { ...d, cur: p }, update: null };
    case "move": {
      const box = moveBox(d.orig, p.x - d.start.x, p.y - d.start.y, width, height);
      return { drag: { ...d, moved: true }, update: { index: d.index, box, amend: d.moved } };
    }
    case "resize": {
      const box = clampBox(resizeFromCorner(d.orig, d.corner, p), width, height);
      if (!box) return { drag: d, update: null };
      return { drag: { ...d, moved: true }, update: { index: d.index, box, amend: d.moved } };
    }
  }
}

/** The box a finished draw gesture creates, or null when it is too small / outside the image. */
export function finishDraw(
  d: Drag | null,
  width: number,
  height: number,
  scale: number,
): Rect | null {
  if (d?.kind !== "draw") return null;
  const r = clampBox(rectFromPoints(d.start, d.cur), width, height);
  return r && r.w * scale >= MIN_BOX_PX && r.h * scale >= MIN_BOX_PX ? r : null;
}
