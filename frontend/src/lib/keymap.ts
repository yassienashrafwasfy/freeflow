export type Command =
  | { type: "class"; position: number }
  | { type: "next" }
  | { type: "prev" }
  | { type: "delete" }
  | { type: "undo" }
  | { type: "redo" }
  | { type: "repeat" }
  | { type: "deselect" };

interface KeyLike {
  key: string;
  ctrlKey: boolean;
  metaKey: boolean;
  shiftKey: boolean;
}

export function commandFor(e: KeyLike, classCount: number): Command | null {
  const mod = e.ctrlKey || e.metaKey;
  const key = e.key.toLowerCase();
  if (mod) {
    if (key === "z") return { type: e.shiftKey ? "redo" : "undo" };
    if (key === "y") return { type: "redo" };
    return null;
  }
  if (/^[1-9]$/.test(key)) {
    const position = Number(key) - 1;
    return position < classCount ? { type: "class", position } : null;
  }
  switch (key) {
    case "arrowright":
    case "d":
      return { type: "next" };
    case "arrowleft":
    case "a":
      return { type: "prev" };
    case "delete":
    case "backspace":
      return { type: "delete" };
    case "r":
      return { type: "repeat" };
    case "escape":
      return { type: "deselect" };
    default:
      return null;
  }
}
