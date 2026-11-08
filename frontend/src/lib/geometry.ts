export interface Point {
  x: number;
  y: number;
}
export interface Rect {
  x: number;
  y: number;
  w: number;
  h: number;
}
export interface Viewport {
  scale: number;
  offsetX: number;
  offsetY: number;
}
export type Corner = "nw" | "ne" | "sw" | "se";

export function rectFromPoints(a: Point, b: Point): Rect {
  return {
    x: Math.min(a.x, b.x),
    y: Math.min(a.y, b.y),
    w: Math.abs(b.x - a.x),
    h: Math.abs(b.y - a.y),
  };
}

export function clampBox(r: Rect, width: number, height: number): Rect | null {
  const x1 = Math.max(r.x, 0);
  const y1 = Math.max(r.y, 0);
  const x2 = Math.min(r.x + r.w, width);
  const y2 = Math.min(r.y + r.h, height);
  if (x2 <= x1 || y2 <= y1) return null;
  return { x: x1, y: y1, w: x2 - x1, h: y2 - y1 };
}

export function fitViewport(imgW: number, imgH: number, boxW: number, boxH: number): Viewport {
  const scale = Math.min(boxW / imgW, boxH / imgH);
  return { scale, offsetX: (boxW - imgW * scale) / 2, offsetY: (boxH - imgH * scale) / 2 };
}

export function toScreen(vp: Viewport, p: Point): Point {
  return { x: p.x * vp.scale + vp.offsetX, y: p.y * vp.scale + vp.offsetY };
}

export function toImage(vp: Viewport, p: Point): Point {
  return { x: (p.x - vp.offsetX) / vp.scale, y: (p.y - vp.offsetY) / vp.scale };
}

const area = (r: Rect) => r.w * r.h;

/** Index of the smallest box containing p (so nested boxes stay selectable), or -1. */
export function hitTest(boxes: readonly Rect[], p: Point): number {
  let best = -1;
  boxes.forEach((b, i) => {
    const inside = p.x >= b.x && p.x <= b.x + b.w && p.y >= b.y && p.y <= b.y + b.h;
    const bestBox = boxes[best];
    if (inside && (bestBox === undefined || area(b) < area(bestBox))) best = i;
  });
  return best;
}

export function moveBox(b: Rect, dx: number, dy: number, width: number, height: number): Rect {
  return {
    ...b,
    x: Math.min(Math.max(b.x + dx, 0), width - b.w),
    y: Math.min(Math.max(b.y + dy, 0), height - b.h),
  };
}

export function resizeFromCorner(b: Rect, corner: Corner, p: Point): Rect {
  const anchor: Point = {
    x: corner === "nw" || corner === "sw" ? b.x + b.w : b.x,
    y: corner === "nw" || corner === "ne" ? b.y + b.h : b.y,
  };
  return rectFromPoints(anchor, p);
}
