// Model-aware video generation settings for the Chat composer: pure state, persistence, validation and request-payload
// building. Everything offered comes from what /api/media/options published for the chosen model; nothing is guessed.
import { planDuration, type DurationPlan, type DurationSpec } from './duration.ts';
import { aspectBlock, defaultRes, planFor, resParams, type ModelRes, type ResSpec, type ResState } from './resolution.ts';

export type SpeedMode = '' | 'fast' | 'quality';

export type VideoModelOpt = {
  id: string;
  alias?: string;
  negative_prompt?: boolean;
  audio?: boolean;
  speed_switch?: boolean;
  steps_fixed?: number | null;
  fast_steps?: number | null;
  mode_fast_steps?: Record<string, number>;
  controls_note?: string | null;
  schedulers?: string[];
  limits?: {
    resolutions?: number[][];
    steps?: [number, number] | number[];
    guidance?: [number, number] | number[];
    [k: string]: any;
  };
  defaults?: {
    width?: number;
    height?: number;
    steps?: number;
    guidance?: number;
    seconds?: number;
    [k: string]: any;
  };
  duration?: DurationSpec;
  resolution?: ModelRes;
};

export type ModelVideoOverrides = {
  resolution: string;   // '' = Auto (from quality + aspect), or 'WxH' (explicit native resolution)
  steps: string;        // '' = model default
  guidance: string;     // '' = model default
  negative: string;
  fps: number | null;
  speed: SpeedMode;
  scheduler: string;
};

export type VideoSettingsState = {
  quality: string;
  aspect: string;
  aspectTouched: boolean;
  enhance2k: boolean;
  seconds: number;
  secsTouched: boolean;
  outputFps: number;
  promptOverride: boolean;
  seed: string;
  byModel: Record<string, ModelVideoOverrides>;
};

export const OUTPUT_FPS_OPTIONS = [24, 30, 48, 60] as const;

const ASPECT_RATIOS: Record<string, number> = {
  '16:9': 16 / 9,
  '9:16': 9 / 16,
  '4:3': 4 / 3,
  '1:1': 1
};
const ASPECT_TOL = 0.04;
const SPEED_FAST_STEPS = 4;
const SPEED_QUALITY_DEFAULT_STEPS = 20;

export const emptyOverrides = (): ModelVideoOverrides => ({
  resolution: '',
  steps: '',
  guidance: '',
  negative: '',
  fps: null,
  speed: '',
  scheduler: ''
});

export function defaultVideoSettings(spec?: ResSpec | null): VideoSettingsState {
  const base = defaultRes(spec);
  return {
    quality: base.quality,
    aspect: base.aspect,
    aspectTouched: false,
    enhance2k: false,
    seconds: 0,
    secsTouched: false,
    outputFps: 24,
    promptOverride: false,
    seed: '',
    byModel: {}
  };
}

export function overridesFor(state: VideoSettingsState, modelId: string | null | undefined): ModelVideoOverrides {
  if (!modelId) return emptyOverrides();
  return state.byModel[modelId] ?? emptyOverrides();
}

// ---- model capability queries (pure, from /api/media/options) -----------------------------------------------------
export const hasSteps = (m: VideoModelOpt | null | undefined): boolean =>
  Array.isArray(m?.limits?.steps) && m!.limits!.steps!.length >= 2;

export const hasGuidance = (m: VideoModelOpt | null | undefined): boolean =>
  Array.isArray(m?.limits?.guidance) && m!.limits!.guidance!.length >= 2;

export const hasSpeedSwitch = (m: VideoModelOpt | null | undefined): boolean => Boolean(m?.speed_switch);

/** Fixed step count for workflows whose sampling steps cannot be configured (e.g. LTX-2.3 8-step distilled sigmas). */
export const fixedStepsOf = (m: VideoModelOpt | null | undefined): number | null =>
  !hasSteps(m) && typeof m?.steps_fixed === 'number' && Number.isInteger(m.steps_fixed) && m.steps_fixed > 0 ? m.steps_fixed : null;

