import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { api, type AnnT, type ClassT, type ImageT, type PresignedT } from "../lib/api";
import { THUMB_POLL_LIMIT, THUMB_POLL_MS } from "../lib/useLabeler";
import { CANVAS, SCALE, cls, img, installCanvas, installImage, type FakeCtx } from "../test/canvas";
import { Labeler } from "./Labeler";

vi.mock("../lib/api");
const a = vi.mocked(api);

const project = { id: 1, name: "Pets" };
const BOX: AnnT = { class_id: 1, x: 10, y: 10, w: 40, h: 30 };

let ctx: FakeCtx;
let failImages = false;

interface Setup {
  classes?: ClassT[];
  images?: ImageT[];
  anns?: Record<number, AnnT[]>;
}

const flush = async () => {
  for (let i = 0; i < 5; i++) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
  }
};
const tick = async (ms: number) => {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
};

function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

async function setup({
  classes = [cls(1, "cat", "#ff0000"), cls(2, "dog", "#00ff00")],
  images = [img(1), img(2)],
  anns = {},
}: Setup = {}) {
  a.classes.mockResolvedValue(classes);
  a.images.mockResolvedValue(images);
  a.annotations.mockImplementation((id) => Promise.resolve(anns[id] ?? []));
  a.saveAnnotations.mockResolvedValue([]);
  a.imageUrl.mockResolvedValue("blob:x");
  a.exportUrl.mockImplementation((pid, fmt) => `/api/projects/${String(pid)}/export?format=${fmt}`);
  const onExit = vi.fn();
  const user = userEvent.setup({ delay: null });
  const view = render(<Labeler project={project} onExit={onExit} />);
  await flush();
  return { onExit, user, view };
}

const canvas = () => screen.getByLabelText("canvas");
const key = (k: string, extra: KeyboardEventInit = {}) =>
  fireEvent.keyDown(window, { key: k, ...extra });
/** Mouse events at image coordinates (the canvas fits the image at SCALE with no offset). */
const down = (x: number, y: number) =>
  fireEvent.mouseDown(canvas(), { clientX: x * SCALE, clientY: y * SCALE });
const move = (x: number, y: number) =>
  fireEvent.mouseMove(canvas(), { clientX: x * SCALE, clientY: y * SCALE });
const up = () => fireEvent.mouseUp(canvas());
const draw = (x1: number, y1: number, x2: number, y2: number) => {
  down(x1, y1);
  move(x2, y2);
  up();
};
const lastSave = () => a.saveAnnotations.mock.lastCall;

/** One presigned slot (upload id 7) that completes into `images[0]`. */
function mockDirectUpload(images: ImageT[]) {
  a.presignUploads.mockResolvedValue([
    {
      upload_id: 7,
      filename: images[0]?.filename ?? "",
      method: "PUT",
      url: "https://s3.test/put/7",
      headers: { "Content-Type": "image/png" },
      expires_in: 900,
    },
  ]);
  a.putObject.mockResolvedValue();
  a.completeUploads.mockResolvedValue(
    images.map((image) => ({ upload_id: 7, filename: image.filename, status: "ready", image })),
  );
}

