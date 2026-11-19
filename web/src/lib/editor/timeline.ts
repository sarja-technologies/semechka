// Pure multitrack timeline timing & evaluation math — mirrors backend/semechka/editor_render.py exactly so
// live Preview playback and FFmpeg MP4 export stay frame- and timing-consistent.
import { len, type AudioClip, type Clip, type Doc, type TextOverlay, type TransitionType } from './types.ts';

export type MainSlot = {
  clip: Clip;
  index: number;          // index in doc.clips
  mainIndex: number;      // index among track === 0 clips
  start: number;          // timeline start in seconds
  end: number;            // timeline end in seconds
  dur: number;            // clip duration in seconds
  trType: TransitionType; // effective transition into this clip from previous
  trDur: number;          // effective transition overlap in seconds (0 for first clip or 'none')
};

export type ActiveVisual = {
  clip: Clip;
  local: number;          // source time in seconds
};

export type ActiveTransition = {
  from: ActiveVisual;
  to: ActiveVisual;
  type: Exclude<TransitionType, 'none'>;
  progress: number;       // 0..1
};

export type ActiveText = {
  item: TextOverlay;
  opacity: number;        // 0..1
  offsetY: number;        // pixels in 720p reference space (scaled by H/720 on draw)
};

export type ActiveAudio = {
  clip: AudioClip;
  local: number;          // source time in seconds
  gain: number;           // 0..2 including clip volume, mute, fade_in, fade_out (before master volume)
};

export type FrameState = {
  t: number;
  total: number;
  slots: MainSlot[];
  primary: (ActiveVisual & { slot: MainSlot }) | null;
  transition: ActiveTransition | null;
  overlays: ActiveVisual[];
  texts: ActiveText[];
  audio: ActiveAudio[];
};

const round3 = (n: number) => Math.round(n * 1000) / 1000;
const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v));

/** Compute start/end timeline positions of main-track (track === 0) clips accounting for xfade overlaps. */
export function mainTrackLayout(clips: Clip[]): { slots: MainSlot[]; total: number } {
  const slots: MainSlot[] = [];
  let cursor = 0;
  let mainIndex = 0;
  for (let i = 0; i < clips.length; i++) {
    const clip = clips[i];
    if ((clip.track ?? 0) !== 0) continue;
    const dur = Math.max(0.1, len(clip));
    let trType: TransitionType = 'none';
    let trDur = 0;
    if (slots.length > 0 && clip.transition && clip.transition.type !== 'none') {
      const prev = slots[slots.length - 1];
      // Exact mirror of backend/semechka/editor_render.py main_track_layout()
      const maxOverlap = Math.max(0, Math.min(prev.dur * 0.45, dur * 0.45));
      const reqDur = Math.max(0, Number(clip.transition.duration) || 0);
      trDur = round3(Math.min(reqDur, maxOverlap));
      if (trDur >= 0.05) {
        trType = clip.transition.type;
        cursor = Math.max(0, cursor - trDur);
      } else {
        trDur = 0;
      }
    }
    const start = round3(cursor);
    const end = round3(start + dur);
    slots.push({ clip, index: i, mainIndex, start, end, dur: round3(dur), trType, trDur: round3(trDur) });
    cursor = end;
    mainIndex++;
  }
  return { slots, total: round3(cursor) };
}

/** Export/playback composition duration: matches V1 Main exactly (mirroring editor_render.py), falling back to track extent when V1 is empty. */
export function totalDuration(doc: Doc): number {
  const { slots, total: mainTotal } = mainTrackLayout(doc.clips);
  if (slots.length > 0) return mainTotal;
  return timelineExtent(doc);
}

/** Full scrollable extent of all tracks (including overhanging overlays, texts, and audio clips). */
export function timelineExtent(doc: Doc): number {
  const { total: mainTotal } = mainTrackLayout(doc.clips);
  let maxEnd = mainTotal;
  for (const c of doc.clips) {
    if ((c.track ?? 0) > 0) {
      maxEnd = Math.max(maxEnd, (c.at ?? 0) + len(c));
    }
  }
  for (const tx of doc.texts ?? []) {
    maxEnd = Math.max(maxEnd, tx.end);
  }
  for (const ac of doc.audio_clips ?? []) {
    maxEnd = Math.max(maxEnd, (ac.at ?? 0) + len(ac));
  }
  return round3(maxEnd);
}

