import test from 'node:test';
import assert from 'node:assert/strict';
import { emptyDoc, normalizeDoc, type AudioClip, type Clip, type TextOverlay } from './types.ts';
import { evalAudioGain, evalTextAnim, frameStateAt, mainTrackLayout, sliceWaveformPeaks, timelineExtent, totalDuration } from './timeline.ts';

function clip(over: Partial<Clip>): Clip {
  return {
    id: over.id ?? 'c1',
    asset: over.asset ?? 'ma_1',
    kind: over.kind ?? 'video',
    track: over.track ?? 0,
    at: over.at ?? null,
    start: over.start ?? 0,
    end: over.end ?? 2,
    volume: 1,
    mute: false,
    crop: null,
    rotate: 0,
    flip: false,
    scale: 1,
    x: 0,
    y: 0,
    opacity: 1,
    transition: over.transition ?? null,
    label: over.label ?? 'Clip'
  };
}

test('mainTrackLayout matches FFmpeg xfade overlap duration math', () => {
  const clips = [
    clip({ id: 'c1', kind: 'image', start: 0, end: 2.5 }),
    clip({ id: 'c2', start: 0.3, end: 2.3, transition: { type: 'crossfade', duration: 0.5 } }),
    clip({ id: 'c3', start: 0, end: 2.0, transition: { type: 'wipeleft', duration: 0.5 } })
  ];
  const { slots, total } = mainTrackLayout(clips);
  assert.equal(slots.length, 3);
  assert.equal(slots[0].start, 0);
  assert.equal(slots[0].end, 2.5);
  assert.equal(slots[1].start, 2.0);
  assert.equal(slots[1].end, 4.0);
  assert.equal(slots[1].trType, 'crossfade');
  assert.equal(slots[2].start, 3.5);
  assert.equal(slots[2].end, 5.5);
  assert.equal(total, 5.5);

  // Short-clip transition clamp parity with editor_render.py (0.45 * min(prev, cur))
  const shortClips = [
    clip({ id: 's1', kind: 'image', start: 0, end: 2.5 }),
    clip({ id: 's2', start: 0, end: 0.8, transition: { type: 'crossfade', duration: 0.5 } }),
    clip({ id: 's3', start: 0, end: 1.0 })
  ];
  const shortLayout = mainTrackLayout(shortClips);
  assert.equal(shortLayout.slots[1].trDur, 0.36);
  assert.equal(shortLayout.total, 3.94);
});

test('frameStateAt evaluates transitions, V2 overlays, animated text, and audio fades', () => {
  const doc = emptyDoc();
  doc.clips = [
    clip({ id: 'c1', kind: 'image', start: 0, end: 2.5 }),
    clip({ id: 'c2', start: 0.3, end: 2.3, transition: { type: 'crossfade', duration: 0.5 } }),
    clip({ id: 'ov1', kind: 'image', track: 1, at: 1.0, start: 0, end: 2.0 })
  ];
  const tx: TextOverlay = {
    id: 't1',
    text: 'Hello Studio',
    start: 0.5,
    end: 3.0,
    font: 'sans',
    size: 48,
    weight: 'bold',
    color: '#ffffff',
    bg: null,
    x: 0.5,
    y: 0.8,
    align: 'center',
    anim_in: 'slide_up',
    anim_out: 'fade',
    anim_dur: 0.5
  };
  const au: AudioClip = {
    id: 'a1',
    asset: 'ma_aud',
    label: 'Music',
    track: 0,
    at: 0.0,
    start: 0.0,
    end: 4.0,
    volume: 0.8,
    mute: false,
    fade_in: 1.0,
    fade_out: 1.0
  };
  doc.texts = [tx];
  doc.audio_clips = [au];

  assert.equal(totalDuration(doc), 4.0);
  assert.equal(timelineExtent(doc), 4.0);
  // Audio overhanging V1 does not inflate export/playback totalDuration, only timelineExtent
  doc.audio_clips[0].at = 2.5;
  assert.equal(totalDuration(doc), 4.0);
  assert.equal(timelineExtent(doc), 6.5);
  doc.audio_clips[0].at = 0.0;

  // Midpoint of crossfade (2.0 .. 2.5 => t = 2.25 => progress = 0.5)
  const mid = frameStateAt(doc, 2.25);
  assert.ok(mid.transition);
  assert.equal(mid.transition.type, 'crossfade');
  assert.ok(Math.abs(mid.transition.progress - 0.5) < 1e-6);
  assert.equal(mid.overlays.length, 1);
  assert.equal(mid.overlays[0].clip.id, 'ov1');
  assert.equal(mid.texts.length, 1);
  assert.equal(mid.texts[0].opacity, 1);
  assert.equal(mid.audio.length, 1);
  assert.ok(Math.abs(mid.audio[0].gain - 0.8) < 1e-6);

  // Text slide_up midpoint (start 0.5, dur 0.5 => t = 0.75 => opacity 0.5, offsetY > 0)
  const animIn = evalTextAnim(tx, 0.75);
  assert.ok(Math.abs(animIn.opacity - 0.5) < 1e-6);
  assert.ok(animIn.offsetY > 0);

  // Audio fade_in (0.5s into 1.0s fade => 0.4) and fade_out (3.5s into 4.0s clip => 0.4)
  assert.ok(Math.abs(evalAudioGain(au, 0.5) - 0.4) < 1e-6);
  assert.ok(Math.abs(evalAudioGain(au, 3.5) - 0.4) < 1e-6);
});

