// AI-Native Video Studio project document (v2, backward-compatible with v1) matching backend/semechka/routers/editor.py.
import type { Asset } from '$lib/media/assets';

export type Crop = { x: number; y: number; w: number; h: number };
export type TransitionType = 'none' | 'crossfade' | 'fadeblack' | 'wipeleft' | 'wiperight' | 'slideleft' | 'slideright';
export type Transition = { type: TransitionType; duration: number };

export type Clip = {
  id: string;
  asset: string;
  kind: 'video' | 'image';
  track: number;          // 0 = Main V1 (sequential with transitions), 1 = Overlay V2 (positioned at `at`)
  at: number | null;      // timeline start in seconds for overlay tracks (track >= 1)
  start: number;          // source in-point (video) or 0 (image)
  end: number;            // source out-point (video) or display duration (image)
  volume: number;
  mute: boolean;
  crop: Crop | null;
  rotate: 0 | 90 | 180 | 270;
  flip: boolean;
  scale: number;          // 0.1..4.0
  x: number;              // -1..1 normalized offset from canvas centre
  y: number;              // -1..1 normalized offset from canvas centre
  opacity: number;        // 0..1
  transition: Transition | null;
  label: string;
  prompt?: string | null;
  model?: string | null;
};

export type FontId = 'sans' | 'serif' | 'mono' | 'condensed' | 'display';
export type TextAnim = 'none' | 'fade' | 'slide_up' | 'slide_down';

export type TextOverlay = {
  id: string;
  text: string;
  start: number;
  end: number;
  font: FontId;
  size: number;
  weight: 'normal' | 'bold';
  color: string;
  bg: string | null;
  x: number;              // 0..1 normalized canvas position
  y: number;              // 0..1 normalized canvas position
  align: 'left' | 'center' | 'right';
  anim_in: TextAnim;
  anim_out: TextAnim;
  anim_dur: number;
};

export type AudioClip = {
  id: string;
  asset: string;
  label: string;
  track: number;          // 0 = A1, 1 = A2
  at: number;             // timeline start in seconds
  start: number;          // source in-point
  end: number;            // source out-point
  volume: number;
  mute: boolean;
  fade_in: number;
  fade_out: number;
};

export type Aspect = 'source' | '16:9' | '9:16' | '1:1' | '4:3' | '3:4' | '21:9';
export type Fit = 'contain' | 'cover' | 'stretch';

export type Canvas = {
  aspect: Aspect;
  fit: Fit;
  fps: number | null;
  bg: string;
};

export type ExportPreset = {
  height: 360 | 480 | 720 | 1080 | 1440 | 2160;
  format: 'mp4' | 'webm';
  quality: 'draft' | 'standard' | 'high';
  fps: number | null;
  enhance_2k: boolean;
};

export type Doc = {
  v: 1 | 2;
  clips: Clip[];
  texts: TextOverlay[];
  audio_clips: AudioClip[];
  canvas: Canvas;
  volume: number;
  media_ids: string[];
  export_preset: ExportPreset | null;
};

export type Project = {
  id: string;
  title: string;
  version: number;
  doc: Doc;
  updated_at: number;
  created_at: number;
};

export type ProjectSummary = {
  id: string;
  title: string;
  version: number;
  updated_at: number;
  clips: number;
  texts?: number;
  audio_clips?: number;
  duration: number;
  thumb: string | null;
  thumb_kind?: 'video' | 'image' | null;
};

export type StudioFont = {
  id: FontId;
  label: string;
  css: string;
};

export type ProjectMediaItem = {
  id: string;
  job_id?: string | null;
  kind: 'image' | 'video' | 'audio';
  mime?: string;
  size?: number;
  width?: number | null;
  height?: number | null;
  duration?: number | null;
  seed?: number | null;
  prompt: string;
  model_id?: string | null;
  model?: string | null;
  applied?: Record<string, any> | null;
  params?: Record<string, any> | null;
  created_at: number;
  origin: string;
  name: string;
  variants: (Asset & { variant?: string; label?: string; seed?: number | null })[];
};

export type ProjectMediaResponse = {
  generated: ProjectMediaItem[];
  imported: ProjectMediaItem[];
};

export type Selection = { kind: 'clip' | 'text' | 'audio'; id: string } | null;
export type SaveState = 'saved' | 'dirty' | 'saving' | 'error' | 'conflict';

export const MIN_CLIP = 0.1;
export const DEFAULT_IMAGE_DUR = 4.0;

export const DEFAULT_STUDIO_FONTS: StudioFont[] = [
  { id: 'sans', label: 'Sans (Modern)', css: "'DejaVu Sans', 'Cantarell', system-ui, sans-serif" },
  { id: 'serif', label: 'Serif (Editorial)', css: "'DejaVu Serif', Georgia, serif" },
  { id: 'mono', label: 'Monospace (Technical)', css: "'DejaVu Sans Mono', ui-monospace, monospace" },
  { id: 'condensed', label: 'Condensed (Cinema)', css: "'Nimbus Sans Narrow', 'Arial Narrow', sans-serif" },
  { id: 'display', label: 'Display (Bold Title)', css: "'Cantarell', 'DejaVu Sans', system-ui, sans-serif" }
];

export const TRANSITION_TYPES: { id: TransitionType; label: string }[] = [
  { id: 'none', label: 'Cut (None)' },
  { id: 'crossfade', label: 'Crossfade' },
  { id: 'fadeblack', label: 'Fade through black' },
  { id: 'wipeleft', label: 'Wipe left' },
  { id: 'wiperight', label: 'Wipe right' },
  { id: 'slideleft', label: 'Slide left' },
  { id: 'slideright', label: 'Slide right' }
];