/** Exact Fast-mode step count for a speed-switch model (e.g. 8 for MiniMax H3 T2V/I2V, 4 for H3 R2V or Wan 2.2 14B). */
export const fastStepsFor = (m: VideoModelOpt | null | undefined, refMode = false): number => {
  if (refMode && typeof m?.mode_fast_steps?.r2v === 'number' && m.mode_fast_steps.r2v > 0) return m.mode_fast_steps.r2v;
  if (typeof m?.fast_steps === 'number' && m.fast_steps > 0) return m.fast_steps;
  if (typeof m?.mode_fast_steps?.t2v === 'number' && m.mode_fast_steps.t2v > 0) return m.mode_fast_steps.t2v;
  return SPEED_FAST_STEPS;
};

/** Default Quality-mode (or standard) step count for display. */
export const defaultStepsOf = (m: VideoModelOpt | null | undefined): number | null => {
  if (typeof m?.defaults?.steps === 'number' && m.defaults.steps > 0) return m.defaults.steps;
  if (hasSpeedSwitch(m) && hasSteps(m)) return SPEED_QUALITY_DEFAULT_STEPS;
  return null;
};

export const isQualityOnlyControls = (m: VideoModelOpt | null | undefined): boolean =>
  hasSpeedSwitch(m) && (hasSteps(m) || hasGuidance(m) || Boolean(m?.negative_prompt));

export const needsGuidanceForNegative = (m: VideoModelOpt | null | undefined): boolean =>
  Boolean(m?.negative_prompt) && hasGuidance(m) && (m?.defaults?.guidance === 1 || /guidance above 1/i.test(m?.controls_note ?? ''));

export const hasFpsOverride = (m: VideoModelOpt | null | undefined): boolean => Boolean(m?.duration?.fps_configurable);

export const hasSchedulers = (m: VideoModelOpt | null | undefined): boolean =>
  Array.isArray(m?.schedulers) && m!.schedulers!.length > 0;

export type ResolutionChoice = { v: string; w: number; h: number; label: string };

/** Native resolutions the model supports that match `aspect` within the server's 4% aspect tolerance, smallest to largest. */
export function aspectResolutions(m: VideoModelOpt | null | undefined, aspect: string): ResolutionChoice[] {
  const list = m?.limits?.resolutions ?? [];
  const ratio = ASPECT_RATIOS[aspect];
  const seen = new Set<string>();
  const out: ResolutionChoice[] = [];
  for (const r of list) {
    if (!Array.isArray(r) || r.length < 2) continue;
    const w = Number(r[0]), h = Number(r[1]);
    if (!Number.isInteger(w) || !Number.isInteger(h) || w <= 0 || h <= 0) continue;
    if (ratio && Math.abs(w / h / ratio - 1) > ASPECT_TOL) continue;
    const v = `${w}x${h}`;
    if (seen.has(v)) continue;
    seen.add(v);
    out.push({ v, w, h, label: `${w} × ${h}` });
  }
  out.sort((a, b) => a.w * a.h - b.w * b.h || a.w - b.w);
  return out;
}

/** Every native resolution the model supports (fallback when the model has no media_res plan). */
export function allResolutions(m: VideoModelOpt | null | undefined): ResolutionChoice[] {
  const list = m?.limits?.resolutions ?? [];
  const seen = new Set<string>();
  const out: ResolutionChoice[] = [];
  for (const r of list) {
    if (!Array.isArray(r) || r.length < 2) continue;
    const w = Number(r[0]), h = Number(r[1]);
    if (!Number.isInteger(w) || !Number.isInteger(h) || w <= 0 || h <= 0) continue;
    const v = `${w}x${h}`;
    if (seen.has(v)) continue;
    seen.add(v);
    out.push({ v, w, h, label: `${w} × ${h}` });
  }
  return out;
}

export function resStateOf(state: VideoSettingsState): ResState {
  return { quality: state.quality, aspect: state.aspect, enhance2k: false };
}

/** Compact summary shown alongside the composer without expanding generation settings, e.g. `10s · 60 FPS · 1080p · 16:9`. */
export function compactVideoSummary(
  state: VideoSettingsState,
  m: VideoModelOpt | null | undefined,
  overrides?: { seconds?: number; output_fps?: number; aspect?: string; quality?: string } | null
): string {
  const parts: string[] = [];
  const sec = overrides?.seconds ?? (state.seconds > 0 ? state.seconds : m?.duration?.default ?? m?.defaults?.seconds ?? 5);
  if (sec > 0) parts.push(`${Math.round(sec * 10) / 10}s`);
  const fps = overrides?.output_fps ?? state.outputFps ?? (m?.duration?.fps || 24);
  if (fps > 0) parts.push(`${fps} FPS`);
  const q = overrides?.quality ?? state.quality;
  if (q) parts.push(q);
  const a = overrides?.aspect ?? state.aspect;
  if (a) parts.push(a);
  return parts.join(' · ');
}

