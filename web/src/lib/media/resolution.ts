// Quality + aspect ratio (+ "Enhance to 2K") for every picture and video screen. The server decides everything (backend/semechka/media_res.py): which size the model
// is asked for, what is trimmed or enlarged afterwards and by which method. This file only reads what /api/media/options published and names it.

export type ResPlan = {
  quality: string; aspect: string; enhance_2k: boolean; supported: boolean; reason: string | null;
  target: { w: number; h: number }; twok: { w: number; h: number } | null;
  native: { w: number; h: number } | null; native_estimate?: { w: number; h: number };
  scaling: 'exact' | 'trim' | 'fit' | 'down' | 'up_plain' | 'up_ai' | null; native_output: boolean; ai: boolean; note: string;
};
export type ResSpec = {
  qualities: { id: string; label: string }[]; default_quality: string;
  aspects: { id: string; label: string; name: string }[]; default_aspect: string;
  targets: Record<string, [number, number]>; twok: Record<string, [number, number]>;
};
export type ResState = { quality: string; aspect: string; enhance2k: boolean };
export type ModelRes = { plans: Record<string, ResPlan> } | null | undefined;

export const defaultRes = (spec?: ResSpec | null): ResState => ({ quality: spec?.default_quality ?? '1080p', aspect: spec?.default_aspect ?? '16:9', enhance2k: false });

/** The request fields every generation route takes. */
export const resParams = (r: ResState): Record<string, unknown> => ({ quality: r.quality, aspect: r.aspect, ...(r.enhance2k ? { enhance_2k: true } : {}) });

export const planFor = (res: ModelRes, r: ResState): ResPlan | undefined => res?.plans?.[`${r.aspect}|${r.quality}${r.enhance2k ? '|2k' : ''}`];

/** Why a shape cannot be chosen for this model, or '' when it can. */
export function aspectBlock(res: ModelRes, quality: string, aspect: string): string {
  const p = res?.plans?.[`${aspect}|${quality}`];
  return p && !p.supported ? p.reason ?? 'This model cannot make that shape.' : '';
}

const dims = (d?: { w: number; h: number } | null) => (d ? `${d.w}×${d.h}` : '');

/** One honest sentence under the two lists: what will be made and how. The server wrote it; this adds the 2K size. */
export function readout(p: ResPlan | undefined, spec: ResSpec | null | undefined, r: ResState): string {
  if (!p) {
    const t = spec?.targets?.[`${r.aspect}|${r.quality}`];
    return t ? `${t[0]}×${t[1]}` : '';
  }
  if (!p.supported) return p.reason ?? '';
  return p.note;
}

export const sizeLabel = (w?: number | null, h?: number | null) => (w && h ? `${w}×${h}` : '');

export type JobStage = 'generating' | 'enhancing' | 'interpolating' | 'encoding' | 'finalizing' | 'complete';
export const STAGES: { id: JobStage; label: string }[] = [
  { id: 'generating', label: 'Generating' },
  { id: 'enhancing', label: 'Enhancing resolution' },
  { id: 'interpolating', label: 'Interpolating FPS' },
  { id: 'encoding', label: 'Encoding' },
  { id: 'complete', label: 'Complete' }
];

/** The stage of a job as the server reports it; null for a job made without a quality choice (older requests). */
export const stageOf = (job: any): JobStage | null => (job?.stage as JobStage | undefined) ?? null;

export type Variant = 'final' | 'enhanced_2k' | 'original';
export const variantOf = (a: any): Variant | null => (a?.params?.res?.variant as Variant | undefined) ?? null;

/** What a result file is, in words: its size and how it was made. */
export function variantLabel(a: any): string {
  const r = a?.params?.res;
  if (!r) return '';
  const size = sizeLabel(a.width, a.height);
  if (r.variant === 'original') return `Original, ${size}`;
  const how = r.method === 'seedvr2' ? 'AI upscaled' : r.scaling === 'up_plain' ? 'resized' : r.scaling === 'down' ? 'scaled down' : r.method === 'native' ? 'native' : 'native';
  return `${r.variant === 'enhanced_2k' ? '2K' : r.quality}, ${size} (${how})`;
}

/** Assets of a job grouped for the result view: the asked-for file, the optional 2K copy and the original. */
export function variantsOf(assets: any[] | undefined) {
  const list = assets ?? [];
  const by = (v: Variant) => list.find((a) => variantOf(a) === v);
  const final = by('final') ?? list.find((a) => !variantOf(a)) ?? list[0];
  return { final, twok: by('enhanced_2k'), original: by('original'), tagged: list.some((a) => variantOf(a)) };
}

/** How one result file came to be, in a sentence (honest: AI enlargement is only claimed where it was done). */
export function howMade(a: any): string {
  const r = a?.params?.res;
  if (!r) return '';
  const from = r.from?.w && r.from?.h ? `${r.from.w}×${r.from.h}` : '';
  const fpsNote = r.fps_method === 'rife_v4.26' && r.output_fps ? ` Interpolated to ${Math.round(r.output_fps)} FPS with RIFE.` : '';
  if (r.variant === 'original') return 'The model’s own result, as it came out.';
  if (r.method === 'seedvr2') return `Made at ${from || 'the model’s size'}, then enlarged with AI upscaling.${fpsNote}`;
  if (r.scaling === 'up_plain') return `Made at ${from || 'the model’s size'}, then resized (no new detail).${fpsNote}`;
  if (r.scaling === 'down') return `Made at ${from || 'the model’s size'}, then scaled down.${fpsNote}`;
  if (r.scaling === 'trim') return `Made natively${from ? ` at ${from}` : ''}; a sliver at the edge was trimmed to fit the shape.${fpsNote}`;
  if (r.scaling === 'fit') return `Made natively${from ? ` at ${from}` : ''}; adjusted by less than 3 % to the exact size.${fpsNote}`;
  return `Made natively at this size.${fpsNote}`;
}

/** The one of the four shapes closest to a picture's own shape: what a picture that is edited or animated starts from, so nothing is trimmed or extended until the person asks. */
export function nearestAspect(w?: number | null, h?: number | null): string | null {
  if (!w || !h) return null;
  const shapes: [string, number][] = [['16:9', 16 / 9], ['9:16', 9 / 16], ['4:3', 4 / 3], ['1:1', 1]];
  return shapes.reduce((best, s) => (Math.abs(Math.log(w / h / s[1])) < Math.abs(Math.log(w / h / best[1])) ? s : best))[0];
}
