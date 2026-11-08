import { beginDrag, cornerPoint, dragTo, finishDraw, type Drag } from "./drag";

const vp = { scale: 2, offsetX: 10, offsetY: 20 };
const box = { x: 10, y: 10, w: 40, h: 30 };

describe("cornerPoint", () => {
  it.each([
    ["nw", { x: 30, y: 40 }],
    ["ne", { x: 110, y: 40 }],
    ["sw", { x: 30, y: 100 }],
    ["se", { x: 110, y: 100 }],
  ] as const)("%s in screen space", (corner, expected) => {
    expect(cornerPoint(box, corner, vp)).toEqual(expected);
  });
});

describe("beginDrag", () => {
  it("draws when nothing is hit", () => {
    expect(beginDrag([box], null, { x: 100, y: 100 }, vp)).toEqual({
      drag: { kind: "draw", start: { x: 100, y: 100 }, cur: { x: 100, y: 100 } },
      select: null,
    });
  });
  it("moves and selects a hit box", () => {
    const r = beginDrag([{ x: 0, y: 0, w: 5, h: 5 }, box], null, { x: 20, y: 20 }, vp);
    expect(r.select).toBe(1);
    expect(r.drag).toEqual({
      kind: "move",
      index: 1,
      start: { x: 20, y: 20 },
      orig: box,
      moved: false,
    });
  });
  it("grabs the corner handle of the selected box", () => {
    // se corner is at screen 110,100 -> image 50,40
    const r = beginDrag([box], 0, { x: 50, y: 40 }, vp);
    expect(r.drag).toEqual({ kind: "resize", index: 0, corner: "se", orig: box, moved: false });
    expect(r.select).toBe(0);
  });
  it("ignores corner handles of boxes that are not selected", () => {
    const r = beginDrag([box], null, { x: 50, y: 40 }, vp);
    expect(r.drag.kind).toBe("move");
  });
  it("handles a stale selection index", () => {
    const r = beginDrag([box], 3, { x: 100, y: 100 }, vp);
    expect(r.drag.kind).toBe("draw");
  });
});

describe("dragTo", () => {
  it("updates the rubber band of a draw", () => {
    const d: Drag = { kind: "draw", start: { x: 0, y: 0 }, cur: { x: 0, y: 0 } };
    expect(dragTo(d, { x: 5, y: 6 }, 100, 100)).toEqual({
      drag: { ...d, cur: { x: 5, y: 6 } },
      update: null,
    });
  });
  it("moves from the original box and only amends after the first update", () => {
    const d: Drag = { kind: "move", index: 2, start: { x: 20, y: 20 }, orig: box, moved: false };
    const first = dragTo(d, { x: 25, y: 22 }, 100, 100);
    expect(first.update).toEqual({ index: 2, box: { ...box, x: 15, y: 12 }, amend: false });
    expect(first.drag).toEqual({ ...d, moved: true });
    const second = dragTo(first.drag, { x: 30, y: 30 }, 100, 100);
    expect(second.update).toEqual({ index: 2, box: { ...box, x: 20, y: 20 }, amend: true });
  });
  it("resizes from the original box", () => {
    const d: Drag = { kind: "resize", index: 1, corner: "se", orig: box, moved: false };
    const r = dragTo(d, { x: 60, y: 50 }, 100, 100);
    expect(r.update).toEqual({ index: 1, box: { x: 10, y: 10, w: 50, h: 40 }, amend: false });
  });
  it("amends every resize update after the first", () => {
    const d: Drag = { kind: "resize", index: 1, corner: "se", orig: box, moved: false };
    const first = dragTo(d, { x: 60, y: 50 }, 100, 100);
    expect(first.drag).toEqual({ ...d, moved: true });
    expect(dragTo(first.drag, { x: 70, y: 60 }, 100, 100).update?.amend).toBe(true);
  });
  it("skips resizes that collapse the box", () => {
    const d: Drag = { kind: "resize", index: 1, corner: "se", orig: box, moved: false };
    const r = dragTo(d, { x: 10, y: 10 }, 100, 100);
    expect(r).toEqual({ drag: d, update: null });
  });
});

describe("finishDraw", () => {
  const draw: Drag = { kind: "draw", start: { x: 10, y: 10 }, cur: { x: 30, y: 25 } };
  it("returns the drawn rectangle", () => {
    expect(finishDraw(draw, 100, 100, 1)).toEqual({ x: 10, y: 10, w: 20, h: 15 });
  });
  it("rejects null / non-draw drags", () => {
    expect(finishDraw(null, 100, 100, 1)).toBeNull();
    expect(
      finishDraw(
        { ...box, kind: "move", index: 0, start: box, orig: box, moved: true },
        100,
        100,
        1,
      ),
    ).toBeNull();
  });
  it("rejects boxes smaller than 4 screen pixels in either dimension", () => {
    const thin: Drag = { kind: "draw", start: { x: 0, y: 0 }, cur: { x: 3.9, y: 50 } };
    const flat: Drag = { kind: "draw", start: { x: 0, y: 0 }, cur: { x: 50, y: 3.9 } };
    expect(finishDraw(thin, 100, 100, 1)).toBeNull();
    expect(finishDraw(flat, 100, 100, 1)).toBeNull();
    expect(finishDraw({ ...thin, cur: { x: 4, y: 50 } }, 100, 100, 1)).not.toBeNull();
    expect(finishDraw({ ...flat, cur: { x: 50, y: 4 } }, 100, 100, 1)).not.toBeNull();
    expect(finishDraw(thin, 100, 100, 2)).not.toBeNull();
  });
  it("rejects boxes outside the image", () => {
    expect(
      finishDraw({ ...draw, start: { x: 200, y: 200 }, cur: { x: 300, y: 300 } }, 100, 100, 1),
    ).toBeNull();
  });
});