/** Adapt persisted/current settings to `m` without losing per-model overrides stored for other models. */
export function reconcileForModel(
  state: VideoSettingsState,
  m: VideoModelOpt | null | undefined,
  resSpec: ResSpec | null | undefined,
  maxSeconds: number | null = null
): VideoSettingsState {
  if (!m) return state;
  const next: VideoSettingsState = { ...state, byModel: { ...state.byModel } };
  const ov: ModelVideoOverrides = { ...overridesFor(next, m.id) };

  // Quality: keep valid quality or fall back to spec default
  if (resSpec?.qualities?.length && !resSpec.qualities.some((q) => q.id === next.quality)) {
    next.quality = resSpec.default_quality;
  }

  // Aspect ratio: if this model cannot make the chosen shape, move to the first shape it can
  if (m.resolution && resSpec?.aspects?.length) {
    if (aspectBlock(m.resolution, next.quality, next.aspect)) {
      const ok = resSpec.aspects.find((a) => !aspectBlock(m.resolution, next.quality, a.id));
      if (ok) next.aspect = ok.id;
    }
  }

  // Explicit native resolution: keep only if still valid for this model (and matching aspect when using media_res)
  if (ov.resolution) {
    const valid = m.resolution ? aspectResolutions(m, next.aspect) : allResolutions(m);
    if (!valid.some((x) => x.v === ov.resolution)) ov.resolution = '';
  }

  // Duration: if the user hasn't picked one yet, follow the model's own default; otherwise keep their target so planDuration clamps it honestly
  if (m.duration?.available) {
    if (!next.secsTouched || !(next.seconds > 0)) {
      next.seconds = m.defaults?.seconds ?? m.duration.default;
    } else if (maxSeconds && next.seconds > maxSeconds) {
      const p = planDuration(next.seconds, m.duration, { fps: ov.fps, maxSeconds });
      if (p) next.seconds = p.seconds;
    }
  }

  // FPS override: clear if not configurable or out of range
  if (ov.fps !== null) {
    const r = m.duration?.fps_range;
    if (!hasFpsOverride(m) || !r || ov.fps < r[0] || ov.fps > r[1]) ov.fps = null;
  }

  // Scheduler: clear if not offered
  if (ov.scheduler && !(m.schedulers ?? []).includes(ov.scheduler)) ov.scheduler = '';

  // Speed mode: clear if model doesn't have speed_switch
  if (ov.speed && !hasSpeedSwitch(m)) ov.speed = '';

  next.byModel[m.id] = ov;
  return next;
}

/** Whether `state` is in Fast mode on a quality_only model (where negative prompt / guidance / custom steps are fixed). */
export function isFastLocked(m: VideoModelOpt | null | undefined, ov: ModelVideoOverrides): boolean {
  return isQualityOnlyControls(m) && ov.speed === 'fast';
}

