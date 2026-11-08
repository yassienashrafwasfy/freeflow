import { CORNERS, HANDLE, cornerPoint } from "./drag";
import { toScreen, type Rect, type Viewport } from "./geometry";
import type { LBox } from "./labelState";

export interface Scene {
  image: CanvasImageSource;
  imageWidth: number;
  imageHeight: number;
  viewport: Viewport;
  canvasWidth: number;
  canvasHeight: number;
  boxes: readonly LBox[];
  selected: number | null;
  colorOf: (classId: number) => string;
  /** Rubber-band rectangle of an in-progress draw gesture. */
  preview: { rect: Rect; color: string } | null;
}

export function drawScene(ctx: CanvasRenderingContext2D, scene: Scene): void {
  const { viewport: v } = scene;
  ctx.clearRect(0, 0, scene.canvasWidth, scene.canvasHeight);
  ctx.drawImage(
    scene.image,
    v.offsetX,
    v.offsetY,
    scene.imageWidth * v.scale,
    scene.imageHeight * v.scale,
  );
  const outline = (r: Rect, color: string, selected: boolean) => {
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
  scene.boxes.forEach((b, i) => {
    outline(b, scene.colorOf(b.class_id), i === scene.selected);
  });
  if (scene.preview) outline(scene.preview.rect, scene.preview.color, false);
}
