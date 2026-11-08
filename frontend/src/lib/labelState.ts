import type { Rect } from "./geometry";

export interface LBox extends Rect {
  class_id: number;
}

export interface State {
  boxes: LBox[];
  selected: number | null;
  activeClass: number;
  past: LBox[][];
  future: LBox[][];
  dirty: boolean;
}

export type Action =
  | { type: "load"; boxes: LBox[] }
  | { type: "add"; box: Rect }
  | { type: "update"; index: number; box: Rect; amend?: boolean }
  | { type: "select"; index: number | null }
  | { type: "setActiveClass"; classId: number }
  | { type: "deleteSelected" }
  | { type: "replaceAll"; boxes: LBox[] }
  | { type: "undo" }
  | { type: "redo" }
  | { type: "markSaved"; boxes: LBox[] };

export const initialState = (activeClass: number): State => ({
  boxes: [],
  selected: null,
  activeClass,
  past: [],
  future: [],
  dirty: false,
});

function commit(s: State, boxes: LBox[], selected: number | null): State {
  return { ...s, boxes, selected, past: [...s.past, s.boxes], future: [], dirty: true };
}

export function reducer(s: State, a: Action): State {
  switch (a.type) {
    case "load":
      return { ...s, boxes: a.boxes, selected: null, past: [], future: [], dirty: false };
    case "add":
      return commit(s, [...s.boxes, { ...a.box, class_id: s.activeClass }], s.boxes.length);
    case "update": {
      const boxes = s.boxes.map((b, i) => (i === a.index ? { ...b, ...a.box } : b));
      // amend = continue the current drag gesture: edit in place without a new undo step
      return a.amend === true ? { ...s, boxes, dirty: true } : commit(s, boxes, s.selected);
    }
    case "select":
      return { ...s, selected: a.index !== null && a.index < s.boxes.length ? a.index : null };
    case "setActiveClass": {
      const next = { ...s, activeClass: a.classId };
      if (s.selected === null) return next;
      const sel = s.selected;
      return commit(
        next,
        s.boxes.map((b, i) => (i === sel ? { ...b, class_id: a.classId } : b)),
        sel,
      );
    }
    case "deleteSelected":
      if (s.selected === null) return s;
      return commit(
        s,
        s.boxes.filter((_, i) => i !== s.selected),
        null,
      );
    case "replaceAll":
      return commit(s, a.boxes, null);
    case "undo": {
      const prev = s.past[s.past.length - 1];
      if (!prev) return s;
      return {
        ...s,
        boxes: prev,
        selected: null,
        past: s.past.slice(0, -1),
        future: [s.boxes, ...s.future],
        dirty: true,
      };
    }
    case "redo": {
      const next = s.future[0];
      if (!next) return s;
      return {
        ...s,
        boxes: next,
        selected: null,
        past: [...s.past, s.boxes],
        future: s.future.slice(1),
        dirty: true,
      };
    }
    case "markSaved":
      // only clean if nothing changed while the save request was in flight
      return s.boxes === a.boxes ? { ...s, dirty: false } : s;
  }
}
