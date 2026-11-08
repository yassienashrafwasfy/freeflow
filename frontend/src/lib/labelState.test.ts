import { initialState, reducer, type State } from "./labelState";

const box = (x: number, cls = 1) => ({ class_id: cls, x, y: 0, w: 10, h: 10 });

function run(...actions: Parameters<typeof reducer>[1][]): State {
  return actions.reduce(reducer, initialState(1));
}

describe("labelState", () => {
  it("loads boxes without touching history", () => {
    const s = run({ type: "load", boxes: [box(0)] });
    expect(s.boxes).toHaveLength(1);
    expect(s.past).toHaveLength(0);
    expect(s.dirty).toBe(false);
  });

  it("adds a box with the active class, selects it and marks dirty", () => {
    const s = run({ type: "setActiveClass", classId: 7 }, { type: "add", box: { x: 1, y: 2, w: 3, h: 4 } });
    expect(s.boxes).toEqual([{ class_id: 7, x: 1, y: 2, w: 3, h: 4 }]);
    expect(s.selected).toBe(0);
    expect(s.dirty).toBe(true);
  });

  it("changing the active class re-classes the selected box", () => {
    const s = run(
      { type: "add", box: { x: 0, y: 0, w: 5, h: 5 } },
      { type: "setActiveClass", classId: 9 },
    );
    expect(s.boxes[0]?.class_id).toBe(9);
    expect(s.activeClass).toBe(9);
  });

  it("changing active class with nothing selected only changes the default", () => {
    const s = run({ type: "load", boxes: [box(0)] }, { type: "setActiveClass", classId: 3 });
    expect(s.boxes[0]?.class_id).toBe(1);
    expect(s.activeClass).toBe(3);
    expect(s.past).toHaveLength(0);
  });

  it("deletes the selected box", () => {
    const s = run(
      { type: "load", boxes: [box(0), box(20)] },
      { type: "select", index: 0 },
      { type: "deleteSelected" },
    );
    expect(s.boxes.map((b) => b.x)).toEqual([20]);
    expect(s.selected).toBeNull();
  });

  it("deleteSelected with nothing selected is a no-op", () => {
    const s = run({ type: "load", boxes: [box(0)] }, { type: "deleteSelected" });
    expect(s.boxes).toHaveLength(1);
    expect(s.past).toHaveLength(0);
  });

  it("updates a box geometry", () => {
    const s = run(
      { type: "load", boxes: [box(0)] },
      { type: "update", index: 0, box: { x: 5, y: 5, w: 6, h: 7 } },
    );
    expect(s.boxes[0]).toEqual({ class_id: 1, x: 5, y: 5, w: 6, h: 7 });
  });

  it("undo and redo walk history", () => {
    let s = run({ type: "add", box: { x: 0, y: 0, w: 5, h: 5 } }, { type: "add", box: { x: 9, y: 9, w: 5, h: 5 } });
    expect(s.boxes).toHaveLength(2);
    s = reducer(s, { type: "undo" });
    expect(s.boxes).toHaveLength(1);
    s = reducer(s, { type: "undo" });
    expect(s.boxes).toHaveLength(0);
    s = reducer(s, { type: "undo" });
    expect(s.boxes).toHaveLength(0);
    s = reducer(s, { type: "redo" });
    expect(s.boxes).toHaveLength(1);
    s = reducer(s, { type: "redo" });
    s = reducer(s, { type: "redo" });
    expect(s.boxes).toHaveLength(2);
  });

  it("a new edit after undo clears redo", () => {
    let s = run({ type: "add", box: { x: 0, y: 0, w: 5, h: 5 } });
    s = reducer(s, { type: "undo" });
    s = reducer(s, { type: "add", box: { x: 1, y: 1, w: 5, h: 5 } });
    expect(s.future).toHaveLength(0);
  });

  it("selection is cleared by undo and clamped by load", () => {
    let s = run({ type: "add", box: { x: 0, y: 0, w: 5, h: 5 } });
    s = reducer(s, { type: "undo" });
    expect(s.selected).toBeNull();
    s = reducer(s, { type: "load", boxes: [] });
    expect(s.selected).toBeNull();
  });

  it("markSaved clears dirty", () => {
    const s = run({ type: "add", box: { x: 0, y: 0, w: 5, h: 5 } }, { type: "markSaved" });
    expect(s.dirty).toBe(false);
  });

  it("copies a previous set of boxes in as one undoable step", () => {
    let s = run({ type: "replaceAll", boxes: [box(0), box(30)] });
    expect(s.boxes).toHaveLength(2);
    expect(s.dirty).toBe(true);
    s = reducer(s, { type: "undo" });
    expect(s.boxes).toHaveLength(0);
  });

  it("select ignores out-of-range indexes", () => {
    const s = run({ type: "load", boxes: [box(0)] }, { type: "select", index: 5 });
    expect(s.selected).toBeNull();
  });
});
