import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  advancedActiveCount,
  aspectResolutions,
  buildVideoParams,
  defaultStepsOf,
  defaultVideoSettings,
  fastStepsFor,
  fixedStepsOf,
  loadVideoSettings,
  reconcileForModel,
  resolutionSummary,
  saveVideoSettings,
  validateVideoSettings,
  type VideoModelOpt
} from './videoSettings.ts';
import type { ResSpec } from './resolution.ts';

const SPEC: ResSpec = {
  qualities: [{ id: '768p', label: '768p' }, { id: '1080p', label: '1080p' }],
  default_quality: '1080p',
  aspects: [
    { id: '16:9', label: '16:9 · Landscape', name: 'Landscape' },
    { id: '9:16', label: '9:16 · Portrait', name: 'Portrait' },
    { id: '4:3', label: '4:3 · Classic', name: 'Classic' },
    { id: '1:1', label: '1:1 · Square', name: 'Square' }
  ],
  default_aspect: '16:9',
  targets: { '16:9|768p': [1366, 768], '16:9|1080p': [1920, 1080], '9:16|768p': [768, 1366], '9:16|1080p': [1080, 1920], '4:3|768p': [1024, 768], '4:3|1080p': [1440, 1080], '1:1|768p': [768, 768], '1:1|1080p': [1080, 1080] },
  twok: { '16:9': [2560, 1440], '9:16': [1440, 2560], '4:3': [1920, 1440], '1:1': [1440, 1440] }
};

function makePlans(supportedAspects: string[], nativeByAspect: Record<string, [number, number]>) {
  const plans: Record<string, any> = {};
  for (const a of ['16:9', '9:16', '4:3', '1:1']) {
    for (const q of ['768p', '1080p']) {
      const ok = supportedAspects.includes(a);
      const nat = nativeByAspect[a];
      const tgt = SPEC.targets[`${a}|${q}`];
      const twok = SPEC.twok[a];
      for (const enh of [false, true]) {
        plans[`${a}|${q}${enh ? '|2k' : ''}`] = {
          quality: q, aspect: a, enhance_2k: enh, supported: ok,
          reason: ok ? null : `This model cannot make ${a} videos.`,
          target: { w: tgt[0], h: tgt[1] }, twok: enh ? { w: twok[0], h: twok[1] } : null,
          native: ok ? { w: nat[0], h: nat[1] } : null,
          scaling: ok ? 'up_ai' : null, native_output: false, ai: ok,
          note: ok ? `Made at ${nat[0]}×${nat[1]}; ${tgt[0]}×${tgt[1]} comes from AI upscaling.` : ''
        };
      }
    }
  }
  return { plans };
}

const WAN5B: VideoModelOpt = {
  id: 'm_wan5b', alias: 'Wan 2.2 TI2V 5B', negative_prompt: true, audio: false, speed_switch: false,
  limits: {
    resolutions: [[704, 704], [928, 928], [576, 768], [768, 1024], [768, 576], [1024, 768], [544, 960], [736, 1280], [960, 544], [1280, 736]],
    steps: [1, 50], guidance: [1.0, 12.0]
  },
  defaults: { width: 960, height: 544, steps: 20, guidance: 5, seconds: 5.042 },
  duration: { fps: 24, fps_configurable: false, fps_range: [24, 24], min: 1.042, max: 8.042, step: 1, default: 5.042, options: [1.042, 2.042, 3.042, 4.042, 5.042, 6.042, 7.042, 8.042], declared: true, frames_min: 25, frames_max: 193, frame_step: 24, available: true, why: null },
  resolution: makePlans(['16:9', '9:16', '4:3', '1:1'], { '16:9': [1280, 736], '9:16': [736, 1280], '4:3': [1024, 768], '1:1': [928, 928] })
};