/** Source time inside a clip given timeline offset from clip start. */
function sourceTime(clip: Clip, elapsed: number): number {
  if (clip.kind === 'image') return 0;
  return clamp(clip.start + Math.max(0, elapsed), clip.start, clip.end);
}

/** Evaluate text entrance/exit animation (fade, slide_up, slide_down) matching editor_render.py exactly. */
export function evalTextAnim(item: TextOverlay, t: number): { opacity: number; offsetY: number } {
  const dur = Math.max(0.05, item.end - item.start);
  const ad = Math.min(Math.max(0.05, item.anim_dur || 0.35), dur * 0.45);
  const relIn = t - item.start;
  const relOut = item.end - t;
  const SLIDE_PX = 43.2; // 720 * 0.06, matching editor_render.py `max(18.0, H * 0.06)`

  let opacity = 1;
  let offsetY = 0;

  if (relIn < ad && item.anim_in !== 'none') {
    const p = clamp(relIn / ad, 0, 1);
    opacity *= p;
    if (item.anim_in === 'slide_up') offsetY += (1 - p) * SLIDE_PX;
    else if (item.anim_in === 'slide_down') offsetY -= (1 - p) * SLIDE_PX;
  }

  if (relOut < ad && item.anim_out !== 'none') {
    const p = clamp(relOut / ad, 0, 1);
    opacity *= p;
    if (item.anim_out === 'slide_up') offsetY -= (1 - p) * SLIDE_PX;
    else if (item.anim_out === 'slide_down') offsetY += (1 - p) * SLIDE_PX;
  }

  return { opacity: clamp(opacity, 0, 1), offsetY };
}

/** Evaluate audio clip gain at timeline time `t` including linear fade_in and fade_out (clamped to effDur * 0.5 like editor_render.py). */
export function evalAudioGain(clip: AudioClip, t: number, exportEnd?: number): number {
  if (clip.mute || clip.volume <= 0) return 0;
  const rawDur = Math.max(0.1, len(clip));
  const dur = exportEnd !== undefined ? Math.max(0, Math.min(rawDur, exportEnd - clip.at)) : rawDur;
  if (dur < 0.1) return 0;
  const rel = t - clip.at;
  if (rel < -1e-6 || rel > dur + 1e-6) return 0;
  let mul = 1;
  const fi = Math.min(Math.max(0, clip.fade_in || 0), dur * 0.5);
  const fo = Math.min(Math.max(0, clip.fade_out || 0), dur * 0.5);
  if (fi > 0.01 && rel < fi) {
    mul *= clamp(rel / fi, 0, 1);
  }
  if (fo > 0.01 && dur - rel < fo) {
    mul *= clamp((dur - rel) / fo, 0, 1);
  }
  return clip.volume * mul;
}

