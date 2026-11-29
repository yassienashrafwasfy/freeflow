import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useReducer,
  useRef,
  useState,
  type MouseEvent,
  type RefObject,
} from "react";
import { api, type ClassT, type ImageT, type ProjectT } from "./api";
import { beginDrag, dragTo, finishDraw, type Drag } from "./drag";
import { errorMessage } from "./errors";
import { fitViewport, rectFromPoints, toImage, type Point, type Viewport } from "./geometry";
import { commandFor } from "./keymap";
import { initialState, reducer, type LBox } from "./labelState";
import { drawScene } from "./render";

export const AUTOSAVE_MS = 400;
export const THUMB_POLL_MS = 2000;
export const THUMB_POLL_LIMIT = 30;

function loadImage(url: string): Promise<HTMLImageElement> {
  return new Promise((resolve, reject) => {
    const el = new Image();
    el.onload = () => {
      resolve(el);
    };
    el.onerror = () => {
      reject(new Error("could not load image"));
    };
    el.src = url;
  });
}

export function useLabeler(project: ProjectT, canvasRef: RefObject<HTMLCanvasElement | null>) {
  const [classes, setClasses] = useState<ClassT[]>([]);
  const [images, setImages] = useState<ImageT[]>([]);
  const [idx, setIdx] = useState(0);
  const [error, setError] = useState("");
  const [state, dispatch] = useReducer(reducer, 0, initialState);

  const imgEl = useRef<HTMLImageElement | null>(null);
  const vp = useRef<Viewport>({ scale: 1, offsetX: 0, offsetY: 0 });
  const drag = useRef<Drag | null>(null);
  const cache = useRef(new Map<number, Promise<HTMLImageElement>>());
  const lastBoxes = useRef<LBox[]>([]);
  const stateRef = useRef(state);
  const current = images[idx];

  useLayoutEffect(() => {
    stateRef.current = state;
  }, [state]);

  const fire = useCallback((p: Promise<unknown>) => {
    p.catch((e: unknown) => {
      setError(errorMessage(e));
    });
  }, []);

  const load = useCallback((id: number) => {
    let p = cache.current.get(id);
    if (!p) {
      p = api.imageUrl(id).then(loadImage);
      cache.current.set(id, p);
      // a failed load must not be cached forever
      p.catch(() => cache.current.delete(id));
    }
    return p;
  }, []);

  useEffect(() => {
    fire(
      Promise.all([api.classes(project.id), api.images(project.id)]).then(([c, i]) => {
        setClasses(c);
        setImages(i);
        if (c[0]) dispatch({ type: "setActiveClass", classId: c[0].id });
      }),
    );
  }, [project.id, fire]);

  const redraw = useCallback(() => {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext("2d");
    const el = imgEl.current;
    if (!canvas || !ctx || !el) return;
    canvas.width = canvas.clientWidth;
    canvas.height = canvas.clientHeight;
    vp.current = fitViewport(el.naturalWidth, el.naturalHeight, canvas.width, canvas.height);
    const colorOf = (id: number) => classes.find((c) => c.id === id)?.color ?? "#fff";
    const s = stateRef.current;
    const d = drag.current;
    drawScene(ctx, {
      image: el,
      imageWidth: el.naturalWidth,
      imageHeight: el.naturalHeight,
      viewport: vp.current,
      canvasWidth: canvas.width,
      canvasHeight: canvas.height,
      boxes: s.boxes,
      selected: s.selected,
      colorOf,
      preview:
        d?.kind === "draw"
          ? { rect: rectFromPoints(d.start, d.cur), color: colorOf(s.activeClass) }
          : null,
    });
  }, [classes, canvasRef]);

  const redrawRef = useRef(redraw);
  useLayoutEffect(() => {
    redrawRef.current = redraw;
  }, [redraw]);

  // Load the image + its annotations when the *selected image* changes (keyed by id so that
  // adding a class, uploading, or an autosave updating the image list never resets the editor).
  const currentId = current?.id;
  useEffect(() => {
    if (currentId === undefined) return;
    let live = true;
    fire(
      Promise.all([load(currentId), api.annotations(currentId)]).then(([el, anns]) => {
        if (!live) return;
        imgEl.current = el;
        dispatch({ type: "load", boxes: anns });
        redrawRef.current();
      }),
    );
    return () => {
      live = false;
    };
  }, [currentId, load, fire]);

  // prefetch the next image
  const nextId = images[idx + 1]?.id;
  useEffect(() => {
    if (nextId !== undefined) fire(load(nextId));
  }, [nextId, load, fire]);

  useEffect(redraw, [state.boxes, state.selected, redraw]);

  const save = useCallback(async () => {
    const s = stateRef.current;
    if (!current || !s.dirty) return;
    lastBoxes.current = s.boxes;
    await api.saveAnnotations(
      current.id,
      s.boxes.map(({ class_id, x, y, w, h }) => ({ class_id, x, y, w, h })),
    );
    dispatch({ type: "markSaved", boxes: s.boxes });
    setImages((all) =>
      all.map((im) => (im.id === current.id ? { ...im, annotation_count: s.boxes.length } : im)),
    );
  }, [current]);

  // debounced autosave
  useEffect(() => {
    if (!state.dirty) return;
    const t = setTimeout(() => {
      fire(save());
    }, AUTOSAVE_MS);
    return () => {
      clearTimeout(t);
    };
  }, [state.boxes, state.dirty, save, fire]);

  const go = useCallback(
    async (to: number) => {
      await save();
      const boxes = stateRef.current.boxes;
      if (boxes.length) lastBoxes.current = boxes;
      setIdx(Math.min(Math.max(to, 0), Math.max(images.length - 1, 0)));
    },
    [save, images.length],
  );
  const goTo = useCallback(
    (to: number) => {
      fire(go(to));
    },
    [go, fire],
  );

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.target instanceof HTMLInputElement) return;
      const cmd = commandFor(e, classes.length);
      if (!cmd) return;
      e.preventDefault();
      switch (cmd.type) {
        case "class": {
          const c = classes[cmd.position];
          /* v8 ignore next -- commandFor only yields positions below classes.length */
          if (c) dispatch({ type: "setActiveClass", classId: c.id });
          break;
        }
        case "next":
          goTo(idx + 1);
          break;
        case "prev":
          goTo(idx - 1);
          break;
        case "delete":
          dispatch({ type: "deleteSelected" });
          break;
        case "undo":
          dispatch({ type: "undo" });
          break;
        case "redo":
          dispatch({ type: "redo" });
          break;
        case "repeat":
          dispatch({ type: "replaceAll", boxes: lastBoxes.current });
          break;
        case "deselect":
          dispatch({ type: "select", index: null });
          break;
      }
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
    };
  }, [classes, goTo, idx]);

  const point = (e: MouseEvent<HTMLCanvasElement>): Point => {
    const r = e.currentTarget.getBoundingClientRect();
    return toImage(vp.current, { x: e.clientX - r.left, y: e.clientY - r.top });
  };

  const onMouseDown = (e: MouseEvent<HTMLCanvasElement>) => {
    const s = stateRef.current;
    const { drag: d, select } = beginDrag(s.boxes, s.selected, point(e), vp.current);
    drag.current = d;
    if (d.kind !== "resize") dispatch({ type: "select", index: select });
  };

  const onMouseMove = (e: MouseEvent<HTMLCanvasElement>) => {
    const d = drag.current;
    if (!d || !current) return;
    const step = dragTo(d, point(e), current.width, current.height);
    drag.current = step.drag;
    if (step.update) dispatch({ type: "update", ...step.update });
    redraw();
  };

  const onMouseUp = () => {
    const d = drag.current;
    drag.current = null;
    const box = current && finishDraw(d, current.width, current.height, vp.current.scale);
    if (box) dispatch({ type: "add", box });
    redraw();
  };

  const addImages = useCallback((added: ImageT[]) => {
    setImages((all) => [...all, ...added]);
  }, []);

  // Thumbnails are made in the background: while some are pending, look again every few seconds
  // (at most THUMB_POLL_LIMIT times) and take over only the thumbnail fields.
  const thumbsPending = images.some((im) => im.thumbnail_status === "pending");
  const polls = useRef(0);
  useEffect(() => {
    if (!thumbsPending) {
      polls.current = 0;
      return;
    }
    if (polls.current >= THUMB_POLL_LIMIT) return;
    const t = setTimeout(() => {
      polls.current += 1;
      fire(
        api.images(project.id).then((fresh) => {
          const byId = new Map(fresh.map((im) => [im.id, im]));
          setImages((all) =>
            all.map((im) => {
              const f = byId.get(im.id);
              return f && f.thumbnail_status !== im.thumbnail_status
                ? {
                    ...im,
                    thumbnail_status: f.thumbnail_status,
                    thumbnail_url: f.thumbnail_url ?? null,
                  }
                : im;
            }),
          );
        }),
      );
    }, THUMB_POLL_MS);
    return () => {
      clearTimeout(t);
    };
  }, [images, thumbsPending, project.id, fire]);

  const addClass = async (name: string): Promise<boolean> => {
    try {
      const c = await api.addClass(project.id, name);
      setClasses((all) => [...all, c]);
      if (!classes.length) dispatch({ type: "setActiveClass", classId: c.id });
      return true;
    } catch (e) {
      setError(errorMessage(e));
      return false;
    }
  };

  return {
    classes,
    images,
    idx,
    error,
    activeClass: state.activeClass,
    goTo,
    selectClass: (classId: number) => {
      dispatch({ type: "setActiveClass", classId });
    },
    addImages,
    addClass,
    onMouseDown,
    onMouseMove,
    onMouseUp,
  };
}
