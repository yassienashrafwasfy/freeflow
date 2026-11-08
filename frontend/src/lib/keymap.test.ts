import { commandFor } from "./keymap";

const ev = (
  key: string,
  mods: Partial<{ ctrlKey: boolean; metaKey: boolean; shiftKey: boolean }> = {},
) => ({ key, ctrlKey: false, metaKey: false, shiftKey: false, ...mods });

describe("commandFor", () => {
  it("digits 1-9 pick class by position", () => {
    expect(commandFor(ev("1"), 3)).toEqual({ type: "class", position: 0 });
    expect(commandFor(ev("3"), 3)).toEqual({ type: "class", position: 2 });
  });
  it("digits beyond the class count are ignored", () => {
    expect(commandFor(ev("4"), 3)).toBeNull();
    expect(commandFor(ev("0"), 3)).toBeNull();
  });
  it("navigates with arrows and a/d", () => {
    expect(commandFor(ev("ArrowRight"), 1)).toEqual({ type: "next" });
    expect(commandFor(ev("d"), 1)).toEqual({ type: "next" });
    expect(commandFor(ev("ArrowLeft"), 1)).toEqual({ type: "prev" });
    expect(commandFor(ev("a"), 1)).toEqual({ type: "prev" });
  });
  it("delete and backspace remove the selection", () => {
    expect(commandFor(ev("Delete"), 1)).toEqual({ type: "delete" });
    expect(commandFor(ev("Backspace"), 1)).toEqual({ type: "delete" });
  });
  it("undo/redo with ctrl or meta", () => {
    expect(commandFor(ev("z", { ctrlKey: true }), 1)).toEqual({ type: "undo" });
    expect(commandFor(ev("z", { metaKey: true }), 1)).toEqual({ type: "undo" });
    expect(commandFor(ev("z", { ctrlKey: true, shiftKey: true }), 1)).toEqual({ type: "redo" });
    expect(commandFor(ev("y", { ctrlKey: true }), 1)).toEqual({ type: "redo" });
  });
  it("r repeats the previous image's boxes, Escape deselects", () => {
    expect(commandFor(ev("r"), 1)).toEqual({ type: "repeat" });
    expect(commandFor(ev("Escape"), 1)).toEqual({ type: "deselect" });
  });
  it("unmapped keys and bare modifiers return null", () => {
    expect(commandFor(ev("q"), 1)).toBeNull();
    expect(commandFor(ev("d", { ctrlKey: true }), 1)).toBeNull();
  });
});

describe("commandFor digit matching", () => {
  it("only accepts a single digit key", () => {
    expect(commandFor(ev("12"), 20)).toBeNull();
    expect(commandFor(ev("01"), 20)).toBeNull();
    expect(commandFor(ev("a1"), 9)).toBeNull();
    expect(commandFor(ev("1x"), 9)).toBeNull();
  });
});
