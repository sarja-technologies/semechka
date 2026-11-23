// Client-side deterministic mirror of backend/semechka/prompt_override.py for instant UI preview.
// The server stays authoritative (and also runs lightweight <=4B LLM semantic fallback when needed).

export type PromptOverrideResult = {
  overrides: {
    seconds?: number;
    output_fps?: number;
    aspect?: string;
    quality?: string;
  };
  errors: string[];
  notes: string[];
  mode?: 'clip' | 'film';
};

const WORD_NUMS: Record<string, number> = {
  one: 1, two: 2, three: 3, four: 4, five: 5, six: 6, seven: 7, eight: 8,
  nine: 9, ten: 10, eleven: 11, twelve: 12, thirteen: 13, fourteen: 14, fifteen: 15,
  sixteen: 16, seventeen: 17, eighteen: 18, nineteen: 19, twenty: 20, thirty: 30,
  forty: 40, fifty: 50, sixty: 60
};
const WORD_PAT = Object.keys(WORD_NUMS).join('|');
const DUR_MIN_RE = new RegExp(`\\b(\\d+(?:\\.\\d+)?|${WORD_PAT})\\s*[-\\s]?\\s*(?:min(?:ute)?s?)\\b`, 'gi');
const DUR_HALF_MIN_RE = /\bhalf\s+(?:a\s+)?minute\b/i;
const DUR_SEC_RE = new RegExp(`\\b(\\d+(?:\\.\\d+)?|${WORD_PAT})\\s*[-\\s]?\\s*(?:seconds?|secs?|s)(?=\\b|[\\s,.;:!?)]|$)`, 'gi');
const DUR_FALSE_POS_RE = /\b(?:19\d0s|20[0-2]0s|[2-9]0s|iphone\s*\d+s|galaxy\s*s\d+)\b/gi;
const OR_DUR_RE = /\b\d+\s*(?:or|to|-)\s*\d+\s*[-\s]?(?:seconds?|secs?|s)\b/i;
const FPS_RE = /\b(\d{2,3})\s*[-\s]?\s*(?:fps|frames?\s+per\s+second|frame\s+rate)\b/gi;
const OR_FPS_RE = /\b\d{2,3}\s*(?:or|\/)\s*\d{2,3}\s*(?:fps|frames?\s+per\s+second)\b/i;
const ASPECT_NUM_RE = /\b(\d{1,2})\s*[:x×/]\s*(\d{1,2})\b/g;
const UNSUPPORTED_RES_RE = /\b(4k|8k|2160p|4320p|480p|360p)\b/gi;

const ALLOWED_FPS = new Set([24, 30, 48, 60]);
const ALLOWED_ASPECTS = new Set(['16:9', '9:16', '4:3', '1:1']);
const UNSUPPORTED_ASPECTS = new Set(['21:9', '3:2', '2:3', '4:5', '5:4', '3:4', '2:1']);

function numVal(raw: string): number | null {
  const low = raw.trim().toLowerCase();
  if (low in WORD_NUMS) return WORD_NUMS[low];
  const n = Number(low);
  return Number.isFinite(n) ? n : null;
}