/** Evaluate the entire multitrack composition state at timeline timestamp `t`. */
export function frameStateAt(doc: Doc, t: number): FrameState {
  const { slots, total: mainTotal } = mainTrackLayout(doc.clips);
  const total = slots.length > 0 ? mainTotal : timelineExtent(doc);
  const now = clamp(t, 0, Math.max(0, total));

  let primary: (ActiveVisual & { slot: MainSlot }) | null = null;
  let transition: ActiveTransition | null = null;

  if (slots.length > 0) {
    // Check if `now` falls inside an active transition overlap between slots[i-1] and slots[i]
    for (let i = 1; i < slots.length; i++) {
      const cur = slots[i];
      const prev = slots[i - 1];
      if (cur.trType !== 'none' && cur.trDur > 0 && now >= cur.start - 1e-6 && now <= cur.start + cur.trDur + 1e-6) {
        const progress = clamp((now - cur.start) / cur.trDur, 0, 1);
        const fromLocal = sourceTime(prev.clip, now - prev.start);
        const toLocal = sourceTime(cur.clip, now - cur.start);
        transition = {
          from: { clip: prev.clip, local: fromLocal },
          to: { clip: cur.clip, local: toLocal },
          type: cur.trType,
          progress
        };
        primary = { clip: cur.clip, local: toLocal, slot: cur };
        break;
      }
    }
    if (!primary) {
      // Find latest main slot covering `now`
      for (let i = slots.length - 1; i >= 0; i--) {
        const s = slots[i];
        if (now >= s.start - 1e-6 && now <= s.end + 1e-6) {
          primary = { clip: s.clip, local: sourceTime(s.clip, now - s.start), slot: s };
          break;
        }
      }
      if (!primary && now < slots[0].start) {
        primary = { clip: slots[0].clip, local: sourceTime(slots[0].clip, 0), slot: slots[0] };
      } else if (!primary && slots.length) {
        const last = slots[slots.length - 1];
        if (now <= last.end + 0.05) {
          primary = { clip: last.clip, local: sourceTime(last.clip, last.dur), slot: last };
        }
      }
    }
  }

  // Overlay clips (track >= 1), ordered by track ascending then document order
  const overlays: ActiveVisual[] = doc.clips
    .filter((c) => (c.track ?? 0) > 0)
    .sort((a, b) => (a.track ?? 1) - (b.track ?? 1))
    .filter((c) => {
      const s = c.at ?? 0;
      const e = s + len(c);
      return now >= s - 1e-6 && now <= e + 1e-6;
    })
    .map((clip) => ({ clip, local: sourceTime(clip, now - (clip.at ?? 0)) }));

  // Active text overlays
  const texts: ActiveText[] = (doc.texts ?? [])
    .filter((tx) => now >= tx.start - 1e-6 && now <= tx.end + 1e-6)
    .map((item) => {
      const { opacity, offsetY } = evalTextAnim(item, now);
      return { item, opacity, offsetY };
    });

  // Active audio clips
  const audio: ActiveAudio[] = (doc.audio_clips ?? [])
    .filter((ac) => {
      const s = ac.at ?? 0;
      const e = s + len(ac);
      return now >= s - 1e-6 && now <= e + 1e-6;
    })
    .map((clip) => ({
      clip,
      local: clamp(clip.start + Math.max(0, now - clip.at), clip.start, clip.end),
      gain: evalAudioGain(clip, now, slots.length > 0 ? mainTotal : undefined)
    }));

  return { t: now, total, slots, primary, transition, overlays, texts, audio };
}

export interface SliceWaveformOptions {
  volume?: number;
  mute?: boolean;
  fadeIn?: number;
  fadeOut?: number;
}

/**
 * Slice a full-asset decoded peak array to the trimmed `[clipStart, clipEnd]` range,
 * resample to `barCount` bars, and apply `volume`, `mute`, `fadeIn`, and `fadeOut` envelope curves.
 */
export function sliceWaveformPeaks(
  peaks: number[],
  assetDuration: number,
  clipStart: number,
  clipEnd: number,
  barCount: number,
  opts?: SliceWaveformOptions
): number[] {
  const n = peaks.length;
  const count = Math.max(4, Math.min(360, Math.round(barCount)));
  if (n === 0) return [];

  const clipDur = Math.max(0.05, clipEnd - clipStart);
  const totalDur = assetDuration > 0.05 ? assetDuration : Math.max(clipEnd, clipDur);
  const sRatio = Math.max(0, Math.min(1, clipStart / totalDur));
  const eRatio = Math.max(sRatio + 1 / Math.max(n, 1), Math.min(1, clipEnd / totalDur));

  const vol = opts?.mute ? 0 : Math.max(0, Math.min(1.6, opts?.volume ?? 1));
  const fadeIn = Math.max(0, opts?.fadeIn ?? 0);
  const fadeOut = Math.max(0, opts?.fadeOut ?? 0);

  const out: number[] = new Array(count);
  for (let i = 0; i < count; i++) {
    const u0 = sRatio + (i / count) * (eRatio - sRatio);
    const u1 = sRatio + ((i + 1) / count) * (eRatio - sRatio);
    const k0 = Math.max(0, Math.min(n - 1, Math.floor(u0 * n)));
    const k1 = Math.max(k0 + 1, Math.min(n, Math.ceil(u1 * n)));
    let peak = 0;
    for (let k = k0; k < k1; k++) {
      if (peaks[k] > peak) peak = peaks[k];
    }

    const tLocal = ((i + 0.5) / count) * clipDur;
    let env = vol;
    if (fadeIn > 0.01 && tLocal < fadeIn) {
      env *= Math.max(0, tLocal / fadeIn);
    }
    if (fadeOut > 0.01 && clipDur - tLocal < fadeOut) {
      env *= Math.max(0, (clipDur - tLocal) / fadeOut);
    }
    const scaled = Math.min(1, Math.max(0, peak * env));
    out[i] = Math.round(scaled * 1000) / 1000;
  }
  return out;
}
