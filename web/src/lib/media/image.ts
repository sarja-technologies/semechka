// The picture side of generation. A picture is made by one model at one size and shown exactly as the engine returned it: there is no quality tier,
// no "Enhance to 2K", no length or frame rate here (those are video settings, lib/media/videoSettings.ts), and nothing runs after the model.
// Everything offered comes from /api/media/options -> models[].image (backend/semechka/media_image.py): the sizes the model really makes and the settings it
// supports. Making a finished picture larger is a separate action the person starts on the result (components/media/ImageUpscale.svelte).

export type ImageSize = { w: number; h: number; ratio: string; name: string; tier: 'standard' | 'large' };
export type ImageSizes = {
  policy: 'list' | 'range' | 'source' | 'none';
  sizes: ImageSize[]; default: { w: number; h: number } | null;
  free: { lo: number; hi: number; multiple: number; max_pixels: number | null } | null;
  follows_source: boolean;
};
export type ImageControls = {
  negative_prompt: boolean; seed: boolean; steps: [number, number] | null; default_steps?: number | null; guidance: [number, number] | null; default_guidance?: number | null;
  speed: boolean; schedulers: string[]; default_scheduler?: string | null;
};
export type ImageOptions = { sizes: ImageSizes; controls: ImageControls };

/** What a person has chosen for one picture. Empty strings mean "the model's own default". */
export type ImageChoice = { size: string; seed: string; negative: string; steps: string; guidance: string; scheduler: string; speed: '' | 'fast' | 'quality' };
export const emptyChoice = (): ImageChoice => ({ size: '', seed: '', negative: '', steps: '', guidance: '', scheduler: '', speed: '' });

export const sizeKey = (s: { w: number; h: number }) => `${s.w}x${s.h}`;
export const parseSize = (v: string): { w: number; h: number } | null => {
  const m = /^(\d+)x(\d+)$/.exec(v.trim());
  return m ? { w: Number(m[1]), h: Number(m[2]) } : null;
};

/** The shapes the model makes, in the order offered, each with the sizes it comes in. */
export function shapesOf(o: ImageSizes | undefined | null): { ratio: string; name: string; sizes: ImageSize[] }[] {
  const out: { ratio: string; name: string; sizes: ImageSize[] }[] = [];
  for (const s of o?.sizes ?? []) {
    let g = out.find((x) => x.ratio === s.ratio);
    if (!g) out.push((g = { ratio: s.ratio, name: s.name, sizes: [] }));
    g.sizes.push(s);
  }
  return out;
}

/** The size to start on: the model's own default when it is one of the offered sizes, else the first one. '' when the model follows the picture it is given. */
export function startSize(o: ImageSizes | undefined | null): string {
  if (!o || !o.sizes.length) return '';
  const d = o.default;
  if (d && o.sizes.some((s) => s.w === d.w && s.h === d.h)) return sizeKey(d);
  return sizeKey(o.sizes[0]);
}

/** The request for one picture: only what the model supports and the person set. Never a quality tier, a 2K flag, a length or a frame rate. */
export function imageParams(c: ImageChoice, o: ImageOptions | undefined | null, opts: { editParams: boolean; advanced?: boolean } = { editParams: false }): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  const sz = parseSize(c.size);
  if (sz && !o?.sizes.follows_source) { out.width = sz.w; out.height = sz.h; }
  const k = o?.controls;
  if (c.seed.trim() !== '' && Number.isInteger(Number(c.seed)) && Number(c.seed) >= 0) out.seed = Number(c.seed);
  if (k?.negative_prompt && c.negative.trim()) out.negative_prompt = c.negative.trim();
  if (k?.speed && c.speed) out.speed = c.speed;
  if (k?.steps && opts.editParams && c.steps && Number(c.steps) > 0 && !(k.speed && c.speed === 'fast')) out.steps = Number(c.steps);
  if (k?.guidance && c.guidance && Number(c.guidance) >= 0 && String(c.guidance).trim() !== '') out.guidance = Number(c.guidance);
  if (k?.schedulers?.length && c.scheduler && k.schedulers.includes(c.scheduler)) out.scheduler = c.scheduler;
  return out;
}

/** Fields that must never be part of a picture request (the server refuses them too). Used by tests and as a last guard before sending. */
export const FOREIGN = ['quality', 'aspect', 'enhance_2k', 'seconds', 'frames', 'fps', 'output_fps', 'prompt_override', 'media_attachments', 'upscale', 'sharpen'] as const;
export const withoutForeign = <T extends Record<string, unknown>>(p: T): T => { const o = { ...p }; for (const k of FOREIGN) delete (o as any)[k]; return o; };

/** A size as the person reads it: "1344 × 768 · 16:9". */
export const sizeLabel = (s: { w: number; h: number; ratio?: string }) => `${s.w} × ${s.h}${s.ratio ? ` · ${s.ratio}` : ''}`;

/** The model's settings worth showing, so the Settings area is empty (and not shown) for a model that publishes none of them. */
export function hasSettings(o: ImageOptions | undefined | null, editParams: boolean): boolean {
  const k = o?.controls;
  return !!k && (k.negative_prompt || k.speed || (editParams && !!k.steps) || !!k.guidance || k.schedulers.length > 0 || k.seed);
}
