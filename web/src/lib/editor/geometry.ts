// Pure geometry & Canvas2D compositing shared by Preview and Inspector:
// renders video + image clips, scale/x/y/opacity/crop/rotate/flip, transitions, V2 overlays, and animated text overlays.
import { DEFAULT_STUDIO_FONTS, type Aspect, type Clip, type Crop, type Doc, type Fit, type StudioFont, type TextOverlay, type TransitionType } from './types';

export type Dim = { w: number; h: number };
export const ASPECTS: Record<Exclude<Aspect, 'source'>, [number, number]> = {
  '16:9': [16, 9],
  '9:16': [9, 16],
  '1:1': [1, 1],
  '4:3': [4, 3],
  '3:4': [3, 4],
  '21:9': [21, 9]
};

export const rotated = (src: Dim, rot: number): Dim => (rot === 90 || rot === 270 ? { w: src.h, h: src.w } : src);
export const shown = (src: Dim, c: Pick<Clip, 'rotate' | 'crop'>): Dim => (c.crop ? { w: c.crop.w, h: c.crop.h } : rotated(src, c.rotate));

export function canvasRatio(doc: Doc, dim: (assetId: string) => Dim | null): number {
  const a = doc.canvas.aspect;
  if (a !== 'source') return ASPECTS[a][0] / ASPECTS[a][1];
  const c = doc.clips.find((x) => (x.track ?? 0) === 0) ?? doc.clips[0];
  const d = c ? dim(c.asset) : null;
  if (!c || !d) return 16 / 9;
  const s = shown(d, c);
  return s.w / s.h;
}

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

export function placement(s: Dim, W: number, H: number, fit: Fit): { sx: number; sy: number } {
  if (fit === 'stretch') return { sx: W / s.w, sy: H / s.h };
  const k = fit === 'cover' ? Math.max(W / s.w, H / s.h) : Math.min(W / s.w, H / s.h);
  return { sx: k, sy: k };
}

export type VisualSource = HTMLVideoElement | HTMLImageElement | HTMLCanvasElement;

function sourceDims(el: VisualSource): Dim {
  if (el instanceof HTMLVideoElement) return { w: el.videoWidth, h: el.videoHeight };
  if (el instanceof HTMLImageElement) return { w: el.naturalWidth, h: el.naturalHeight };
  return { w: el.width, h: el.height };
}

/** Draw one visual layer (video or image) onto `ctx` with crop, rotate, flip, fit, scale, x/y offset, and opacity. */
export function drawVisualLayer(
  ctx: CanvasRenderingContext2D,
  media: VisualSource,
  clip: Clip,
  W: number,
  H: number,
  fit: Fit,
  opts: { clear?: boolean; bg?: string; alpha?: number } = {}
): void {
  if (opts.clear) {
    ctx.fillStyle = opts.bg || '#000000';
    ctx.fillRect(0, 0, W, H);
  }
  const { w: vw, h: vh } = sourceDims(media);
  if (!vw || !vh) return;
  const swap = clip.rotate === 90 || clip.rotate === 270;
  const rw = swap ? vh : vw, rh = swap ? vw : vh;
  const crop = clip.crop ?? { x: 0, y: 0, w: rw, h: rh };
  const { sx, sy } = placement({ w: crop.w, h: crop.h }, W, H, fit);
  const scale = Number.isFinite(clip.scale) ? clip.scale : 1;
  const ox = (Number.isFinite(clip.x) ? clip.x : 0) * (W / 2);
  const oy = (Number.isFinite(clip.y) ? clip.y : 0) * (H / 2);
  const alpha = Math.max(0, Math.min(1, (opts.alpha ?? 1) * (clip.opacity ?? 1)));

  ctx.save();
  ctx.globalAlpha *= alpha;
  ctx.translate(W / 2 + ox, H / 2 + oy);
  ctx.scale(sx * scale, sy * scale);
  ctx.translate(-(crop.x + crop.w / 2 - rw / 2), -(crop.y + crop.h / 2 - rh / 2));
  ctx.beginPath();
  ctx.rect(crop.x - rw / 2, crop.y - rh / 2, crop.w, crop.h);
  ctx.clip();
  if (clip.flip) ctx.scale(-1, 1);
  ctx.rotate((clip.rotate * Math.PI) / 180);
  ctx.drawImage(media, -vw / 2, -vh / 2);
  ctx.restore();
}

/** Backward-compatible single-clip draw helper. */
export function drawClip(ctx: CanvasRenderingContext2D, video: VisualSource, clip: Clip, W: number, H: number, fit: Fit): void {
  drawVisualLayer(ctx, video, clip, W, H, fit, { clear: true, bg: '#000000' });
}