/** Validate the current video settings for `m`. Returns a plain sentence when sending should be blocked, else ''. */
export function validateVideoSettings(
  state: VideoSettingsState,
  m: VideoModelOpt | null | undefined,
  resSpec: ResSpec | null | undefined,
  opts: { maxSeconds?: number | null; editParams?: boolean; durationRaw?: string | null } = {}
): string {
  if (!m) return '';
  const ov = overridesFor(state, m.id);
  const maxSeconds = opts.maxSeconds ?? null;
  const editParams = opts.editParams ?? true;

  // Duration
  if (m.duration) {
    if (!m.duration.available) return m.duration.why ?? 'This model cannot make a clip within your limits.';
    if (opts.durationRaw !== undefined && opts.durationRaw !== null) {
      const t = opts.durationRaw.trim();
      const n = Number(t.replace(',', '.'));
      if (!t || !Number.isFinite(n) || n <= 0) return 'Enter a duration in seconds greater than zero.';
    }
    const dp = planDuration(state.seconds, m.duration, { fps: ov.fps, maxSeconds });
    if (!dp) return m.duration.why ?? 'Enter a valid duration in seconds.';
    if (maxSeconds && dp.seconds > maxSeconds + 1e-9) return `This organisation allows clips up to ${maxSeconds} s.`;
  }

  // Resolution / Quality / Aspect
  const useRes = Boolean(resSpec && m.resolution);
  if (useRes) {
    const wantsResPlan = !ov.resolution || state.enhance2k;
    if (wantsResPlan) {
      const rp = planFor(m.resolution, resStateOf(state));
      if (rp && !rp.supported) return rp.reason ?? 'This model cannot make that aspect ratio.';
    }
    if (ov.resolution) {
      const valid = aspectResolutions(m, state.aspect);
      if (!valid.some((x) => x.v === ov.resolution)) return 'Pick a supported resolution for this model and aspect ratio.';
    }
  }

  // Seed
  const seedRaw = String(state.seed ?? '').trim();
  if (seedRaw !== '') {
    const n = Number(seedRaw);
    if (!Number.isInteger(n) || n < 0 || n > 2147483647) return 'Seed must be a whole number from 0 to 2147483647 (or blank for random).';
  }

  // FPS override
  if (ov.fps !== null && hasFpsOverride(m)) {
    const [lo, hi] = m.duration!.fps_range;
    if (!Number.isInteger(ov.fps) || ov.fps < lo || ov.fps > hi) return `Frame rate must be between ${lo} and ${hi}.`;
  }

  const fastLocked = isFastLocked(m, ov);

  // Steps
  const stepsRaw = String(ov.steps ?? '').trim();
  if (stepsRaw !== '' && editParams && hasSteps(m) && !fastLocked) {
    const [lo, hi] = m.limits!.steps!;
    const n = Number(stepsRaw);
    if (!Number.isInteger(n) || n < lo || n > hi) return `Inference steps must be a whole number between ${lo} and ${hi}.`;
  }

  // Guidance
  const guidRaw = String(ov.guidance ?? '').trim();
  let guidVal: number | null = m.defaults?.guidance ?? null;
  if (guidRaw !== '' && hasGuidance(m) && !fastLocked) {
    const [lo, hi] = m.limits!.guidance!;
    const n = Number(guidRaw);
    if (!Number.isFinite(n) || n < lo || n > hi) return `Guidance must be between ${lo} and ${hi}.`;
    guidVal = n;
  }

  // Negative prompt needing guidance > 1 (e.g. LTX-2.3)
  if (ov.negative.trim() && m.negative_prompt && !fastLocked && needsGuidanceForNegative(m)) {
    if (guidVal === null || guidVal <= 1.0) {
      const hi = m.limits?.guidance?.[1] ?? 4;
      return `Set guidance above 1 (up to ${hi}) to use a negative prompt on this model.`;
    }
  }

  return '';
}