export function previewPromptOverrides(
  prompt: string,
  opts: { minSeconds?: number; maxSeconds?: number; modelMax?: number; modelName?: string; allowFilm?: boolean; filmMaxSeconds?: number } = {}
): PromptOverrideResult {
  const text = (prompt || '').trim();
  const overrides: PromptOverrideResult['overrides'] = {};
  const errors: string[] = [];
  const notes: string[] = [];
  let mode: 'clip' | 'film' = 'clip';
  if (!text) return { overrides, errors, notes, mode };

  const minS = opts.minSeconds ?? 4;
  const maxS = opts.maxSeconds ?? 15;
  const modelMax = opts.modelMax ?? maxS;
  const modelName = opts.modelName || 'This model';
  const allowFilm = Boolean(opts.allowFilm);
  const filmMax = opts.filmMaxSeconds ?? 180;

  // Duration
  if (OR_DUR_RE.test(text)) {
    notes.push('Ignored ambiguous duration range in prompt.');
  } else {
    const durs = new Set<number>();
    if (DUR_HALF_MIN_RE.test(text)) durs.add(30);
    for (const m of text.matchAll(DUR_MIN_RE)) {
      const v = numVal(m[1]);
      if (v !== null) durs.add(Math.round(v * 60 * 1000) / 1000);
    }
    const cleaned = text.replace(DUR_FALSE_POS_RE, ' ');
    for (const m of cleaned.matchAll(DUR_SEC_RE)) {
      const full = m[0].trim().toLowerCase();
      const rawV = m[1].trim().toLowerCase();
      if (full.endsWith('s') && !/(?:sec|secs|second|seconds)$/.test(full) && !/^\d+(?:\.\d+)?$/.test(rawV)) continue;
      const v = numVal(rawV);
      if (v !== null) durs.add(Math.round(v * 1000) / 1000);
    }
    if (durs.size === 1) {
      const sec = [...durs][0];
      if (sec < minS - 1e-9) {
        errors.push(`Prompt requested ${sec}s, which is shorter than ${modelName}'s minimum of ${minS}s.`);
      } else if (sec > maxS + 1e-9) {
        if (allowFilm && sec <= filmMax + 1e-9) {
          mode = 'film';
          overrides.seconds = Math.abs(sec - Math.round(sec)) < 1e-6 ? Math.round(sec) : Math.round(sec * 100) / 100;
          notes.push(`Long-form film (${overrides.seconds}s): will generate a multi-shot film plan.`);
        } else if (allowFilm && sec > filmMax + 1e-9) {
          errors.push(`Prompt requested ${sec}s, which exceeds the supported long-form film limit of ${filmMax}s.`);
        } else {
          errors.push(`Prompt requested ${sec}s, which exceeds ${modelName}'s supported ${minS}–${modelMax}s single-clip range.`);
        }
      } else {
        overrides.seconds = Math.abs(sec - Math.round(sec)) < 1e-6 ? Math.round(sec) : Math.round(sec * 100) / 100;
      }
    } else if (durs.size > 1) {
      notes.push('Ignored conflicting durations in prompt.');
    }
  }

  // Output FPS
  if (OR_FPS_RE.test(text)) {
    notes.push('Ignored ambiguous FPS in prompt.');
  } else {
    const fpsSet = new Set<number>();
    for (const m of text.matchAll(FPS_RE)) fpsSet.add(Number(m[1]));
    if (fpsSet.size === 1) {
      const f = [...fpsSet][0];
      if (ALLOWED_FPS.has(f)) overrides.output_fps = f;
      else errors.push(`Prompt requested ${f} FPS, which is not supported. Supported: 24, 30, 48, 60 FPS.`);
    } else if (fpsSet.size > 1) {
      notes.push('Ignored conflicting FPS values in prompt.');
    }
  }

  // Aspect ratio
  const aspects = new Set<string>();
  const badAspects = new Set<string>();
  for (const m of text.matchAll(ASPECT_NUM_RE)) {
    const pair = `${Number(m[1])}:${Number(m[2])}`;
    if (ALLOWED_ASPECTS.has(pair)) aspects.add(pair);
    else if (UNSUPPORTED_ASPECTS.has(pair)) badAspects.add(pair);
  }
  if (/\b(?:vertical|portrait)\b/i.test(text)) aspects.add('9:16');
  if (/\b(?:landscape|widescreen|horizontal)\b/i.test(text)) aspects.add('16:9');
  if (/\b(?:square\s+(?:aspect|ratio|format|video|frame|clip)|in\s+square|aspect\s+square)\b/i.test(text)) aspects.add('1:1');
  if (aspects.size === 1 && !badAspects.size) overrides.aspect = [...aspects][0];
  else if (aspects.size > 1) notes.push('Ignored conflicting aspect ratios in prompt.');
  else if (badAspects.size && !aspects.size) errors.push(`Prompt requested aspect ratio ${[...badAspects].join(', ')}, which is not supported.`);

  // Resolution
  const resSet = new Set<string>();
  if (/\b768p\b/i.test(text)) resSet.add('768p');
  if (/\b(?:1080p|full\s*hd|fhd)\b/i.test(text)) resSet.add('1080p');
  if (/\b(?:2k|1440p|qhd)\b/i.test(text)) resSet.add('2K');
  const badRes = new Set<string>();
  for (const m of text.matchAll(UNSUPPORTED_RES_RE)) badRes.add(m[1].toUpperCase());
  if (resSet.size === 1 && !badRes.size) overrides.quality = [...resSet][0];
  else if (resSet.size > 1) notes.push('Ignored conflicting resolutions in prompt.');
  else if (badRes.size && !resSet.size) errors.push(`Prompt requested ${[...badRes].join(', ')}, which is not supported. Supported: 768p, 1080p, 2K.`);

  return { overrides, errors, notes, mode };
}

export function formatOverrideSummary(o: PromptOverrideResult['overrides']): string[] {
  const parts: string[] = [];
  if (o.seconds != null) parts.push(`${o.seconds}s`);
  if (o.output_fps != null) parts.push(`${o.output_fps} FPS`);
  if (o.quality) parts.push(o.quality);
  if (o.aspect) parts.push(o.aspect);
  return parts;
}