/** Composite two main-track frames during a transition window (`progress` 0..1), matching FFmpeg xfade types. */
export function drawTransition(
  ctx: CanvasRenderingContext2D,
  fromCanvas: HTMLCanvasElement,
  toCanvas: HTMLCanvasElement,
  type: Exclude<TransitionType, 'none'>,
  progress: number,
  W: number,
  H: number,
  bg = '#000000'
): void {
  const p = Math.max(0, Math.min(1, progress));
  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, W, H);
  if (type === 'crossfade') {
    ctx.drawImage(fromCanvas, 0, 0, W, H);
    ctx.save();
    ctx.globalAlpha = p;
    ctx.drawImage(toCanvas, 0, 0, W, H);
    ctx.restore();
  } else if (type === 'fadeblack') {
    ctx.save();
    if (p < 0.5) {
      ctx.globalAlpha = 1 - p * 2;
      ctx.drawImage(fromCanvas, 0, 0, W, H);
    } else {
      ctx.globalAlpha = (p - 0.5) * 2;
      ctx.drawImage(toCanvas, 0, 0, W, H);
    }
    ctx.restore();
  } else if (type === 'wipeleft') {
    ctx.drawImage(fromCanvas, 0, 0, W, H);
    const x = W * (1 - p);
    ctx.save();
    ctx.beginPath();
    ctx.rect(x, 0, W - x, H);
    ctx.clip();
    ctx.drawImage(toCanvas, 0, 0, W, H);
    ctx.restore();
  } else if (type === 'wiperight') {
    ctx.drawImage(fromCanvas, 0, 0, W, H);
    ctx.save();
    ctx.beginPath();
    ctx.rect(0, 0, W * p, H);
    ctx.clip();
    ctx.drawImage(toCanvas, 0, 0, W, H);
    ctx.restore();
  } else if (type === 'slideleft') {
    const dx = Math.round(W * p);
    ctx.drawImage(fromCanvas, -dx, 0, W, H);
    ctx.drawImage(toCanvas, W - dx, 0, W, H);
  } else if (type === 'slideright') {
    const dx = Math.round(W * p);
    ctx.drawImage(fromCanvas, dx, 0, W, H);
    ctx.drawImage(toCanvas, dx - W, 0, W, H);
  }
}

/** Render an animated text overlay onto `ctx` with exact font, weight, alignment, backdrop, and animation. */
export function drawTextOverlay(
  ctx: CanvasRenderingContext2D,
  item: TextOverlay,
  opacity: number,
  offsetYRef: number,
  W: number,
  H: number,
  fonts: StudioFont[] = DEFAULT_STUDIO_FONTS
): void {
  if (opacity <= 0.005 || !item.text) return;
  const scaleY = H / 720;
  const px = Math.max(10, Math.round(item.size * scaleY));
  const fontCss = fonts.find((f) => f.id === item.font)?.css ?? DEFAULT_STUDIO_FONTS[0].css;
  const weight = item.weight === 'bold' ? '700' : '400';
  const lines = item.text.split('\n');
  const lineHeight = px * 1.24;

  ctx.save();
  ctx.globalAlpha *= opacity;
  ctx.font = `${weight} ${px}px ${fontCss}`;
  ctx.textBaseline = 'middle';
  ctx.textAlign = item.align;

  const cx = item.x * W;
  const cy = item.y * H + offsetYRef * scaleY;
  const totalH = lines.length * lineHeight;
  const widths = lines.map((l) => ctx.measureText(l).width);
  const maxW = Math.max(1, ...widths);

  if (item.bg) {
    const padX = Math.round(14 * scaleY);
    const padY = Math.round(8 * scaleY);
    let bx = cx - maxW / 2 - padX;
    if (item.align === 'left') bx = cx - padX;
    else if (item.align === 'right') bx = cx - maxW - padX;
    const by = cy - totalH / 2 - padY;
    ctx.fillStyle = item.bg;
    ctx.save();
    ctx.globalAlpha *= 0.72;
    ctx.beginPath();
    const rad = Math.round(8 * scaleY);
    ctx.roundRect(bx, by, maxW + padX * 2, totalH + padY * 2, rad);
    ctx.fill();
    ctx.restore();
  }

  ctx.fillStyle = item.color || '#ffffff';
  ctx.shadowColor = 'rgba(0, 0, 0, 0.75)';
  ctx.shadowBlur = Math.max(2, Math.round(4 * scaleY));
  ctx.shadowOffsetX = Math.round(1.5 * scaleY);
  ctx.shadowOffsetY = Math.round(1.5 * scaleY);

  const startY = cy - totalH / 2 + lineHeight / 2;
  lines.forEach((line, i) => {
    ctx.fillText(line, cx, startY + i * lineHeight);
  });
  ctx.restore();
}