beforeEach(() => {
  failImages = false;
  ctx = installCanvas();
  installImage(() => failImages);
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("Labeler loading and rendering", () => {
  it("loads classes, images and the first image's annotations and paints the canvas", async () => {
    await setup({ anns: { 1: [BOX] } });
    expect(a.classes).toHaveBeenCalledWith(1);
    expect(a.images).toHaveBeenCalledWith(1);
    expect(a.annotations).toHaveBeenCalledWith(1);
    expect(screen.getByRole("button", { name: "1. cat" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "2. dog" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /img1\.png/ })).toHaveClass("active");
    expect(canvas()).toHaveProperty("width", CANVAS.width);
    expect(ctx.clearRect).toHaveBeenCalledWith(0, 0, CANVAS.width, CANVAS.height);
    expect(ctx.drawImage).toHaveBeenCalledWith(expect.anything(), 0, 0, 800, 400);
    expect(ctx.strokeRect).toHaveBeenCalledWith(40, 40, 160, 120);
    expect(ctx.strokeStyle).toBe("#ff0000");
    expect(ctx.lineWidth).toBe(2);
    expect(ctx.fillRect).not.toHaveBeenCalled();
  });

  it("prefetches the next image", async () => {
    await setup();
    expect(a.imageUrl).toHaveBeenCalledWith(1);
    expect(a.imageUrl).toHaveBeenCalledWith(2);
  });

  it("falls back to white for boxes whose class is unknown", async () => {
    await setup({ anns: { 1: [{ ...BOX, class_id: 99 }] } });
    expect(ctx.strokeStyle).toBe("#fff");
  });

  it("shows export links and the thumbnail annotation counts", async () => {
    await setup({ images: [img(1, "a.png", 3), img(2, "b.png", 0)] });
    expect(screen.getByRole("link", { name: "coco" })).toHaveAttribute(
      "href",
      "/api/projects/1/export?format=coco",
    );
    expect(screen.getByRole("link", { name: "yolo" })).toHaveAttribute(
      "href",
      "/api/projects/1/export?format=yolo",
    );
    expect(screen.getByRole("link", { name: "voc" })).toHaveAttribute(
      "href",
      "/api/projects/1/export?format=voc",
    );
    expect(screen.getByRole("button", { name: /a\.png/ })).toHaveTextContent("a.png3");
    expect(screen.getByRole("button", { name: /b\.png/ })).toHaveTextContent(/^b\.png$/);
  });

  it("marks the first class active and calls onExit", async () => {
    const { onExit, user } = await setup();
    expect(screen.getByRole("button", { name: "1. cat" })).toHaveClass("active");
    expect(screen.getByRole("button", { name: "2. dog" })).not.toHaveClass("active");
    await user.click(screen.getByRole("button", { name: /Projects/ }));
    expect(onExit).toHaveBeenCalledTimes(1);
  });

  it("reports loading failures", async () => {
    a.classes.mockRejectedValue(new Error("boom"));
    a.images.mockResolvedValue([]);
    render(<Labeler project={project} onExit={vi.fn()} />);
    await flush();
    expect(screen.getByRole("alert")).toHaveTextContent("boom");
  });

  it("reports image decode failures and retries them later", async () => {
    failImages = true;
    await setup();
    expect(screen.getByRole("alert")).toHaveTextContent("could not load image");
    failImages = false;
    key("d");
    await flush();
    key("a");
    await flush();
    expect(ctx.drawImage).toHaveBeenCalled();
  });

  it("ignores late results after unmount", async () => {
    const d = deferred<AnnT[]>();
    a.classes.mockResolvedValue([cls(1, "cat")]);
    a.images.mockResolvedValue([img(1)]);
    a.annotations.mockReturnValue(d.promise);
    a.imageUrl.mockResolvedValue("blob:x");
    const { unmount } = render(<Labeler project={project} onExit={vi.fn()} />);
    await flush();
    unmount();
    d.resolve([BOX]);
    await flush();
    expect(ctx.drawImage).not.toHaveBeenCalled();
  });

  it("does not crash when the canvas has no 2d context", async () => {
    vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(null);
    await setup({ anns: { 1: [BOX] } });
    expect(ctx.drawImage).not.toHaveBeenCalled();
  });
});

describe("Labeler hotkeys", () => {
  it("1-9 pick the class at that position, ignoring positions without a class", async () => {
    await setup();
    key("2");
    expect(screen.getByRole("button", { name: "2. dog" })).toHaveClass("active");
    expect(screen.getByRole("button", { name: "1. cat" })).not.toHaveClass("active");
    key("1");
    expect(screen.getByRole("button", { name: "1. cat" })).toHaveClass("active");
    key("3");
    expect(screen.getByRole("button", { name: "1. cat" })).toHaveClass("active");
  });

  it("clicking a class activates it", async () => {
    const { user } = await setup();
    await user.click(screen.getByRole("button", { name: "2. dog" }));
    expect(screen.getByRole("button", { name: "2. dog" })).toHaveClass("active");
  });

  it("does not react to hotkeys typed into inputs, and ignores unmapped keys", async () => {
    await setup();
    fireEvent.keyDown(screen.getByLabelText("new class"), { key: "2" });
    expect(screen.getByRole("button", { name: "1. cat" })).toHaveClass("active");
    const ev = new KeyboardEvent("keydown", { key: "x", cancelable: true });
    window.dispatchEvent(ev);
    expect(ev.defaultPrevented).toBe(false);
    const mapped = new KeyboardEvent("keydown", { key: "2", cancelable: true });
    window.dispatchEvent(mapped);
    expect(mapped.defaultPrevented).toBe(true);
  });

  it("changing the class re-classes the selected box and saves it", async () => {
    await setup({ anns: { 1: [BOX] } });
    down(20, 20);
    up();
    key("2");
    await tick(400);
    expect(lastSave()).toEqual([1, [{ ...BOX, class_id: 2 }]]);
  });
});

describe("Labeler drawing and autosave", () => {
  it("draws a box with the active class, previews it while dragging and autosaves after 400ms", async () => {
    await setup();
    key("2");
    down(10, 10);
    move(40, 30);
    expect(ctx.strokeRect).toHaveBeenLastCalledWith(40, 40, 120, 80);
    expect(ctx.strokeStyle).toBe("#00ff00");
    expect(ctx.lineWidth).toBe(2);
    up();
    expect(ctx.lineWidth).toBe(3);
    expect(ctx.fillRect).toHaveBeenCalledTimes(4);
    await tick(399);
    expect(a.saveAnnotations).not.toHaveBeenCalled();
    await tick(1);
    expect(a.saveAnnotations).toHaveBeenCalledTimes(1);
    expect(lastSave()).toEqual([1, [{ class_id: 2, x: 10, y: 10, w: 30, h: 20 }]]);
    expect(screen.getByRole("button", { name: /img1\.png/ })).toHaveTextContent("img1.png1");
    await tick(2000);
    expect(a.saveAnnotations).toHaveBeenCalledTimes(1);
  });

  it("drawing in any direction normalises the box", async () => {
    await setup();
    draw(40, 30, 10, 10);
    await tick(400);
    expect(lastSave()).toEqual([1, [{ class_id: 1, x: 10, y: 10, w: 30, h: 20 }]]);
  });

  it("strips server-only fields when saving", async () => {
    await setup({ anns: { 1: [{ ...BOX, id: 77 } as AnnT] } });
    key("2");
    down(20, 20);
    up();
    key("2");
    await tick(400);
    expect(Object.keys((lastSave()?.[1] ?? [])[0] ?? {}).sort()).toEqual([
      "class_id",
      "h",
      "w",
      "x",
      "y",
    ]);
  });

  it("ignores boxes that are tiny or outside the image", async () => {
    await setup();
    draw(10, 10, 10.9, 10.9); // < 4 screen px
    draw(10, 10, 10.9, 30); // 3.6 screen px wide
    draw(-50, -50, -10, -10); // entirely outside
    draw(300, 300, 400, 400); // entirely outside
    await tick(1000);
    expect(a.saveAnnotations).not.toHaveBeenCalled();
  });

  it("accepts a box exactly 4 screen pixels wide and high", async () => {
    await setup();
    draw(10, 10, 11, 11);
    await tick(400);
    expect(lastSave()).toEqual([1, [{ class_id: 1, x: 10, y: 10, w: 1, h: 1 }]]);
  });

  it("clamps boxes that stick out of the image", async () => {
    await setup();
    draw(-10, -10, 20, 20);
    await tick(400);
    expect(lastSave()?.[1]).toEqual([{ class_id: 1, x: 0, y: 0, w: 20, h: 20 }]);
  });

  it("mouse leave ends the gesture like mouse up", async () => {
    await setup();
    down(10, 10);
    move(40, 30);
    fireEvent.mouseLeave(canvas());
    await tick(400);
    expect(a.saveAnnotations).toHaveBeenCalledTimes(1);
  });

  it("mouse move without a pressed button does nothing", async () => {
    await setup();
    ctx.strokeRect.mockClear();
    move(40, 30);
    expect(ctx.strokeRect).not.toHaveBeenCalled();
  });

  it("measures the pointer relative to the canvas position", async () => {
    await setup();
    vi.spyOn(canvas(), "getBoundingClientRect").mockReturnValue({
      left: 100,
      top: 50,
    } as DOMRect);
    fireEvent.mouseDown(canvas(), { clientX: 140, clientY: 90 });
    fireEvent.mouseMove(canvas(), { clientX: 260, clientY: 170 });
    up();
    await tick(400);
    expect(lastSave()?.[1]).toEqual([{ class_id: 1, x: 10, y: 10, w: 30, h: 20 }]);
  });

  it("reports autosave failures", async () => {
    await setup();
    a.saveAnnotations.mockRejectedValue(new Error("offline"));
    draw(10, 10, 40, 30);
    await tick(400);
    expect(screen.getByRole("alert")).toHaveTextContent("offline");
  });

  it("reports non-Error rejections as text", async () => {
    await setup();
    a.saveAnnotations.mockRejectedValue("nope");
    draw(10, 10, 40, 30);
    await tick(400);
    expect(screen.getByRole("alert")).toHaveTextContent("nope");
  });

  it("keeps edits made while a save is in flight dirty and saves them too (regression)", async () => {
    await setup();
    const first = deferred<AnnT[]>();
    a.saveAnnotations.mockReturnValueOnce(first.promise);
    draw(10, 10, 40, 30);
    await tick(400);
    expect(a.saveAnnotations).toHaveBeenCalledTimes(1);
    draw(60, 10, 90, 30);
    first.resolve([]);
    await flush();
    await tick(400);
    expect(a.saveAnnotations).toHaveBeenCalledTimes(2);
    expect(lastSave()?.[1]).toHaveLength(2);
  });
});

describe("Labeler selection, move and resize", () => {
  it("click selects the smallest box under the cursor; empty click and Esc deselect", async () => {
    await setup({ anns: { 1: [BOX, { class_id: 2, x: 15, y: 15, w: 5, h: 5 }] } });
    down(17, 17);
    up();
    expect(ctx.fillRect).toHaveBeenCalledWith(57, 57, 6, 6); // handle of the small box
    expect(ctx.fillRect).toHaveBeenCalledTimes(8); // 4 handles on mouse down's select + up redraw
    ctx.fillRect.mockClear();
    key("Escape");
    down(17, 17);
    up();
    ctx.fillRect.mockClear();
    down(80, 80); // empty area
    up();
    expect(ctx.fillRect).not.toHaveBeenCalled();
  });

  it("Delete and Backspace remove the selected box", async () => {
    await setup({ anns: { 1: [BOX, { ...BOX, x: 100 }] } });
    down(20, 20);
    up();
    key("Delete");
    await tick(400);
    expect(lastSave()?.[1]).toEqual([{ ...BOX, x: 100 }]);
    down(110, 20);
    up();
    key("Backspace");
    await tick(400);
    expect(lastSave()?.[1]).toEqual([]);
    key("Delete"); // nothing selected: no extra save
    await tick(400);
    expect(a.saveAnnotations).toHaveBeenCalledTimes(2);
  });

  it("dragging a selected box moves it, clamped to the image, as a single undo step (regression)", async () => {
    await setup({ anns: { 1: [BOX] } });
    down(20, 20);
    move(25, 25);
    move(30, 30);
    up();
    await tick(400);
    expect(lastSave()?.[1]).toEqual([{ ...BOX, x: 20, y: 20 }]);
    key("z", { ctrlKey: true });
    await tick(400);
    expect(lastSave()?.[1]).toEqual([BOX]);
    down(20, 20);
    move(400, 400); // far outside: clamped to the image
    up();
    await tick(400);
    expect(lastSave()?.[1]).toEqual([{ ...BOX, x: 160, y: 70 }]);
  });

  it("moves relative to the original box even when events arrive faster than renders", async () => {
    await setup({ anns: { 1: [BOX] } });
    down(20, 20);
    // two moves inside one act(): the second must still be computed from the original box
    act(() => {
      move(30, 30);
      move(40, 40);
    });
    up();
    await tick(400);
    expect(lastSave()?.[1]).toEqual([{ ...BOX, x: 30, y: 30 }]);
  });

  it("dragging a corner handle of the selected box resizes it", async () => {
    await setup({ anns: { 1: [BOX] } });
    down(20, 20);
    up();
    down(50, 40); // se handle
    move(60, 50);
    up();
    await tick(400);
    expect(lastSave()?.[1]).toEqual([{ class_id: 1, x: 10, y: 10, w: 50, h: 40 }]);
  });

  it.each([
    ["nw", [10, 10], [20, 20], { x: 20, y: 20, w: 30, h: 20 }],
    ["ne", [50, 10], [40, 20], { x: 10, y: 20, w: 30, h: 20 }],
    ["sw", [10, 40], [20, 30], { x: 20, y: 10, w: 30, h: 20 }],
    ["se", [50, 40], [40, 30], { x: 10, y: 10, w: 30, h: 20 }],
  ] as const)("resizes from the %s corner", async (_c, from, to, expected) => {
    await setup({ anns: { 1: [BOX] } });
    down(20, 20);
    up();
    down(from[0], from[1]);
    move(to[0], to[1]);
    up();
    await tick(400);
    expect(lastSave()?.[1]).toEqual([{ class_id: 1, ...expected }]);
  });

  it("keeps the opposite corner fixed even after dragging past it (regression)", async () => {
    await setup({ anns: { 1: [BOX] } });
    down(20, 20);
    up();
    down(50, 40);
    move(0, 0); // flips over the anchor at 10,10
    move(60, 50);
    up();
    await tick(400);
    expect(lastSave()?.[1]).toEqual([{ class_id: 1, x: 10, y: 10, w: 50, h: 40 }]);
  });

  it("clamps resizes to the image and ignores collapsing ones", async () => {
    await setup({ anns: { 1: [BOX] } });
    down(20, 20);
    up();
    down(50, 40);
    move(10, 10); // zero-size: ignored
    move(500, 500);
    up();
    await tick(400);
    expect(lastSave()?.[1]).toEqual([{ class_id: 1, x: 10, y: 10, w: 190, h: 90 }]);
  });

  it("a handle only grabs within its screen-pixel radius", async () => {
    await setup({ anns: { 1: [BOX] } });
    down(20, 20);
    up();
    // 8 screen px (2 image px) beyond the se corner: outside the 6px handle -> draws instead
    fireEvent.mouseDown(canvas(), { clientX: 50 * SCALE + 7, clientY: 40 * SCALE });
    fireEvent.mouseMove(canvas(), { clientX: 120 * SCALE, clientY: 80 * SCALE });
    up();
    await tick(400);
    expect(lastSave()?.[1]).toHaveLength(2);
    // exactly at the edge of the radius (6px in both axes) still grabs the handle
    down(20, 20);
    up();
    fireEvent.mouseDown(canvas(), { clientX: 50 * SCALE + 6, clientY: 40 * SCALE + 6 });
    fireEvent.mouseMove(canvas(), { clientX: 60 * SCALE, clientY: 50 * SCALE });
    up();
    await tick(400);
    expect(lastSave()?.[1]?.[0]).toEqual({ class_id: 1, x: 10, y: 10, w: 50, h: 40 });
  });
});

describe("Labeler stale results and deselect", () => {
  it("a slow annotation response for a previous image never overwrites the current one", async () => {
    const slow = deferred<AnnT[]>();
    await setup();
    a.annotations.mockImplementation((id) =>
      id === 2 ? slow.promise : Promise.resolve([{ ...BOX, x: 20 }]),
    );
    key("d"); // image 2: response pending
    await flush();
    key("a"); // back to image 1 before image 2 answered
    await flush();
    slow.resolve([{ ...BOX, x: 100 }]);
    await flush();
    expect(ctx.strokeRect).toHaveBeenLastCalledWith(80, 40, 160, 120);
  });

  it("Escape deselects, so Delete then removes nothing", async () => {
    await setup({ anns: { 1: [BOX] } });
    down(20, 20);
    up();
    key("Escape");
    key("Delete");
    await tick(1000);
    expect(a.saveAnnotations).not.toHaveBeenCalled();
  });
});

describe("Labeler undo / redo", () => {
  it("Ctrl+Z undoes, Ctrl+Shift+Z and Ctrl+Y redo", async () => {
    await setup();
    draw(10, 10, 40, 30);
    await tick(400);
    key("z", { ctrlKey: true });
    await tick(400);
    expect(lastSave()?.[1]).toEqual([]);
    key("Z", { ctrlKey: true, shiftKey: true });
    await tick(400);
    expect(lastSave()?.[1]).toHaveLength(1);
    key("z", { metaKey: true });
    await tick(400);
    expect(lastSave()?.[1]).toEqual([]);
    key("y", { ctrlKey: true });
    await tick(400);
    expect(lastSave()?.[1]).toHaveLength(1);
  });

  it("undo with nothing to undo is a no-op", async () => {
    await setup();
    key("z", { ctrlKey: true });
    key("y", { ctrlKey: true });
    await tick(1000);
    expect(a.saveAnnotations).not.toHaveBeenCalled();
  });
});

describe("Labeler navigation", () => {
  it("d / ArrowRight go to the next image and a / ArrowLeft back, clamped at the ends", async () => {
    await setup({ anns: { 2: [BOX] } });
    key("a");
    key("ArrowLeft");
    await flush();
    expect(a.annotations).toHaveBeenCalledTimes(1);
    key("d");
    await flush();
    expect(a.annotations).toHaveBeenLastCalledWith(2);
    expect(screen.getByRole("button", { name: /img2\.png/ })).toHaveClass("active");
    key("ArrowRight");
    key("d");
    await flush();
    expect(screen.getByRole("button", { name: /img2\.png/ })).toHaveClass("active");
    key("ArrowLeft");
    await flush();
    expect(screen.getByRole("button", { name: /img1\.png/ })).toHaveClass("active");
    key("d");
    await flush();
    key("a");
    await flush();
    expect(screen.getByRole("button", { name: /img1\.png/ })).toHaveClass("active");
  });

  it("clicking a thumbnail opens that image", async () => {
    const { user } = await setup();
    await user.click(screen.getByRole("button", { name: /img2\.png/ }));
    await flush();
    expect(a.annotations).toHaveBeenLastCalledWith(2);
  });

  it("saves unsaved edits before leaving the image", async () => {
    await setup();
    draw(10, 10, 40, 30);
    key("d");
    await flush();
    expect(a.saveAnnotations).toHaveBeenCalledTimes(1);
    expect(lastSave()?.[0]).toBe(1);
    expect(screen.getByRole("button", { name: /img1\.png/ })).toHaveTextContent("1");
    await tick(1000);
    expect(a.saveAnnotations).toHaveBeenCalledTimes(1);
  });

  it("does not save when nothing changed", async () => {
    await setup();
    key("d");
    await flush();
    expect(a.saveAnnotations).not.toHaveBeenCalled();
  });

  it("R copies the previous image's boxes onto the current one", async () => {
    await setup();
    draw(10, 10, 40, 30);
    key("d");
    await flush();
    key("r");
    await tick(400);
    expect(lastSave()).toEqual([2, [{ class_id: 1, x: 10, y: 10, w: 30, h: 20 }]]);
  });

  it("R keeps the last non-empty set when an image without boxes is skipped", async () => {
    await setup({ images: [img(1), img(2), img(3)] });
    draw(10, 10, 40, 30);
    key("d");
    await flush();
    key("d"); // image 2 has no boxes
    await flush();
    key("r");
    await tick(400);
    expect(lastSave()?.[0]).toBe(3);
    expect(lastSave()?.[1]).toHaveLength(1);
  });

  it("R repeats boxes that were loaded, not only ones drawn in this session", async () => {
    await setup({ anns: { 1: [BOX] } });
    key("d");
    await flush();
    key("r");
    await tick(400);
    expect(lastSave()).toEqual([2, [BOX]]);
  });

  it("R with no earlier boxes does not change anything visible", async () => {
    await setup();
    key("r");
    await tick(400);
    expect(lastSave()).toEqual([1, []]);
  });

  it("handles a project without images and picks up the first upload (regression)", async () => {
    const { user } = await setup({ images: [] });
    key("d");
    key("a");
    await flush();
    mockDirectUpload([img(5, "new.png")]);
    await user.upload(
      screen.getByLabelText("upload"),
      new File(["x"], "new.png", { type: "image/png" }),
    );
    await flush();
    expect(screen.getByRole("button", { name: /new\.png/ })).toHaveClass("active");
    expect(a.annotations).toHaveBeenCalledWith(5);
  });
});

describe("Labeler upload and classes", () => {
  it("uploads the chosen files straight to storage and appends the new images", async () => {
    const { user } = await setup();
    mockDirectUpload([img(3, "c.png")]);
    const files = [new File(["x"], "c.png", { type: "image/png" })];
    await user.upload(screen.getByLabelText("upload"), files);
    await flush();
    expect(a.presignUploads).toHaveBeenCalledWith(1, [
      { filename: "c.png", content_type: "image/png", size: 1 },
    ]);
    expect(a.putObject).toHaveBeenCalledWith(
      expect.objectContaining({ url: "https://s3.test/put/7" }),
      files[0],
      expect.any(Function),
    );
    expect(a.completeUploads).toHaveBeenCalledWith(1, [7]);
    expect(screen.getByRole("button", { name: /c\.png/ })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /img1\.png/ })).toBeInTheDocument();
    expect(screen.getByLabelText("upload progress")).toHaveTextContent("added");
  });

  it("does not call the API when no file is chosen", async () => {
    await setup();
    fireEvent.change(screen.getByLabelText("upload"), { target: { files: [] } });
    await flush();
    expect(a.presignUploads).not.toHaveBeenCalled();
  });

  it("treats a change event without a file list as no files", async () => {
    await setup();
    fireEvent.change(screen.getByLabelText("upload"), { target: { files: null } });
    await flush();
    expect(a.presignUploads).not.toHaveBeenCalled();
  });

  it("shows a per-file error when the upload fails and lets the list be cleared", async () => {
    const { user } = await setup();
    a.presignUploads.mockRejectedValue(new Error("too big"));
    await user.upload(
      screen.getByLabelText("upload"),
      new File(["x"], "c.png", { type: "image/png" }),
    );
    await flush();
    expect(screen.getByLabelText("upload progress")).toHaveTextContent("c.pngfailedtoo big");
    await user.click(screen.getByRole("button", { name: "Clear list" }));
    expect(screen.queryByLabelText("upload progress")).not.toBeInTheDocument();
  });

  it("reports each file on its own row, including ones refused before upload", async () => {
    await setup();
    mockDirectUpload([img(3, "c.png")]);
    fireEvent.change(screen.getByLabelText("upload"), {
      target: {
        files: [
          new File(["x"], "c.png", { type: "image/png" }),
          new File(["x"], "notes.txt", { type: "text/plain" }),
        ],
      },
    });
    await flush();
    const rows = screen.getAllByRole("listitem");
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveTextContent("c.pngadded");
    expect(rows[1]).toHaveTextContent("notes.txtfailednot a supported image type");
  });

  it("disables the picker while an upload runs and hides Clear until it is done", async () => {
    const { user } = await setup();
    const gate = deferred<PresignedT[]>();
    a.presignUploads.mockReturnValue(gate.promise);
    await user.upload(
      screen.getByLabelText("upload"),
      new File(["x"], "c.png", { type: "image/png" }),
    );
    await flush();
    expect(screen.getByLabelText("upload")).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Clear list" })).not.toBeInTheDocument();
    gate.reject(new Error("stop"));
    await flush();
    expect(screen.getByLabelText("upload")).toBeEnabled();
  });

  it("uploading does not reload the image or discard unsaved boxes (regression)", async () => {
    const { user } = await setup();
    draw(10, 10, 40, 30);
    mockDirectUpload([img(3, "c.png")]);
    await user.upload(
      screen.getByLabelText("upload"),
      new File(["x"], "c.png", { type: "image/png" }),
    );
    await flush();
    expect(a.annotations).toHaveBeenCalledTimes(1);
    await tick(400);
    expect(lastSave()?.[1]).toHaveLength(1);
  });

  it("adds a class, clears the input and keeps the existing one active", async () => {
    const { user } = await setup();
    a.addClass.mockResolvedValue(cls(3, "bird"));
    await user.type(screen.getByLabelText("new class"), "bird");
    await user.click(screen.getByRole("button", { name: "+" }));
    await flush();
    expect(a.addClass).toHaveBeenCalledWith(1, "bird");
    expect(screen.getByRole("button", { name: "3. bird" })).not.toHaveClass("active");
    expect(screen.getByLabelText("new class")).toHaveValue("");
    key("3");
    expect(screen.getByRole("button", { name: "3. bird" })).toHaveClass("active");
  });

  it("the first class of an empty project becomes active", async () => {
    const { user } = await setup({ classes: [] });
    a.addClass.mockResolvedValue(cls(1, "cat"));
    await user.type(screen.getByLabelText("new class"), "cat");
    await user.click(screen.getByRole("button", { name: "+" }));
    await flush();
    expect(screen.getByRole("button", { name: "1. cat" })).toHaveClass("active");
  });

  it("ignores empty names", async () => {
    const { user } = await setup();
    await user.click(screen.getByRole("button", { name: "+" }));
    expect(a.addClass).not.toHaveBeenCalled();
  });

  it("reports a failed class creation and keeps the typed name", async () => {
    const { user } = await setup();
    a.addClass.mockRejectedValue(new Error("409 duplicate"));
    await user.type(screen.getByLabelText("new class"), "cat");
    await user.click(screen.getByRole("button", { name: "+" }));
    await flush();
    expect(screen.getByRole("alert")).toHaveTextContent("409 duplicate");
    expect(screen.getByLabelText("new class")).toHaveValue("cat");
  });

  it("adding a class does not reload annotations or wipe the undo history (regression)", async () => {
    const { user } = await setup();
    draw(10, 10, 40, 30);
    await tick(400);
    a.addClass.mockResolvedValue(cls(3, "bird"));
    await user.type(screen.getByLabelText("new class"), "bird");
    await user.click(screen.getByRole("button", { name: "+" }));
    await flush();
    expect(a.annotations).toHaveBeenCalledTimes(1);
    key("z", { ctrlKey: true });
    await tick(400);
    expect(lastSave()?.[1]).toEqual([]);
  });

  it("an autosave does not reload the image or wipe the undo history (regression)", async () => {
    await setup();
    draw(10, 10, 40, 30);
    await tick(400);
    expect(a.annotations).toHaveBeenCalledTimes(1);
    key("z", { ctrlKey: true });
    await tick(400);
    expect(a.saveAnnotations).toHaveBeenCalledTimes(2);
  });
});