test('normalizeDoc cleanly upgrades legacy v1 project documents', () => {
  const v1 = {
    v: 1,
    clips: [{ id: 'c1', asset: 'ma_old', start: 0.5, end: 2.0, volume: 1, mute: false, crop: null, rotate: 90, flip: true, label: 'Legacy' }],
    canvas: { aspect: 'source', fit: 'contain', fps: 24 },
    volume: 0.9
  };
  const d = normalizeDoc(v1);
  assert.equal(d.v, 2);
  assert.equal(d.clips.length, 1);
  assert.equal(d.clips[0].kind, 'video');
  assert.equal(d.clips[0].track, 0);
  assert.equal(d.clips[0].scale, 1);
  assert.equal(d.clips[0].rotate, 90);
  assert.deepEqual(d.texts, []);
  assert.deepEqual(d.audio_clips, []);
  assert.equal(d.canvas.bg, '#000000');
});

test('sliceWaveformPeaks slices trimmed range and applies volume and fade-in/fade-out envelopes', () => {
  // 100 bins covering a 10.0s asset: first 50 bins = 0.2, last 50 bins = 1.0
  const peaks = Array.from({ length: 100 }, (_, i) => (i < 50 ? 0.2 : 1.0));
  const full = sliceWaveformPeaks(peaks, 10.0, 0.0, 10.0, 10);
  assert.deepEqual(full.slice(0, 5), [0.2, 0.2, 0.2, 0.2, 0.2]);
  assert.deepEqual(full.slice(5), [1.0, 1.0, 1.0, 1.0, 1.0]);

  // Trimmed to [5.0..10.0] => only the 1.0 second half
  const secondHalf = sliceWaveformPeaks(peaks, 10.0, 5.0, 10.0, 8, { volume: 0.5 });
  assert.deepEqual(secondHalf, Array(8).fill(0.5));

  // Fade-in + fade-out envelope on [5.0..10.0] (5.0s clip, 2.5s fade_in, 2.5s fade_out)
  const faded = sliceWaveformPeaks(peaks, 10.0, 5.0, 10.0, 10, { volume: 1.0, fadeIn: 2.5, fadeOut: 2.5 });
  assert.ok(faded[0] < 0.25 && faded[4] > 0.85 && faded[5] > 0.85 && faded[9] < 0.25);

  // Muted clip zeroes all bars
  const muted = sliceWaveformPeaks(peaks, 10.0, 0.0, 10.0, 8, { mute: true });
  assert.deepEqual(muted, Array(8).fill(0));
});
