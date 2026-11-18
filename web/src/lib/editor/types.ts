// The Video Editor's project document, exactly as the server stores it (routers/editor.py). Times are seconds in the SOURCE file; the timeline is the
// clips in order, one after another.
export type Crop = { x: number; y: number; w: number; h: number };
export type Clip = { id: string; asset: string; start: number; end: number; volume: number; mute: boolean; crop: Crop | null; rotate: 0 | 90 | 180 | 270; flip: boolean; label: string };
export type Aspect = 'source' | '16:9' | '9:16' | '1:1' | '4:3' | '3:4' | '21:9';
export type Fit = 'contain' | 'cover' | 'stretch';
export type Doc = { v: 1; clips: Clip[]; canvas: { aspect: Aspect; fit: Fit; fps: number | null }; volume: number };
export type Project = { id: string; title: string; version: number; doc: Doc; updated_at: number; created_at: number };
export type ProjectSummary = { id: string; title: string; version: number; updated_at: number; clips: number; duration: number; thumb: string | null };
export type SaveState = 'saved' | 'dirty' | 'saving' | 'error' | 'conflict';

export const MIN_CLIP = 0.1;
export const emptyDoc = (): Doc => ({ v: 1, clips: [], canvas: { aspect: 'source', fit: 'contain', fps: null }, volume: 1 });
export const len = (c: Pick<Clip, 'start' | 'end'>) => Math.max(0, c.end - c.start);
