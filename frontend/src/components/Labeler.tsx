import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import { api, type ClassT, type ImageT, type ProjectT } from "../lib/api";
import {
  clampBox, fitViewport, hitTest, moveBox, rectFromPoints, resizeFromCorner, toImage, toScreen,
  type Corner, type Point, type Rect, type Viewport,
} from "../lib/geometry";
import { commandFor } from "../lib/keymap";
import { initialState, reducer } from "../lib/labelState";

const CORNERS: Corner[] = ["nw", "ne", "sw", "se"];
const HANDLE = 6;

type Drag =
  | { kind: "draw"; start: Point; cur: Point }
  | { kind: "move"; index: number; last: Point; orig: Rect }
  | { kind: "resize"; index: number; corner: Corner };

export function Labeler({ project, onExit }: { project: ProjectT; onExit: () => void }) {
  const [classes, setClasses] = useState<ClassT[]>([]);
  const [images, setImages] = useState<ImageT[]>([]);
  const [idx, setIdx] = useState(0);
  const [state, dispatch] = useReducer(reducer, 0, initialState);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const imgEl = useRef<HTMLImageElement | null>(null);
  const vp = useRef<Viewport>({ scale: 1, offsetX: 0, offsetY: 0 });
  const drag = useRef<Drag | null>(null);
  const cache = useRef(new Map<number, Promise<HTMLImageElement>>());
  const lastBoxes = useRef<typeof state.boxes>([]);
  const stateRef = useRef(state);
  stateRef.current = state;
  const current = images[idx];

  const load = useCallback((img: ImageT) => {
    let p = cache.current.get(img.id);
    if (!p) {
      p = api.imageBlobUrl(img.id).then(
        (url) => new Promise<HTMLImageElement>((res) => {
          const el = new Image();
          el.onload = () => res(el);
          el.src = url;
        }),
      );
      cache.current.set(img.id, p);
    }
    return p;
  }, []);

  useEffect(() => {
    void Promise.all([api.classes(project.id), api.images(project.id)]).then(([c, i]) => {
      setClasses(c);
      setImages(i);
      if (c[0]) dispatch({ type: "setActiveClass", classId: c[0].id });
    });
  }, [project.id]);

  const redraw = useCallback(() => {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d");
    const el = imgEl.current;
    if (!canvas || !ctx || !el) return;
    canvas.width = canvas.clientWidth;
    canvas.height = canvas.clientHeight;
    vp.current = fitViewport(el.naturalWidth, el.naturalHeight, canvas.width, canvas.height);
    const v = vp.current;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(el, v.offsetX, v.offsetY, el.naturalWidth * v.scale, el.naturalHeight * v.scale);
    const colorOf = (id: number) => classes.find((c) => c.id === id)?.color ?? "#fff";
    const s = stateRef.current;
    const draw = (r: Rect, color: string, selected: boolean) => {
      const tl = toScreen(v, r);
      ctx.strokeStyle = color;
      ctx.lineWidth = selected ? 3 : 2;
      ctx.strokeRect(tl.x, tl.y, r.w * v.scale, r.h * v.scale);
      if (selected) {
        ctx.fillStyle = color;
        for (const c of CORNERS) {
          const p = cornerPoint(r, c, v);
          ctx.fillRect(p.x - HANDLE / 2, p.y - HANDLE / 2, HANDLE, HANDLE);
        }
      }
    };
    s.boxes.forEach((b, i) => draw(b, colorOf(b.class_id), i === s.selected));
    const d = drag.current;
    if (d?.kind === "draw") draw(rectFromPoints(d.start, d.cur), colorOf(s.activeClass), false);
  }, [classes]);

  // load the image + its annotations when the index changes; prefetch the next one
  useEffect(() => {
    if (!current) return;
    let live = true;
    void Promise.all([load(current), api.annotations(current.id)]).then(([el, anns]) => {
      if (!live) return;
      imgEl.current = el;
      dispatch({ type: "load", boxes: anns });
      redraw();
    });
    const next = images[idx + 1];
    if (next) void load(next);
    return () => { live = false; };
  }, [current, images, idx, load, redraw]);

  useEffect(redraw, [state.boxes, state.selected, redraw]);

  const save = useCallback(async () => {
    const s = stateRef.current;
    if (!current || !s.dirty) return;
    lastBoxes.current = s.boxes;
    await api.saveAnnotations(current.id, s.boxes.map(({ class_id, x, y, w, h }) => ({ class_id, x, y, w, h })));
    dispatch({ type: "markSaved" });
    setImages((all) => all.map((im) => (im.id === current.id ? { ...im, annotation_count: s.boxes.length } : im)));
  }, [current]);

  // debounced autosave
  useEffect(() => {
    if (!state.dirty) return;
    const t = setTimeout(() => void save(), 400);
    return () => clearTimeout(t);
  }, [state.boxes, state.dirty, save]);

  const go = useCallback(async (to: number) => {
    await save();
    lastBoxes.current = stateRef.current.boxes.length ? stateRef.current.boxes : lastBoxes.current;
    setIdx(Math.min(Math.max(to, 0), images.length - 1));
  }, [save, images.length]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement).tagName === "INPUT") return;
      const cmd = commandFor(e, classes.length);
      if (!cmd) return;
      e.preventDefault();
      switch (cmd.type) {
        case "class": { const c = classes[cmd.position]; if (c) dispatch({ type: "setActiveClass", classId: c.id }); break; }
        case "next": void go(idx + 1); break;
        case "prev": void go(idx - 1); break;
        case "delete": dispatch({ type: "deleteSelected" }); break;
        case "undo": dispatch({ type: "undo" }); break;
        case "redo": dispatch({ type: "redo" }); break;
        case "repeat": dispatch({ type: "replaceAll", boxes: lastBoxes.current }); break;
        case "deselect": dispatch({ type: "select", index: null }); break;
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [classes, go, idx]);

  const pt = (e: React.MouseEvent): Point => {
    const r = canvasRef.current!.getBoundingClientRect();
    return toImage(vp.current, { x: e.clientX - r.left, y: e.clientY - r.top });
  };

  const onDown = (e: React.MouseEvent) => {
    const p = pt(e);
    const s = stateRef.current;
    const sel = s.selected !== null ? s.boxes[s.selected] : undefined;
    if (sel && s.selected !== null) {
      for (const c of CORNERS) {
        const sp = cornerPoint(sel, c, vp.current);
        const mp = toScreen(vp.current, p);
        if (Math.abs(sp.x - mp.x) <= HANDLE && Math.abs(sp.y - mp.y) <= HANDLE) {
          drag.current = { kind: "resize", index: s.selected, corner: c };
          return;
        }
      }
    }
    const hit = hitTest(s.boxes, p);
    if (hit >= 0) {
      dispatch({ type: "select", index: hit });
      drag.current = { kind: "move", index: hit, last: p, orig: s.boxes[hit]! };
    } else {
      dispatch({ type: "select", index: null });
      drag.current = { kind: "draw", start: p, cur: p };
    }
  };

  const onMove = (e: React.MouseEvent) => {
    const d = drag.current;
    if (!d || !current) return;
    const p = pt(e);
    if (d.kind === "draw") d.cur = p;
    else if (d.kind === "move") {
      const b = stateRef.current.boxes[d.index]!;
      dispatch({ type: "update", index: d.index, box: moveBox(b, p.x - d.last.x, p.y - d.last.y, current.width, current.height) });
      d.last = p;
    } else {
      const b = stateRef.current.boxes[d.index]!;
      const r = clampBox(resizeFromCorner(b, d.corner, p), current.width, current.height);
      if (r) dispatch({ type: "update", index: d.index, box: r });
    }
    redraw();
  };

  const onUp = () => {
    const d = drag.current;
    drag.current = null;
    if (d?.kind === "draw" && current) {
      const r = clampBox(rectFromPoints(d.start, d.cur), current.width, current.height);
      if (r && r.w * vp.current.scale >= 4 && r.h * vp.current.scale >= 4) dispatch({ type: "add", box: r });
    }
    redraw();
  };

  return (
    <div className="labeler">
      <div className="side">
        <button onClick={onExit}>← Projects</button>
        <input type="file" multiple accept="image/*" aria-label="upload"
          onChange={async (e) => { const f = Array.from(e.target.files ?? []); if (f.length) setImages([...images, ...(await api.upload(project.id, f))]); }} />
        {images.map((im, i) => (
          <div key={im.id} className={`thumb ${i === idx ? "active" : ""}`} onClick={() => void go(i)}>
            <span>{im.filename}</span><span>{im.annotation_count || ""}</span>
          </div>
        ))}
      </div>
      <div className="canvas-wrap">
        <canvas ref={canvasRef} onMouseDown={onDown} onMouseMove={onMove} onMouseUp={onUp} onMouseLeave={onUp} />
      </div>
      <div className="side">
        {classes.map((c, i) => (
          <div key={c.id} className={`cls ${state.activeClass === c.id ? "active" : ""}`} style={{ borderColor: c.color }}
            onClick={() => dispatch({ type: "setActiveClass", classId: c.id })}>
            {i + 1}. {c.name}
          </div>
        ))}
        <ClassAdder onAdd={async (n) => { const c = await api.addClass(project.id, n); setClasses([...classes, c]); if (!classes.length) dispatch({ type: "setActiveClass", classId: c.id }); }} />
        <p className="hint">
          drag: draw box · 1-9: class · ←/→ or A/D: prev/next · Del: delete · Ctrl+Z / Ctrl+Shift+Z: undo/redo · R: repeat previous boxes · Esc: deselect. Autosaves.
        </p>
        <p>
          Export: {["coco", "yolo", "voc"].map((f) => <a key={f} href={api.exportUrl(project.id, f)} style={{ marginRight: 8 }}>{f}</a>)}
        </p>
      </div>
    </div>
  );
}

function cornerPoint(r: Rect, c: Corner, v: Viewport): Point {
  return toScreen(v, { x: c === "nw" || c === "sw" ? r.x : r.x + r.w, y: c === "nw" || c === "ne" ? r.y : r.y + r.h });
}

function ClassAdder({ onAdd }: { onAdd: (name: string) => Promise<void> }) {
  const [name, setName] = useState("");
  return (
    <div className="row">
      <input aria-label="new class" value={name} onChange={(e) => setName(e.target.value)} />
      <button onClick={async () => { if (name) { await onAdd(name); setName(""); } }}>+</button>
    </div>
  );
}