export const len = (c: { start: number; end: number }) => Math.max(0, c.end - c.start);

export const emptyDoc = (): Doc => ({
  v: 2,
  clips: [],
  texts: [],
  audio_clips: [],
  canvas: { aspect: '16:9', fit: 'contain', fps: 30, bg: '#000000' },
  volume: 1,
  media_ids: [],
  export_preset: { height: 1080, format: 'mp4', quality: 'standard', fps: null, enhance_2k: false }
});

export function normalizeDoc(raw: any): Doc {
  const base = emptyDoc();
  if (!raw || typeof raw !== 'object') return base;
  const clips: Clip[] = Array.isArray(raw.clips)
    ? raw.clips.map((c: any) => ({
        id: String(c.id ?? ''),
        asset: String(c.asset ?? ''),
        kind: c.kind === 'image' ? 'image' : 'video',
        track: Number.isInteger(c.track) ? Math.max(0, Math.min(3, c.track)) : 0,
        at: typeof c.at === 'number' && Number.isFinite(c.at) ? Math.max(0, c.at) : null,
        start: Number(c.start) || 0,
        end: Math.max((Number(c.start) || 0) + MIN_CLIP, Number(c.end) || MIN_CLIP),
        volume: typeof c.volume === 'number' ? c.volume : 1,
        mute: Boolean(c.mute),
        crop: c.crop && typeof c.crop === 'object' ? { x: Number(c.crop.x) || 0, y: Number(c.crop.y) || 0, w: Number(c.crop.w) || 16, h: Number(c.crop.h) || 16 } : null,
        rotate: ([0, 90, 180, 270].includes(c.rotate) ? c.rotate : 0) as Clip['rotate'],
        flip: Boolean(c.flip),
        scale: typeof c.scale === 'number' && Number.isFinite(c.scale) ? c.scale : 1,
        x: typeof c.x === 'number' && Number.isFinite(c.x) ? c.x : 0,
        y: typeof c.y === 'number' && Number.isFinite(c.y) ? c.y : 0,
        opacity: typeof c.opacity === 'number' && Number.isFinite(c.opacity) ? c.opacity : 1,
        transition: c.transition && typeof c.transition === 'object' && c.transition.type && c.transition.type !== 'none'
          ? { type: c.transition.type as TransitionType, duration: Math.max(0.05, Math.min(3, Number(c.transition.duration) || 0.5)) }
          : null,
        label: String(c.label ?? ''),
        prompt: c.prompt ?? null,
        model: c.model ?? null
      }))
    : [];
  const texts: TextOverlay[] = Array.isArray(raw.texts)
    ? raw.texts.map((t: any) => ({
        id: String(t.id ?? ''),
        text: String(t.text ?? 'Title'),
        start: Math.max(0, Number(t.start) || 0),
        end: Math.max((Number(t.start) || 0) + 0.1, Number(t.end) || 2),
        font: (['sans', 'serif', 'mono', 'condensed', 'display'].includes(t.font) ? t.font : 'sans') as FontId,
        size: Number(t.size) || 48,
        weight: t.weight === 'normal' ? 'normal' : 'bold',
        color: typeof t.color === 'string' && t.color ? t.color : '#ffffff',
        bg: typeof t.bg === 'string' && t.bg ? t.bg : null,
        x: typeof t.x === 'number' ? t.x : 0.5,
        y: typeof t.y === 'number' ? t.y : 0.82,
        align: (['left', 'center', 'right'].includes(t.align) ? t.align : 'center') as TextOverlay['align'],
        anim_in: (['none', 'fade', 'slide_up', 'slide_down'].includes(t.anim_in) ? t.anim_in : 'fade') as TextAnim,
        anim_out: (['none', 'fade', 'slide_up', 'slide_down'].includes(t.anim_out) ? t.anim_out : 'fade') as TextAnim,
        anim_dur: typeof t.anim_dur === 'number' ? t.anim_dur : 0.35
      }))
    : [];
  const audio_clips: AudioClip[] = Array.isArray(raw.audio_clips)
    ? raw.audio_clips.map((a: any) => ({
        id: String(a.id ?? ''),
        asset: String(a.asset ?? ''),
        label: String(a.label ?? ''),
        track: Number.isInteger(a.track) ? Math.max(0, Math.min(3, a.track)) : 0,
        at: Math.max(0, Number(a.at) || 0),
        start: Math.max(0, Number(a.start) || 0),
        end: Math.max((Number(a.start) || 0) + MIN_CLIP, Number(a.end) || 1),
        volume: typeof a.volume === 'number' ? a.volume : 0.8,
        mute: Boolean(a.mute),
        fade_in: Math.max(0, Number(a.fade_in) || 0),
        fade_out: Math.max(0, Number(a.fade_out) || 0)
      }))
    : [];
  const c = raw.canvas && typeof raw.canvas === 'object' ? raw.canvas : {};
  return {
    v: 2,
    clips,
    texts,
    audio_clips,
    canvas: {
      aspect: c.aspect ?? base.canvas.aspect,
      fit: c.fit ?? base.canvas.fit,
      fps: typeof c.fps === 'number' ? c.fps : null,
      bg: typeof c.bg === 'string' && c.bg ? c.bg : '#000000'
    },
    volume: typeof raw.volume === 'number' ? raw.volume : 1,
    media_ids: Array.isArray(raw.media_ids) ? raw.media_ids.filter((x: any) => typeof x === 'string') : [],
    export_preset: raw.export_preset ? { ...base.export_preset!, ...raw.export_preset } : base.export_preset
  };
}
