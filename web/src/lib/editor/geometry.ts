// Pure geometry shared by the preview and the inspector: what shape a clip has once rotated and cropped, and how it sits on the canvas.
import type { Aspect, Clip, Crop, Doc, Fit } from './types';

export type Dim = { w: number; h: number };
export const ASPECTS: Record<Exclude<Aspect, 'source'>, [number, number]> = { '16:9': [16, 9], '9:16': [9, 16], '1:1': [1, 1], '4:3': [4, 3], '3:4': [3, 4], '21:9': [21, 9] };

/** The picture as people see it after the clip's rotation (the file's own width and height are already the displayed ones). */
export const rotated = (src: Dim, rot: number): Dim => (rot === 90 || rot === 270 ? { w: src.h, h: src.w } : src);
/** The part of the rotated picture that remains after the crop. */
export const shown = (src: Dim, c: Pick<Clip, 'rotate' | 'crop'>): Dim => (c.crop ? { w: c.crop.w, h: c.crop.h } : rotated(src, c.rotate));

/** Width / height of the canvas: the chosen shape, or that of the first clip when the project follows its source. */
export function canvasRatio(doc: Doc, dim: (assetId: string) => Dim | null): number {
  const a = doc.canvas.aspect;
  if (a !== 'source') return ASPECTS[a][0] / ASPECTS[a][1];
  const c = doc.clips[0], d = c ? dim(c.asset) : null;
  if (!c || !d) return 16 / 9;
  const s = shown(d, c);
  return s.w / s.h;
}

/** A centred crop of the given shape inside the (rotated) picture, in whole even pixels. null = no crop. */
export function centredCrop(src: Dim, rot: number, ratio: number | null): Crop | null {
  if (!ratio) return null;
  const r = rotated(src, rot);
  let w = r.w, h = Math.round(r.w / ratio);
  if (h > r.h) { h = r.h; w = Math.round(r.h * ratio); }
  w -= w % 2; h -= h % 2;
  if (w >= r.w && h >= r.h) return null;
  const x = Math.floor((r.w - w) / 2), y = Math.floor((r.h - h) / 2);
  return { x: x - (x % 2), y: y - (y % 2), w, h };
}

/** Where a clip's picture lands on a canvas of W × H: the scale on each axis (contain, cover or stretch). */
export function placement(s: Dim, W: number, H: number, fit: Fit): { sx: number; sy: number } {
  if (fit === 'stretch') return { sx: W / s.w, sy: H / s.h };
  const k = fit === 'cover' ? Math.max(W / s.w, H / s.h) : Math.min(W / s.w, H / s.h);
  return { sx: k, sy: k };
}

/** Draw the current frame of `video` for `clip` on the canvas context, the way the export will compose it. */
export function drawClip(ctx: CanvasRenderingContext2D, video: HTMLVideoElement, clip: Clip, W: number, H: number, fit: Fit): void {
  ctx.fillStyle = '#000'; ctx.fillRect(0, 0, W, H);
  const vw = video.videoWidth, vh = video.videoHeight;
  if (!vw || !vh) return;
  const swap = clip.rotate === 90 || clip.rotate === 270;
  const rw = swap ? vh : vw, rh = swap ? vw : vh;
  const crop = clip.crop ?? { x: 0, y: 0, w: rw, h: rh };
  const { sx, sy } = placement({ w: crop.w, h: crop.h }, W, H, fit);
  ctx.save();
  ctx.translate(W / 2, H / 2); ctx.scale(sx, sy);
  ctx.translate(-(crop.x + crop.w / 2 - rw / 2), -(crop.y + crop.h / 2 - rh / 2));
  ctx.beginPath(); ctx.rect(crop.x - rw / 2, crop.y - rh / 2, crop.w, crop.h); ctx.clip();
  if (clip.flip) ctx.scale(-1, 1);
  ctx.rotate((clip.rotate * Math.PI) / 180);
  ctx.drawImage(video, -vw / 2, -vh / 2);
  ctx.restore();
}