/** Build the exact `media` payload sent to /api/chat/conversations/{id}/generate or /api/media/jobs. */
export function buildVideoParams(
  state: VideoSettingsState,
  m: VideoModelOpt | null | undefined,
  resSpec: ResSpec | null | undefined,
  opts: { maxSeconds?: number | null; editParams?: boolean } = {}
): Record<string, unknown> {
  if (!m) return {};
  const ov = overridesFor(state, m.id);
  const out: Record<string, unknown> = {};
  const useRes = Boolean(resSpec && m.resolution);
  const editParams = opts.editParams ?? true;
  const maxSeconds = opts.maxSeconds ?? null;

  // Resolution / Quality / Aspect / Enhance to 2K
  if (useRes) {
    if (!ov.resolution) {
      Object.assign(out, resParams(resStateOf(state)));
    } else {
      const [w, h] = ov.resolution.split('x').map(Number);
      if (w > 0 && h > 0) {
        out.width = w;
        out.height = h;
      }
      if (state.enhance2k) {
        Object.assign(out, resParams(resStateOf(state)));
      }
    }
  } else {
    const pick = ov.resolution || (m.defaults?.width && m.defaults?.height ? `${m.defaults.width}x${m.defaults.height}` : '');
    if (pick) {
      const [w, h] = pick.split('x').map(Number);
      if (w > 0 && h > 0) {
        out.width = w;
        out.height = h;
      }
    }
  }

  // Duration in seconds (+ optional configurable FPS)
  if (m.duration) {
    const dp: DurationPlan | null = planDuration(state.seconds, m.duration, { fps: ov.fps, maxSeconds });
    if (dp) {
      out.seconds = dp.seconds;
      if (ov.fps !== null && hasFpsOverride(m)) out.fps = ov.fps;
    }
  }

  // Output FPS (24 / 30 / 48 / 60 FPS — automatic RIFE interpolation when > native FPS)
  if (state.outputFps && OUTPUT_FPS_OPTIONS.includes(state.outputFps as any)) {
    out.output_fps = state.outputFps;
  }

  // Prompt Override flag
  if (state.promptOverride) {
    out.prompt_override = true;
  }

  // Seed
  const seedRaw = String(state.seed ?? '').trim();
  if (seedRaw !== '') {
    const n = Number(seedRaw);
    if (Number.isInteger(n) && n >= 0) out.seed = n;
  }

  const fastLocked = isFastLocked(m, ov);

  // Speed switch & Inference steps (only where the model actually supports them; never silently clamp or drop)
  const stepsRaw = String(ov.steps ?? '').trim();
  const parsedSteps = stepsRaw !== '' && Number.isInteger(Number(stepsRaw)) ? Number(stepsRaw) : null;
  if (hasSpeedSwitch(m)) {
    const fastN = fastStepsFor(m);
    if (ov.speed === 'fast') {
      out.speed = 'fast';
      out.steps = fastN;
    } else if (ov.speed === 'quality') {
      out.speed = 'quality';
      if (editParams && hasSteps(m) && parsedSteps !== null) {
        out.steps = parsedSteps;
      } else {
        out.steps = defaultStepsOf(m) ?? SPEED_QUALITY_DEFAULT_STEPS;
      }
    } else if (editParams && hasSteps(m) && parsedSteps !== null) {
      out.steps = parsedSteps;
      if (parsedSteps >= m.limits!.steps![0]) out.speed = 'quality';
    }
  } else if (editParams && hasSteps(m) && parsedSteps !== null) {
    out.steps = parsedSteps;
  }

  // Guidance (only where the model publishes a guidance range, and not in Fast-locked mode)
  const guidRaw = String(ov.guidance ?? '').trim();
  if (!fastLocked && hasGuidance(m) && guidRaw !== '' && Number.isFinite(Number(guidRaw))) {
    out.guidance = Number(guidRaw);
  }

  // Negative prompt (only where supported and not Fast-locked)
  if (!fastLocked && m.negative_prompt && ov.negative.trim()) {
    out.negative_prompt = ov.negative.trim();
  }

  // Scheduler (only where supported)
  if (hasSchedulers(m) && ov.scheduler && m.schedulers!.includes(ov.scheduler)) {
    out.scheduler = ov.scheduler;
  }

  return out;
}

/** Count how many non-default Advanced settings are active for `m`, for the collapsed Advanced summary badge. */
export function advancedActiveCount(
  state: VideoSettingsState,
  m: VideoModelOpt | null | undefined,
  editParams = true,
  useRes = Boolean(m?.resolution)
): number {
  if (!m) return 0;
  const ov = overridesFor(state, m.id);
  const fastLocked = isFastLocked(m, ov);
  let n = 0;
  if (String(state.seed ?? '').trim() !== '') n++;
  if (hasSpeedSwitch(m) && ov.speed) n++;
  if (!fastLocked && editParams && hasSteps(m) && String(ov.steps ?? '').trim() !== '') n++;
  if (!fastLocked && hasGuidance(m) && String(ov.guidance ?? '').trim() !== '') n++;
  if (!fastLocked && m.negative_prompt && ov.negative.trim() !== '') n++;
  if (hasFpsOverride(m) && ov.fps !== null) n++;
  if (hasSchedulers(m) && ov.scheduler !== '') n++;
  return n;
}