const LTX: VideoModelOpt = {
  id: 'm_ltx', alias: 'LTX-2.3', negative_prompt: true, audio: true, speed_switch: false,
  controls_note: 'Guidance 1 (the default) ignores a negative prompt; set guidance above 1 to use one (slower: both branches are sampled).',
  limits: {
    resolutions: [[480, 480], [640, 640], [960, 960], [320, 576], [448, 768], [672, 1152], [576, 320], [768, 448], [1152, 672]],
    guidance: [1.0, 4.0]
  },
  defaults: { width: 768, height: 448, guidance: 1, seconds: 5.042 },
  duration: { fps: 24, fps_configurable: false, fps_range: [24, 24], min: 1.042, max: 10.042, step: 1, default: 5.042, options: [1.042, 2.042, 3.042, 4.042, 5.042, 6.042, 7.042, 8.042, 9.042, 10.042], declared: true, frames_min: 25, frames_max: 241, frame_step: 24, available: true, why: null },
  resolution: makePlans(['16:9', '9:16', '1:1'], { '16:9': [1152, 672], '9:16': [672, 1152], '1:1': [960, 960] })
};

const WAN14_I2V: VideoModelOpt = {
  id: 'm_wan14', alias: 'Wan 2.2 I2V 14B', negative_prompt: true, audio: false, speed_switch: true,
  controls_note: 'Negative prompt, steps above 8 and guidance apply to Quality only; Fast uses the model\'s fixed 4-step recipe.',
  limits: {
    resolutions: [[640, 352], [832, 480], [1248, 704]],
    steps: [9, 50], guidance: [1.0, 12.0]
  },
  defaults: { width: 832, height: 480, seconds: 5.062 },
  duration: { fps: 16, fps_configurable: false, fps_range: [16, 16], min: 1.062, max: 8.062, step: 1, default: 5.062, options: [1.062, 2.062, 3.062, 4.062, 5.062, 6.062, 7.062, 8.062], declared: true, frames_min: 17, frames_max: 129, frame_step: 16, available: true, why: null },
  resolution: makePlans(['16:9'], { '16:9': [1248, 704] })
};

const HUNYUAN: VideoModelOpt = {
  id: 'm_hy', alias: 'HunyuanVideo 1.5', negative_prompt: false, audio: false, speed_switch: false,
  limits: { resolutions: [[640, 352], [848, 480], [1280, 704]] },
  defaults: { width: 848, height: 480, seconds: 5.042 },
  duration: { fps: 24, fps_configurable: false, fps_range: [24, 24], min: 1.042, max: 5.042, step: 1, default: 5.042, options: [1.042, 2.042, 3.042, 4.042, 5.042], declared: true, frames_min: 25, frames_max: 121, frame_step: 24, available: true, why: null },
  resolution: makePlans(['16:9'], { '16:9': [1280, 704] })
};

test('aspectResolutions filters and sorts native sizes for each aspect ratio', () => {
  assert.deepEqual(aspectResolutions(WAN5B, '16:9').map((r) => r.v), ['960x544', '1280x736']);
  assert.deepEqual(aspectResolutions(WAN5B, '9:16').map((r) => r.v), ['544x960', '736x1280']);
  assert.deepEqual(aspectResolutions(LTX, '16:9').map((r) => r.v), ['576x320', '768x448', '1152x672']);
  assert.deepEqual(aspectResolutions(LTX, '4:3'), []);
});

test('Auto resolution sends quality, aspect, enhance_2k and NO raw width/height', () => {
  const s = reconcileForModel(defaultVideoSettings(SPEC), WAN5B, SPEC);
  s.quality = '768p';
  s.aspect = '9:16';
  s.enhance2k = true;
  s.seconds = 3;
  s.secsTouched = true;
  const p = buildVideoParams(s, WAN5B, SPEC);
  assert.deepEqual(p, { quality: '768p', aspect: '9:16', enhance_2k: true, seconds: 3.0417 });
  assert.equal('width' in p, false);
  assert.equal('height' in p, false);
});

test('explicit native resolution sends width & height natively when Enhance to 2K is off, and combines with quality/aspect/enhance_2k when on', () => {
  const s = reconcileForModel(defaultVideoSettings(SPEC), WAN5B, SPEC);
  s.byModel[WAN5B.id].resolution = '960x544';
  const nativeOnly = buildVideoParams(s, WAN5B, SPEC);
  assert.deepEqual(nativeOnly, { width: 960, height: 544, seconds: 5.0417 });
  assert.match(resolutionSummary(s, WAN5B, SPEC).text, /Generated natively at 960×544/);

  s.enhance2k = true;
  const with2k = buildVideoParams(s, WAN5B, SPEC);
  assert.deepEqual(with2k, { width: 960, height: 544, quality: '1080p', aspect: '16:9', enhance_2k: true, seconds: 5.0417 });
  assert.match(resolutionSummary(s, WAN5B, SPEC).text, /960×544.*2K/);
});

