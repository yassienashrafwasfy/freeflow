import {
  clampBox,
  fitViewport,
  hitTest,
  moveBox,
  rectFromPoints,
  resizeFromCorner,
  toImage,
  toScreen,
} from "./geometry";

describe("rectFromPoints", () => {
  it("normalises any drag direction", () => {
    expect(rectFromPoints({ x: 50, y: 60 }, { x: 10, y: 20 })).toEqual({
      x: 10,
      y: 20,
      w: 40,
      h: 40,
    });
  });
});

describe("clampBox", () => {
  it("clips to the image", () => {
    expect(clampBox({ x: -10, y: 90, w: 50, h: 50 }, 100, 100)).toEqual({
      x: 0,
      y: 90,
      w: 40,
      h: 10,
    });
  });
  it("returns null when fully outside or zero-area", () => {
    expect(clampBox({ x: 200, y: 0, w: 10, h: 10 }, 100, 100)).toBeNull();
    expect(clampBox({ x: 100, y: 0, w: 10, h: 10 }, 100, 100)).toBeNull();
    expect(clampBox({ x: 0, y: 100, w: 10, h: 10 }, 100, 100)).toBeNull();
  });
});

describe("viewport", () => {
  it("fits and centres the image", () => {
    const vp = fitViewport(200, 100, 400, 400);
    expect(vp.scale).toBe(2);
    expect(vp.offsetX).toBe(0);
    expect(vp.offsetY).toBe(100);
  });
  it("never upscales past the container on the limiting axis", () => {
    const vp = fitViewport(1000, 500, 500, 500);
    expect(vp.scale).toBe(0.5);
  });
  it("round-trips screen and image coordinates", () => {
    const vp = fitViewport(200, 100, 400, 400);
    const s = toScreen(vp, { x: 50, y: 25 });
    expect(s).toEqual({ x: 100, y: 150 });
    expect(toImage(vp, s)).toEqual({ x: 50, y: 25 });
  });
});

describe("hitTest", () => {
  const boxes = [
    { x: 0, y: 0, w: 100, h: 100 },
    { x: 10, y: 10, w: 20, h: 20 },
  ];
  it("prefers the smallest box under the cursor", () => {
    expect(hitTest(boxes, { x: 15, y: 15 })).toBe(1);
  });
  it("finds the large box where the small one is absent", () => {
    expect(hitTest(boxes, { x: 80, y: 80 })).toBe(0);
  });
  it("returns -1 on a miss", () => {
    expect(hitTest(boxes, { x: 150, y: 150 })).toBe(-1);
  });
  it("includes edges", () => {
    expect(hitTest(boxes, { x: 100, y: 100 })).toBe(0);
  });
});

describe("moveBox", () => {
  it("moves and keeps the box inside the image", () => {
    const b = { x: 10, y: 10, w: 20, h: 20 };
    expect(moveBox(b, 5, 5, 100, 100)).toEqual({ x: 15, y: 15, w: 20, h: 20 });
    expect(moveBox(b, -50, -50, 100, 100)).toEqual({ x: 0, y: 0, w: 20, h: 20 });
    expect(moveBox(b, 500, 500, 100, 100)).toEqual({ x: 80, y: 80, w: 20, h: 20 });
  });
});

describe("resizeFromCorner", () => {
  const b = { x: 10, y: 10, w: 20, h: 20 };
  it("drags each corner, anchoring the opposite one", () => {
    expect(resizeFromCorner(b, "se", { x: 50, y: 60 })).toEqual({ x: 10, y: 10, w: 40, h: 50 });
    expect(resizeFromCorner(b, "nw", { x: 0, y: 5 })).toEqual({ x: 0, y: 5, w: 30, h: 25 });
    expect(resizeFromCorner(b, "ne", { x: 40, y: 0 })).toEqual({ x: 10, y: 0, w: 30, h: 30 });
    expect(resizeFromCorner(b, "sw", { x: 0, y: 40 })).toEqual({ x: 0, y: 10, w: 30, h: 30 });
  });
  it("flips when dragged past the anchor", () => {
    expect(resizeFromCorner(b, "se", { x: 0, y: 0 })).toEqual({ x: 0, y: 0, w: 10, h: 10 });
  });
});

describe("hitTest edges", () => {
  const b = { x: 10, y: 10, w: 20, h: 20 };
  it.each([
    [10, 10],
    [30, 10],
    [10, 30],
    [30, 30],
    [20, 20],
  ])("includes %s,%s (edges are inside)", (x, y) => {
    expect(hitTest([b], { x, y })).toBe(0);
  });
  it.each([
    [9.9, 20],
    [30.1, 20],
    [20, 9.9],
    [20, 30.1],
  ])("excludes %s,%s", (x, y) => {
    expect(hitTest([b], { x, y })).toBe(-1);
  });
  it("keeps the first of two equally sized boxes", () => {
    expect(hitTest([b, { ...b }], { x: 15, y: 15 })).toBe(0);
  });
  it("an earlier small box beats a later larger one", () => {
    expect(hitTest([{ x: 12, y: 12, w: 2, h: 2 }, b], { x: 13, y: 13 })).toBe(0);
  });
});