describe("Labeler thumbnails", () => {
  const thumb = (id: number, url: string | null, status: ImageT["thumbnail_status"] = "ready") => ({
    ...img(id),
    thumbnail_url: url,
    thumbnail_status: status,
  });

  it("shows the thumbnail next to the name, and a blank where there is none", async () => {
    await setup({ images: [thumb(1, "https://s3.test/t/1"), thumb(2, null, "failed")] });
    const first = screen.getByRole("button", { name: /img1\.png/ });
    expect(first.querySelector("img")).toHaveAttribute("src", "https://s3.test/t/1");
    expect(first.querySelector("img")).toHaveAttribute("loading", "lazy");
    const second = screen.getByRole("button", { name: /img2\.png/ });
    expect(second.querySelector("img")).toBeNull();
    expect(second.querySelector(".thumb-blank")).not.toBeNull();
  });

  it("polls while thumbnails are pending and takes over only the thumbnail fields", async () => {
    await setup({ images: [thumb(1, null, "pending"), thumb(2, "https://s3.test/t/2")] });
    expect(a.images).toHaveBeenCalledTimes(1);
    a.images.mockResolvedValue([
      { ...thumb(1, "https://s3.test/t/1"), annotation_count: 99 },
      thumb(2, "https://s3.test/t/2"),
    ]);
    await tick(THUMB_POLL_MS);
    expect(a.images).toHaveBeenCalledTimes(2);
    const first = screen.getByRole("button", { name: /img1\.png/ });
    expect(first.querySelector("img")).toHaveAttribute("src", "https://s3.test/t/1");
    // the count belongs to local edits and is not overwritten by the poll
    expect(first).not.toHaveTextContent("99");
    // nothing pending any more: polling stops
    await tick(THUMB_POLL_MS * 3);
    expect(a.images).toHaveBeenCalledTimes(2);
  });

  it("ignores images the poll no longer returns and gives up after the limit", async () => {
    await setup({ images: [thumb(1, null, "pending")] });
    a.images.mockResolvedValue([]);
    for (let i = 0; i < THUMB_POLL_LIMIT + 5; i++) await tick(THUMB_POLL_MS);
    expect(a.images).toHaveBeenCalledTimes(1 + THUMB_POLL_LIMIT);
  });

  it("shows a failed thumbnail as blank after polling", async () => {
    await setup({ images: [thumb(1, null, "pending")] });
    a.images.mockResolvedValue([thumb(1, null, "failed")]);
    await tick(THUMB_POLL_MS);
    expect(
      screen.getByRole("button", { name: /img1\.png/ }).querySelector(".thumb-blank"),
    ).not.toBeNull();
    await tick(THUMB_POLL_MS * 3);
    expect(a.images).toHaveBeenCalledTimes(2);
  });

  it("reports a failing poll", async () => {
    await setup({ images: [thumb(1, null, "pending")] });
    a.images.mockRejectedValue(new Error("offline"));
    await tick(THUMB_POLL_MS);
    expect(screen.getByRole("alert")).toHaveTextContent("offline");
  });
});