test('model-aware controls: steps, guidance, seed, negative_prompt, speed_switch are sent ONLY when supported', () => {
  // Wan 5B supports steps, guidance, negative_prompt, seed
  const s = reconcileForModel(defaultVideoSettings(SPEC), WAN5B, SPEC);
  s.seed = '42';
  s.byModel[WAN5B.id].steps = '16';
  s.byModel[WAN5B.id].guidance = '6.5';
  s.byModel[WAN5B.id].negative = 'blurry, text';
  assert.equal(validateVideoSettings(s, WAN5B, SPEC), '');
  assert.deepEqual(buildVideoParams(s, WAN5B, SPEC), {
    quality: '1080p', aspect: '16:9', seconds: 5.0417,
    seed: 42, steps: 16, guidance: 6.5, negative_prompt: 'blurry, text'
  });
  assert.equal(advancedActiveCount(s, WAN5B), 4);
  // Enhance to 2K lives inside Advanced and increments the count when enabled
  s.enhance2k = true;
  assert.equal(advancedActiveCount(s, WAN5B), 5);
  s.enhance2k = false;

  // Switching to HunyuanVideo 1.5 (no steps, no guidance, no negative_prompt) keeps seed and NEVER leaks steps/guidance/negative
  const s2 = reconcileForModel(s, HUNYUAN, SPEC);
  assert.deepEqual(buildVideoParams(s2, HUNYUAN, SPEC), {
    quality: '1080p', aspect: '16:9', seconds: 5.0417, seed: 42
  });
  assert.equal(advancedActiveCount(s2, HUNYUAN), 1);

  // Switching back to Wan 5B restores its per-model overrides intact
  const s3 = reconcileForModel(s2, WAN5B, SPEC);
  assert.equal(s3.byModel[WAN5B.id].steps, '16');
  assert.equal(s3.byModel[WAN5B.id].guidance, '6.5');
});

test('LTX-2.3 negative prompt requires guidance > 1 and never sends unsupported steps', () => {
  const s = reconcileForModel(defaultVideoSettings(SPEC), LTX, SPEC);
  s.byModel[LTX.id].negative = 'watermark';
  s.byModel[LTX.id].steps = '20';
  assert.match(validateVideoSettings(s, LTX, SPEC), /guidance above 1/i);
  s.byModel[LTX.id].guidance = '2.5';
  assert.equal(validateVideoSettings(s, LTX, SPEC), '');
  const p = buildVideoParams(s, LTX, SPEC);
  assert.equal(p.guidance, 2.5);
  assert.equal(p.negative_prompt, 'watermark');
  assert.equal('steps' in p, false);
});

test('Wan 2.2 I2V 14B speed_switch handles Fast (4 steps, locks Quality-only controls) and Quality', () => {
  const s = reconcileForModel(defaultVideoSettings(SPEC), WAN14_I2V, SPEC);
  s.byModel[WAN14_I2V.id].speed = 'fast';
  s.byModel[WAN14_I2V.id].guidance = '5';
  s.byModel[WAN14_I2V.id].negative = 'jitter';
  const fastP = buildVideoParams(s, WAN14_I2V, SPEC);
  assert.equal(fastP.steps, 4);
  assert.equal('guidance' in fastP, false);
  assert.equal('negative_prompt' in fastP, false);

  s.byModel[WAN14_I2V.id].speed = 'quality';
  s.byModel[WAN14_I2V.id].steps = '18';
  const qualP = buildVideoParams(s, WAN14_I2V, SPEC);
  assert.equal(qualP.steps, 18);
  assert.equal(qualP.guidance, 5);
  assert.equal(qualP.negative_prompt, 'jitter');
});

test('reconcileForModel falls back unsupported aspect and clamps duration cleanly', () => {
  let s = reconcileForModel(defaultVideoSettings(SPEC), WAN5B, SPEC);
  s.aspect = '4:3';
  s.seconds = 8;
  s.secsTouched = true;
  s = reconcileForModel(s, HUNYUAN, SPEC);
  assert.equal(s.aspect, '16:9');
  // User's 8 s target is carried and planned to Hunyuan's 5.0417 s max
  assert.equal(buildVideoParams(s, HUNYUAN, SPEC).seconds, 5.0417);
});

