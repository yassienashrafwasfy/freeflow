import type { ClassT, ImageT } from "../lib/api";

/** Canvas is 800x400 and the image 200x100, so the fit scale is 4 with no offset. */
export const CANVAS = { width: 800, height: 400 };
export const SCALE = 4;

export interface FakeCtx {
  clearRect: ReturnType<typeof vi.fn>;
  drawImage: ReturnType<typeof vi.fn>;
  strokeRect: ReturnType<typeof vi.fn>;
  fillRect: ReturnType<typeof vi.fn>;
  strokeStyle: string;
  fillStyle: string;
  lineWidth: number;
}

export function installCanvas(): FakeCtx {
  const ctx: FakeCtx = {
    clearRect: vi.fn(),
    drawImage: vi.fn(),
    strokeRect: vi.fn(),
    fillRect: vi.fn(),
    strokeStyle: "",
    fillStyle: "",
    lineWidth: 0,
  };
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(
    ctx as unknown as CanvasRenderingContext2D,
  );
  Object.defineProperty(HTMLCanvasElement.prototype, "clientWidth", {
    configurable: true,
    get: () => CANVAS.width,
  });
  Object.defineProperty(HTMLCanvasElement.prototype, "clientHeight", {
    configurable: true,
    get: () => CANVAS.height,
  });
  return ctx;
}

/** Replaces `Image` so that setting `src` fires `onload` (or `onerror` when `fail()` is true). */
export function installImage(fail: () => boolean = () => false): void {
  class FakeImage {
    onload: (() => void) | null = null;
    onerror: (() => void) | null = null;
    naturalWidth = 200;
    naturalHeight = 100;
    set src(_url: string) {
      queueMicrotask(() => {
        if (fail()) this.onerror?.();
        else this.onload?.();
      });
    }
  }
  vi.stubGlobal("Image", FakeImage);
}

export const cls = (id: number, name: string, color = "#ff0000"): ClassT => ({
  id,
  name,
  color,
  position: id,
});

export const img = (id: number, filename = `img${String(id)}.png`, count = 0): ImageT => ({
  id,
  filename,
  width: 200,
  height: 100,
  annotation_count: count,
  thumbnail_status: "ready",
  thumbnail_url: null,
});
