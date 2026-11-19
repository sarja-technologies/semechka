/**
 * Real decoded audio waveform loader, caching, and clip-slice envelope computation
 * for the Video Studio multitrack timeline.
 *
 * Uses two real PCM decoding paths:
 * 1. Primary: `GET /api/editor/waveform/{assetId}?bins=240` (server-side FFmpeg `s16le` mono PCM peak+RMS decoder).
 * 2. Fallback: Browser Web Audio API (`AudioContext.decodeAudioData`) on `/api/media/assets/{assetId}/content`.
 */
import { get } from '$lib/api';
import { contentUrl } from '$lib/media/assets';
export { sliceWaveformPeaks, type SliceWaveformOptions } from './timeline';

export interface DecodedWaveform {
  id: string;
  duration: number;
  peaks: number[];
}

const memCache = new Map<string, DecodedWaveform>();
const inflight = new Map<string, Promise<DecodedWaveform>>();

export function getCachedWaveform(assetId: string): DecodedWaveform | null {
  return memCache.get(assetId) ?? null;
}

export function computePeaksFromFloat32(samples: Float32Array, bins = 240): number[] {
  const n = samples.length;
  if (n === 0 || bins <= 0) return [];
  const raw: number[] = new Array(bins);
  let maxVal = 0;
  for (let i = 0; i < bins; i++) {
    const i0 = Math.floor((i * n) / bins);
    const i1 = Math.max(i0 + 1, Math.floor(((i + 1) * n) / bins));
    let hi = 0;
    let sum = 0;
    const count = i1 - i0;
    for (let j = i0; j < i1; j++) {
      const a = Math.abs(samples[j]);
      if (a > hi) hi = a;
      sum += a;
    }
    const avg = sum / count;
    const val = 0.55 * hi + 0.45 * Math.min(1, avg * 2.2);
    raw[i] = val;
    if (val > maxVal) maxVal = val;
  }
  if (maxVal <= 0.005) return new Array(bins).fill(0);
  const scale = 1 / Math.max(maxVal, 0.22);
  return raw.map((v) => Math.round(Math.min(1, Math.max(0, v * scale)) * 1000) / 1000);
}

async function decodeViaWebAudio(assetId: string, bins = 240): Promise<DecodedWaveform | null> {
  if (typeof window === 'undefined') return null;
  const Ctor = window.AudioContext || (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!Ctor) return null;
  try {
    const res = await fetch(contentUrl({ id: assetId }), { credentials: 'include' });
    if (!res.ok) return null;
    const buf = await res.arrayBuffer();
    const ctx = new Ctor();
    try {
      const audio = await ctx.decodeAudioData(buf);
      const ch0 = audio.getChannelData(0);
      return {
        id: assetId,
        duration: Math.round(audio.duration * 1000) / 1000,
        peaks: computePeaksFromFloat32(ch0, bins)
      };
    } finally {
      void ctx.close().catch(() => {});
    }
  } catch {
    return null;
  }
}

export async function loadAssetWaveform(assetId: string, bins = 240): Promise<DecodedWaveform> {
  const hit = memCache.get(assetId);
  if (hit) return hit;
  const pending = inflight.get(assetId);
  if (pending) return pending;

  const task = (async (): Promise<DecodedWaveform> => {
    try {
      const res = await get<DecodedWaveform>(`/api/editor/waveform/${encodeURIComponent(assetId)}?bins=${bins}`);
      if (res && Array.isArray(res.peaks) && res.peaks.length > 0) {
        memCache.set(assetId, res);
        return res;
      }
    } catch {
      // Fall back to client-side Web Audio API decode
    }
    const local = await decodeViaWebAudio(assetId, bins);
    if (local && local.peaks.length > 0) {
      memCache.set(assetId, local);
      return local;
    }
    return { id: assetId, duration: 0, peaks: [] };
  })();

  inflight.set(assetId, task);
  try {
    return await task;
  } finally {
    inflight.delete(assetId);
  }
}