/** Honest readout sentence for the current Quality / Aspect / Resolution / Enhance-to-2K combination. */
export function resolutionSummary(state: VideoSettingsState, m: VideoModelOpt | null | undefined, resSpec: ResSpec | null | undefined): { text: string; unsupported: boolean } {
  if (!m) return { text: '', unsupported: false };
  const ov = overridesFor(state, m.id);
  const useRes = Boolean(resSpec && m.resolution);
  if (!useRes) {
    const pick = ov.resolution || (m.defaults?.width && m.defaults?.height ? `${m.defaults.width}x${m.defaults.height}` : '');
    return { text: pick ? `Generated natively at ${pick.replace('x', '×')}.` : '', unsupported: false };
  }
  const rp = planFor(m.resolution, resStateOf(state));
  if (!ov.resolution) {
    if (!rp) {
      const t = resSpec?.targets?.[`${state.aspect}|${state.quality}`];
      return { text: t ? `${t[0]}×${t[1]}` : '', unsupported: false };
    }
    return { text: rp.supported ? rp.note : (rp.reason ?? ''), unsupported: !rp.supported };
  }
  const nat = ov.resolution.replace('x', '×');
  if (!state.enhance2k) {
    return { text: `Generated natively at ${nat} (${state.aspect}, no upscaling).`, unsupported: false };
  }
  if (rp && !rp.supported) return { text: rp.reason ?? '', unsupported: true };
  const tgt = resSpec?.targets?.[`${state.aspect}|${state.quality}`];
  const twok = resSpec?.twok?.[state.aspect];
  const tgtTxt = tgt ? `${tgt[0]}×${tgt[1]}` : state.quality;
  const twokTxt = twok ? ` and 2K (${twok[0]}×${twok[1]})` : ' and 2K';
  return { text: `Generated at ${nat}, then enhanced to ${state.quality} (${tgtTxt})${twokTxt}.`, unsupported: false };
}

// ---- persistence across normal navigation (per user, in sessionStorage) -------------------------------------------
const storageKey = (uid: string) => `sem.video-settings.${uid}`;

export function loadVideoSettings(uid: string, resSpec?: ResSpec | null, storage?: Pick<Storage, 'getItem'>): VideoSettingsState {
  const base = defaultVideoSettings(resSpec);
  const store = storage ?? (typeof sessionStorage !== 'undefined' ? sessionStorage : undefined);
  if (!store || !uid) return base;
  try {
    const raw = JSON.parse(store.getItem(storageKey(uid)) ?? 'null');
    if (!raw || typeof raw !== 'object') return base;
    const byModel: Record<string, ModelVideoOverrides> = {};
    if (raw.byModel && typeof raw.byModel === 'object') {
      for (const [k, v] of Object.entries(raw.byModel)) {
        if (!v || typeof v !== 'object') continue;
        const o = v as Record<string, any>;
        byModel[k] = {
          resolution: typeof o.resolution === 'string' ? o.resolution : '',
          steps: typeof o.steps === 'string' ? o.steps : '',
          guidance: typeof o.guidance === 'string' ? o.guidance : '',
          negative: typeof o.negative === 'string' ? o.negative : '',
          fps: typeof o.fps === 'number' && Number.isInteger(o.fps) && o.fps > 0 ? o.fps : null,
          speed: o.speed === 'fast' || o.speed === 'quality' ? o.speed : '',
          scheduler: typeof o.scheduler === 'string' ? o.scheduler : ''
        };
      }
    }
    const migratedQ = Boolean(raw.enhance2k) ? '2K' : (typeof raw.quality === 'string' && raw.quality ? raw.quality : base.quality);
    const outFps = typeof raw.outputFps === 'number' && OUTPUT_FPS_OPTIONS.includes(raw.outputFps as any) ? raw.outputFps : 24;
    return {
      quality: migratedQ,
      aspect: typeof raw.aspect === 'string' && raw.aspect ? raw.aspect : base.aspect,
      aspectTouched: Boolean(raw.aspectTouched),
      enhance2k: false,
      seconds: typeof raw.seconds === 'number' && Number.isFinite(raw.seconds) && raw.seconds > 0 ? raw.seconds : 0,
      secsTouched: Boolean(raw.secsTouched),
      outputFps: outFps,
      promptOverride: Boolean(raw.promptOverride),
      seed: typeof raw.seed === 'string' ? raw.seed : '',
      byModel
    };
  } catch {
    return base;
  }
}

export function saveVideoSettings(uid: string, state: VideoSettingsState, storage?: Pick<Storage, 'setItem'>): void {
  const store = storage ?? (typeof sessionStorage !== 'undefined' ? sessionStorage : undefined);
  if (!store || !uid) return;
  try {
    store.setItem(storageKey(uid), JSON.stringify(state));
  } catch {
    /* storage unavailable */
  }
}