test('persistence saves and restores video settings cleanly', () => {
  const bag = new Map<string, string>();
  const mockStore = {
    getItem: (k: string) => bag.get(k) ?? null,
    setItem: (k: string, v: string) => { bag.set(k, v); }
  };
  const s = reconcileForModel(defaultVideoSettings(SPEC), WAN5B, SPEC);
  s.quality = '768p';
  s.aspect = '9:16';
  s.aspectTouched = true;
  s.enhance2k = true;
  s.seconds = 3;
  s.secsTouched = true;
  s.seed = '12345';
  s.byModel[WAN5B.id].steps = '14';
  s.byModel[WAN5B.id].guidance = '4.5';
  s.byModel[WAN5B.id].resolution = '544x960';
  saveVideoSettings('u_1', s, mockStore);

  const restored = loadVideoSettings('u_1', SPEC, mockStore);
  assert.equal(restored.quality, '768p');
  assert.equal(restored.aspect, '9:16');
  assert.equal(restored.enhance2k, true);
  assert.equal(restored.seconds, 3);
  assert.equal(restored.secsTouched, true);
  assert.equal(restored.seed, '12345');
  assert.equal(restored.byModel[WAN5B.id].steps, '14');
  assert.equal(restored.byModel[WAN5B.id].guidance, '4.5');
  assert.equal(restored.byModel[WAN5B.id].resolution, '544x960');
});

test('MiniMax H3 exposes 8-step Fast Turbo vs 9-50 Quality steps and never silently clamps invalid values', () => {
  const H3: VideoModelOpt = {
    id: 'm_h3', alias: 'MiniMax H3', negative_prompt: false, audio: true, speed_switch: true,
    fast_steps: 8, mode_fast_steps: { t2v: 8, i2v: 8, r2v: 4 },
    limits: { resolutions: [[832, 480], [1024, 576]], steps: [9, 50] },
    defaults: { width: 832, height: 480, steps: 20, seconds: 5.042 },
    duration: WAN5B.duration,
    resolution: makePlans(['16:9'], { '16:9': [1024, 576] })
  };
  assert.equal(fastStepsFor(H3, false), 8);
  assert.equal(fastStepsFor(H3, true), 4);
  assert.equal(defaultStepsOf(H3), 20);
  assert.equal(fixedStepsOf(H3), null);

  const s = reconcileForModel(defaultVideoSettings(SPEC), H3, SPEC);
  // Explicit Fast uses 8 steps (not 4!)
  s.byModel[H3.id].speed = 'fast';
  assert.deepEqual(buildVideoParams(s, H3, SPEC), { quality: '1080p', aspect: '16:9', seconds: 5.0417, speed: 'fast', steps: 8 });

  // Entering manual 28 steps while Speed is default automatically switches to Quality and passes 28 verbatim
  s.byModel[H3.id].speed = '';
  s.byModel[H3.id].steps = '28';
  assert.equal(validateVideoSettings(s, H3, SPEC), '');
  assert.deepEqual(buildVideoParams(s, H3, SPEC), { quality: '1080p', aspect: '16:9', seconds: 5.0417, speed: 'quality', steps: 28 });

  // Out-of-range value (e.g. 60 or 6) is rejected, never silently clamped
  s.byModel[H3.id].steps = '60';
  assert.match(validateVideoSettings(s, H3, SPEC), /between 9 and 50/i);
  s.byModel[H3.id].steps = '6';
  assert.match(validateVideoSettings(s, H3, SPEC), /between 9 and 50/i);
});

test('fixed-step workflow (LTX-2.3) reports fixedStepsOf and never emits unsupported steps', () => {
  const LTX_FIXED: VideoModelOpt = { ...LTX, steps_fixed: 8, defaults: { ...LTX.defaults, steps: 8 } };
  assert.equal(fixedStepsOf(LTX_FIXED), 8);
  const s = reconcileForModel(defaultVideoSettings(SPEC), LTX_FIXED, SPEC);
  s.byModel[LTX_FIXED.id].steps = '20';
  const p = buildVideoParams(s, LTX_FIXED, SPEC);
  assert.equal('steps' in p, false);
});
