// AI-Native Video Studio reactive state: saved multitrack project, project-scoped AI-generated media bin,
// multitrack clips (V1 main images/videos + V2 overlays), animated text overlays, multitrack audio, undo/redo, and autosave.
import { ApiError, api, apiHeaders, get, post } from '$lib/api';
import { errText } from '$lib/chat/thread.svelte';
import { fetchAsset, type Asset } from '$lib/media/assets';
import {
  DEFAULT_IMAGE_DUR,
  DEFAULT_STUDIO_FONTS,
  MIN_CLIP,
  emptyDoc,
  len,
  normalizeDoc,
  type Aspect,
  type AudioClip,
  type Canvas,
  type Clip,
  type Doc,
  type ExportPreset,
  type Fit,
  type Project,
  type ProjectMediaResponse,
  type ProjectSummary,
  type SaveState,
  type Selection,
  type StudioFont,
  type TextOverlay,
  type Transition
} from './types';
import { centredCrop, type Dim } from './geometry';
import { frameStateAt, mainTrackLayout, timelineExtent, totalDuration, type MainSlot } from './timeline';

const uid = (p: string) => p + Math.random().toString(36).slice(2, 10);
const clone = <T,>(x: T): T => JSON.parse(JSON.stringify(x));
const round = (n: number) => Math.round(n * 1000) / 1000;
const cleanName = (s: string | undefined, fallback: string) =>
  (s || fallback).replace(/\.[A-Za-z0-9]{1,5}$/, '').slice(0, 120);

export class Editor {
  project = $state<Project | null>(null);
  projects = $state<ProjectSummary[]>([]);
  assets = $state<Record<string, Asset>>({});
  missing = $state<Record<string, boolean>>({});
  projectMedia = $state<ProjectMediaResponse>({ generated: [], imported: [] });
  mediaLoading = $state(false);
  fonts = $state<StudioFont[]>(DEFAULT_STUDIO_FONTS);

  selection = $state<Selection>(null);
  t = $state(0);
  playing = $state(false);
  saveState = $state<SaveState>('saved');
  saveError = $state('');
  error = $state('');
  loading = $state(true);
  undoable = $state(0);
  redoable = $state(0);

  private past: string[] = [];
  private future: string[] = [];
  private timer: ReturnType<typeof setTimeout> | null = null;
  private inflight = false;
  private again = false;
  private burstKey = '';
  private burstAt = 0;

  get doc(): Doc { return this.project?.doc ?? emptyDoc(); }
  get clips(): Clip[] { return this.doc.clips; }
  get mainClips(): Clip[] { return this.doc.clips.filter((c) => (c.track ?? 0) === 0); }
  get overlayClips(): Clip[] { return this.doc.clips.filter((c) => (c.track ?? 0) > 0); }
  get texts(): TextOverlay[] { return this.doc.texts; }
  get audioClips(): AudioClip[] { return this.doc.audio_clips; }

  get layout(): { slots: MainSlot[]; total: number } { return mainTrackLayout(this.doc.clips); }
  get slots(): MainSlot[] { return this.layout.slots; }
  get total(): number { return totalDuration(this.doc); }
  get extent(): number { return timelineExtent(this.doc); }
  get hasContent(): boolean { return this.doc.clips.length > 0 || this.doc.texts.length > 0 || this.doc.audio_clips.length > 0; }

  // Backward-compatible selection getters
  get sel(): string | null { return this.selection?.kind === 'clip' ? this.selection.id : null; }
  set sel(id: string | null) { this.selection = id ? { kind: 'clip', id } : null; }
  get selected(): Clip | null { return this.selection?.kind === 'clip' ? (this.doc.clips.find((c) => c.id === this.selection!.id) ?? null) : null; }
  get selectedText(): TextOverlay | null { return this.selection?.kind === 'text' ? (this.doc.texts.find((x) => x.id === this.selection!.id) ?? null) : null; }
  get selectedAudio(): AudioClip | null { return this.selection?.kind === 'audio' ? (this.doc.audio_clips.find((x) => x.id === this.selection!.id) ?? null) : null; }

  select(kind: 'clip' | 'text' | 'audio', id: string) { this.selection = { kind, id }; }
  clearSelection() { this.selection = null; }

  dim = (assetId: string): Dim | null => {
    const a = this.assets[assetId];
    return a?.width && a?.height ? { w: a.width, h: a.height } : null;
  };
  assetLen = (assetId: string): number => this.assets[assetId]?.duration ?? Infinity;

  frameAt(t: number) { return frameStateAt(this.doc, t); }

  // ---- loading & project lifecycle ------------------------------------------------------------------------------------
  async loadFonts() {
    try {
      const r: any = await get('/api/editor/fonts');
      if (Array.isArray(r?.fonts) && r.fonts.length) this.fonts = r.fonts;
    } catch { /* keep default fonts */ }
  }

  async list() {
    this.loading = true; this.error = '';
    try { this.projects = await get('/api/editor/projects'); } catch (e) { this.error = errText(e); } finally { this.loading = false; }
  }

  async open(id: string) {
    this.loading = true; this.error = '';
    try {
      const p: Project = await get(`/api/editor/projects/${id}`);
      p.doc = normalizeDoc(p.doc);
      this.project = p;
      this.past = []; this.future = []; this.counts();
      this.saveState = 'saved'; this.t = 0; this.playing = false;
      this.selection = p.doc.clips[0] ? { kind: 'clip', id: p.doc.clips[0].id } : null;
      const assetIds = [
        ...p.doc.clips.map((c) => c.asset),
        ...p.doc.audio_clips.map((a) => a.asset),
        ...p.doc.media_ids
      ];
      await Promise.all([this.need(assetIds), this.loadProjectMedia(), this.loadFonts()]);
    } catch (e) { this.error = errText(e); this.project = null; } finally { this.loading = false; }
  }

  async create(title = 'Untitled project', initialAssets: Asset[] = []): Promise<string | null> {
    this.error = '';
    try {
      const p: Project = await post('/api/editor/projects', { title, doc: emptyDoc() });
      await this.open(p.id);
      if (initialAssets.length) await this.add(initialAssets);
      return p.id;
    } catch (e) { this.error = errText(e); return null; }
  }

  async remove(id: string) {
    try {
      await api('DELETE', `/api/editor/projects/${id}`);
      this.projects = this.projects.filter((p) => p.id !== id);
      if (this.project?.id === id) this.project = null;
    } catch (e) { this.error = errText(e); }
  }

  close() {
    this.flush();
    this.project = null;
    this.projectMedia = { generated: [], imported: [] };
    this.playing = false;
    this.selection = null;
  }

  async loadProjectMedia() {
    if (!this.project) return;
    this.mediaLoading = true;
    try {
      const r: ProjectMediaResponse = await get(`/api/editor/projects/${this.project.id}/media`);
      this.projectMedia = {
        generated: Array.isArray(r?.generated) ? r.generated : [],
        imported: Array.isArray(r?.imported) ? r.imported : []
      };
      // Populate asset cache from variants so thumbnails/durations are instant
      for (const item of [...this.projectMedia.generated, ...this.projectMedia.imported]) {
        for (const v of item.variants ?? []) {
          if (v?.id && !this.assets[v.id]) {
            this.assets[v.id] = v as Asset;
          }
        }
      }
    } catch { /* non-fatal */ } finally { this.mediaLoading = false; }
  }

  async need(ids: string[]) {
    await Promise.all([...new Set(ids)].filter((id) => id && !this.assets[id] && !this.missing[id]).map(async (id) => {
      try { this.assets[id] = await fetchAsset(id); } catch (e) { if (e instanceof ApiError && e.status === 404) this.missing[id] = true; }
    }));
  }

  // ---- undo / redo ----------------------------------------------------------------------------------------------------
  private counts() { this.undoable = this.past.length; this.redoable = this.future.length; }
  private change(fn: (d: Doc) => void, merge = false) {
    if (!this.project) return;
    const before = JSON.stringify(this.project.doc);
    if (!merge || !this.past.length) { this.past.push(before); if (this.past.length > 80) this.past.shift(); }
    this.future = [];
    fn(this.project.doc);
    this.counts(); this.touch();
  }
  private edit(key: string, fn: (d: Doc) => void) {
    const merge = this.burstKey === key && Date.now() - this.burstAt < 900;
    this.burstKey = key; this.burstAt = Date.now();
    this.change(fn, merge);
  }
  undo() {
    const s = this.past.pop();
    if (s === undefined || !this.project) return;
    this.future.push(JSON.stringify(this.project.doc));
    this.project.doc = normalizeDoc(JSON.parse(s));
    this.fixSel(); this.counts(); this.touch();
  }
  redo() {
    const s = this.future.pop();
    if (s === undefined || !this.project) return;
    this.past.push(JSON.stringify(this.project.doc));
    this.project.doc = normalizeDoc(JSON.parse(s));
    this.fixSel(); this.counts(); this.touch();
  }
  private fixSel() {
    if (this.selection) {
      const { kind, id } = this.selection;
      const exists =
        (kind === 'clip' && this.doc.clips.some((c) => c.id === id)) ||
        (kind === 'text' && this.doc.texts.some((x) => x.id === id)) ||
        (kind === 'audio' && this.doc.audio_clips.some((x) => x.id === id));
      if (!exists) this.selection = this.doc.clips[0] ? { kind: 'clip', id: this.doc.clips[0].id } : null;
    }
    this.t = Math.min(this.t, this.total);
  }

  // ---- adding media (AI-generated or imported: images, videos, audio) -------------------------------------------------
  pinMedia(assetId: string) {
    if (!this.project || !assetId) return;
    if (!this.project.doc.media_ids.includes(assetId)) {
      this.project.doc.media_ids = [...this.project.doc.media_ids, assetId];
      this.touch();
    }
  }

  async add(assets: Asset[], opts: { track?: number; at?: number; prompt?: string | null; model?: string | null } = {}) {
    if (!assets.length) return;
    await this.need(assets.map((a) => a.id));
    for (const a of assets) this.assets[a.id] = a;
    this.error = '';

    let lastSel: Selection = null;
    this.change((d) => {
      for (const a of assets) {
        if (!d.media_ids.includes(a.id)) d.media_ids.push(a.id);
        if (a.kind === 'audio') {
          const dur = round(Math.max(MIN_CLIP, a.duration ?? 5));
          const defaultAt = this.total > 0.5 && this.t >= this.total - 0.25 ? 0 : this.t;
          const ac: AudioClip = {
            id: uid('a'),
            asset: a.id,
            label: cleanName(a.name, 'Audio'),
            track: opts.track ?? 0,
            at: round(Math.max(0, opts.at ?? defaultAt)),
            start: 0,
            end: dur,
            volume: 0.85,
            mute: false,
            fade_in: 0,
            fade_out: 0
          };
          d.audio_clips.push(ac);
          lastSel = { kind: 'audio', id: ac.id };
        } else if (a.kind === 'video' || a.kind === 'image') {
          const isImg = a.kind === 'image';
          const track = opts.track ?? 0;
          const dur = isImg ? DEFAULT_IMAGE_DUR : round(Math.max(MIN_CLIP, a.duration ?? 4));
          const defaultAt = this.total > 0.5 && this.t >= this.total - 0.25 ? 0 : this.t;
          const c: Clip = {
            id: uid('c'),
            asset: a.id,
            kind: isImg ? 'image' : 'video',
            track,
            at: track > 0 ? round(Math.max(0, opts.at ?? defaultAt)) : null,
            start: 0,
            end: dur,
            volume: 1,
            mute: isImg,
            crop: null,
            rotate: 0,
            flip: false,
            scale: track > 0 ? 0.45 : 1,
            x: 0,
            y: 0,
            opacity: 1,
            transition: null,
            label: cleanName(a.name ?? opts.prompt ?? undefined, isImg ? 'Image' : 'Video'),
            prompt: opts.prompt ?? a.prompt ?? null,
            model: opts.model ?? null
          };
          d.clips.push(c);
          lastSel = { kind: 'clip', id: c.id };
        }
      }
    });
    if (lastSel) this.selection = lastSel;
    this.loadProjectMedia();
  }

  // ---- visual clip operations -----------------------------------------------------------------------------------------
  patch(id: string, p: Partial<Clip>, key = '') {
    const apply = (d: Doc) => { const c = d.clips.find((x) => x.id === id); if (c) Object.assign(c, p); };
    key ? this.edit(`${id}:${key}`, apply) : this.change(apply);
  }

  setTransition(id: string, tr: Transition | null) {
    this.patch(id, { transition: tr && tr.type !== 'none' ? { type: tr.type, duration: Math.max(0.1, Math.min(3, round(tr.duration))) } : null });
  }

  trim(id: string, start: number | null, end: number | null, key = 'trim') {
    const c = this.doc.clips.find((x) => x.id === id);
    if (!c) return;
    if (c.kind === 'image') {
      const nextDur = Math.max(MIN_CLIP, Math.min(120, end ?? c.end));
      this.patch(id, { start: 0, end: round(nextDur) }, key);
      return;
    }
    const max = this.assetLen(c.asset);
    let s = start ?? c.start, e = end ?? c.end;
    s = Math.max(0, Math.min(s, e - MIN_CLIP));
    e = Math.min(isFinite(max) ? max : e, Math.max(e, s + MIN_CLIP));
    if (start != null && e - s < MIN_CLIP) s = e - MIN_CLIP;
    this.patch(id, { start: round(s), end: round(e) }, key);
  }

  moveMain(id: string, toMainIdx: number) {
    const mains = this.mainClips;
    const fromMainIdx = mains.findIndex((c) => c.id === id);
    toMainIdx = Math.max(0, Math.min(mains.length - 1, toMainIdx));
    if (fromMainIdx < 0 || fromMainIdx === toMainIdx) return;
    this.change((d) => {
      const mainList = d.clips.filter((c) => (c.track ?? 0) === 0);
      const others = d.clips.filter((c) => (c.track ?? 0) > 0);
      const [moved] = mainList.splice(fromMainIdx, 1);
      mainList.splice(toMainIdx, 0, moved);
      if (mainList[0]) mainList[0].transition = null;
      d.clips = [...mainList, ...others];
    });
  }

  /** Backward-compatible alias */
  move(id: string, to: number) { this.moveMain(id, to); }

  moveOverlay(id: string, at: number, key = 'ovmove') {
    this.patch(id, { at: round(Math.max(0, at)) }, key);
  }

  setClipTrack(id: string, track: 0 | 1) {
    const c = this.doc.clips.find((x) => x.id === id);
    if (!c || c.track === track) return;
    if (track === 1) {
      this.patch(id, { track: 1, at: round(Math.max(0, this.t)), transition: null, scale: c.scale === 1 ? 0.45 : c.scale });
    } else {
      this.patch(id, { track: 0, at: null, scale: 1, x: 0, y: 0, opacity: 1 });
    }
  }

  rotate(id: string, by: 90 | -90) {
    const c = this.doc.clips.find((x) => x.id === id);
    if (c) this.patch(id, { rotate: ((((c.rotate + by) % 360) + 360) % 360) as Clip['rotate'], crop: null });
  }

  cropTo(id: string, ratio: number | null) {
    const c = this.doc.clips.find((x) => x.id === id), d = c ? this.dim(c.asset) : null;
    if (c && d) this.patch(id, { crop: centredCrop(d, c.rotate, ratio) });
  }

  duplicateClip(id: string) {
    const i = this.doc.clips.findIndex((c) => c.id === id);
    if (i < 0) return;
    const orig = this.doc.clips[i];
    const copy: Clip = {
      ...clone(orig),
      id: uid('c'),
      transition: null,
      at: (orig.track ?? 0) > 0 ? round((orig.at ?? 0) + len(orig)) : null
    };
    this.change((d) => { d.clips.splice(i + 1, 0, copy); });
    this.select('clip', copy.id);
  }

  removeClip(id: string) {
    const i = this.doc.clips.findIndex((c) => c.id === id);
    if (i < 0) return;
    this.change((d) => {
      d.clips.splice(i, 1);
      const firstMain = d.clips.find((c) => (c.track ?? 0) === 0);
      if (firstMain) firstMain.transition = null;
    });
    this.fixSel();
  }

  // ---- text overlay operations ----------------------------------------------------------------------------------------
  addText(partial: Partial<TextOverlay> = {}) {
    const defaultStart = this.total > 0.5 && this.t >= this.total - 0.3 ? 0 : this.t;
    const start = round(Math.max(0, partial.start ?? defaultStart));
    const maxWindow = this.total > 0.5 ? Math.min(this.total, start + 3.0) : start + 3.0;
    const defaultEnd = Math.max(start + 1.0, maxWindow);
    const tx: TextOverlay = {
      id: uid('t'),
      text: partial.text ?? 'Your title here',
      start,
      end: round(partial.end ?? defaultEnd),
      font: partial.font ?? 'sans',
      size: partial.size ?? 52,
      weight: partial.weight ?? 'bold',
      color: partial.color ?? '#ffffff',
      bg: partial.bg ?? '#000000',
      x: partial.x ?? 0.5,
      y: partial.y ?? 0.82,
      align: partial.align ?? 'center',
      anim_in: partial.anim_in ?? 'fade',
      anim_out: partial.anim_out ?? 'fade',
      anim_dur: partial.anim_dur ?? 0.35
    };
    this.change((d) => { d.texts.push(tx); });
    this.select('text', tx.id);
  }

  patchText(id: string, p: Partial<TextOverlay>, key = '') {
    const apply = (d: Doc) => {
      const tx = d.texts.find((x) => x.id === id);
      if (!tx) return;
      Object.assign(tx, p);
      tx.start = Math.max(0, round(tx.start));
      tx.end = Math.max(round(tx.start + 0.1), round(tx.end));
    };
    key ? this.edit(`${id}:${key}`, apply) : this.change(apply);
  }

  removeText(id: string) {
    this.change((d) => { d.texts = d.texts.filter((x) => x.id !== id); });
    this.fixSel();
  }

  // ---- audio track operations -----------------------------------------------------------------------------------------
  patchAudio(id: string, p: Partial<AudioClip>, key = '') {
    const apply = (d: Doc) => { const ac = d.audio_clips.find((x) => x.id === id); if (ac) Object.assign(ac, p); };
    key ? this.edit(`${id}:${key}`, apply) : this.change(apply);
  }

  trimAudio(id: string, start: number | null, end: number | null, key = 'atrim') {
    const ac = this.doc.audio_clips.find((x) => x.id === id);
    if (!ac) return;
    const max = this.assetLen(ac.asset);
    let s = start ?? ac.start, e = end ?? ac.end;
    s = Math.max(0, Math.min(s, e - MIN_CLIP));
    e = Math.min(isFinite(max) ? max : e, Math.max(e, s + MIN_CLIP));
    if (start != null && e - s < MIN_CLIP) s = e - MIN_CLIP;
    this.patchAudio(id, { start: round(s), end: round(e) }, key);
  }

  /** NLE left-edge trim for positioned audio clips: shifts `at` and `start` together so the right edge stays anchored. */
  trimAudioLeft(id: string, deltaSec: number, at0: number, s0: number, e0: number, key = 'drag') {
    const ac = this.doc.audio_clips.find((x) => x.id === id);
    if (!ac) return;
    const maxShiftRight = e0 - s0 - MIN_CLIP;
    const minShiftLeft = Math.max(-s0, -at0);
    const shift = Math.max(minShiftLeft, Math.min(maxShiftRight, deltaSec));
    this.patchAudio(id, { at: round(at0 + shift), start: round(s0 + shift) }, key);
  }

  /** NLE left-edge trim for positioned V2 overlay clips: shifts `at` and `start` together so the right edge stays anchored. */
  trimOverlayLeft(id: string, deltaSec: number, at0: number, s0: number, e0: number, key = 'drag') {
    const c = this.doc.clips.find((x) => x.id === id);
    if (!c) return;
    const maxShiftRight = e0 - s0 - MIN_CLIP;
    const minShiftLeft = c.kind === 'image' ? -at0 : Math.max(-s0, -at0);
    const shift = Math.max(minShiftLeft, Math.min(maxShiftRight, deltaSec));
    if (c.kind === 'image') {
      this.patch(id, { at: round(at0 + shift), start: 0, end: round(Math.max(MIN_CLIP, e0 - shift)) }, key);
    } else {
      this.patch(id, { at: round(at0 + shift), start: round(s0 + shift) }, key);
    }
  }

  moveAudio(id: string, at: number, track?: number, key = 'amove') {
    this.patchAudio(id, { at: round(Math.max(0, at)), ...(track !== undefined ? { track } : {}) }, key);
  }

  removeAudio(id: string) {
    this.change((d) => { d.audio_clips = d.audio_clips.filter((x) => x.id !== id); });
    this.fixSel();
  }

  // ---- unified split & remove at playhead -----------------------------------------------------------------------------
  split(): boolean {
    const t = this.t;
    // 1) If an audio clip is selected and playhead is inside it, split it
    if (this.selection?.kind === 'audio') {
      const ac = this.selectedAudio;
      if (ac) {
        const rel = t - ac.at;
        if (rel >= MIN_CLIP && len(ac) - rel >= MIN_CLIP) {
          const cut = round(ac.start + rel);
          const second: AudioClip = { ...clone(ac), id: uid('a'), at: round(t), start: cut, fade_in: 0 };
          this.change((d) => {
            const idx = d.audio_clips.findIndex((x) => x.id === ac.id);
            d.audio_clips[idx].end = cut;
            d.audio_clips[idx].fade_out = 0;
            d.audio_clips.splice(idx + 1, 0, second);
          });
          this.select('audio', second.id);
          return true;
        }
      }
    }
    // 2) If an overlay clip is selected and playhead is inside it, split it
    if (this.selection?.kind === 'clip' && this.selected && (this.selected.track ?? 0) > 0) {
      const c = this.selected;
      const startAt = c.at ?? 0;
      const rel = t - startAt;
      if (rel >= MIN_CLIP && len(c) - rel >= MIN_CLIP) {
        const cut = c.kind === 'image' ? round(rel) : round(c.start + rel);
        const second: Clip = {
          ...clone(c),
          id: uid('c'),
          at: round(t),
          start: c.kind === 'image' ? 0 : cut,
          end: c.kind === 'image' ? round(len(c) - rel) : c.end
        };
        this.change((d) => {
          const idx = d.clips.findIndex((x) => x.id === c.id);
          d.clips[idx].end = cut;
          d.clips.splice(idx + 1, 0, second);
        });
        this.select('clip', second.id);
        return true;
      }
    }
    // 3) Otherwise split the main-track clip under the playhead
    const st = this.frameAt(t);
    if (!st.primary) { this.error = 'Place the playhead over a clip to split it.'; return false; }
    const slot = st.primary.slot;
    const c = slot.clip;
    const rel = t - slot.start;
    if (rel < MIN_CLIP || slot.dur - rel < MIN_CLIP) {
      this.error = 'Move the playhead inside a clip, at least 0.1 s from its ends, to split it.';
      return false;
    }
    this.error = '';
    const second: Clip = c.kind === 'image'
      ? { ...clone(c), id: uid('c'), start: 0, end: round(slot.dur - rel), transition: null }
      : { ...clone(c), id: uid('c'), start: round(c.start + rel), transition: null };
    this.change((d) => {
      const idx = d.clips.findIndex((x) => x.id === c.id);
      d.clips[idx].end = c.kind === 'image' ? round(rel) : round(c.start + rel);
      d.clips.splice(idx + 1, 0, second);
    });
    this.select('clip', second.id);
    return true;
  }

  removeSelected() {
    if (!this.selection) return;
    if (this.selection.kind === 'clip') this.removeClip(this.selection.id);
    else if (this.selection.kind === 'text') this.removeText(this.selection.id);
    else if (this.selection.kind === 'audio') this.removeAudio(this.selection.id);
  }

  // ---- canvas & project settings --------------------------------------------------------------------------------------
  setCanvas(p: Partial<Canvas>) { this.change((d) => { Object.assign(d.canvas, p); }); }
  setVolume(v: number) { this.edit('master', (d) => { d.volume = Math.max(0, Math.min(2, v)); }); }
  setExportPreset(p: ExportPreset) { this.change((d) => { d.export_preset = { ...p }; }); }
  rename(title: string) { if (this.project) { this.project.title = title.slice(0, 120); this.touch(); } }

  // ---- saving ---------------------------------------------------------------------------------------------------------
  private touch() {
    this.saveState = 'dirty';
    if (this.timer) clearTimeout(this.timer);
    this.timer = setTimeout(() => this.save(), 900);
  }
  flush(keepalive = false) {
    if (this.timer) { clearTimeout(this.timer); this.timer = null; }
    if (this.saveState !== 'dirty' || !this.project) return;
    if (keepalive && typeof fetch === 'function') {
      const p = this.project;
      const body = JSON.stringify({ title: p.title, doc: p.doc, version: p.version });
      try {
        fetch(`/api/editor/projects/${p.id}`, {
          method: 'PUT',
          credentials: 'same-origin',
          keepalive: true,
          headers: { 'content-type': 'application/json', ...apiHeaders('PUT') },
          body
        }).catch(() => {});
        return;
      } catch { /* fall back to normal save */ }
    }
    return this.save(this.project);
  }

  async save(target?: Project | null): Promise<boolean> {
    const p = target ?? this.project;
    if (!p) return true;
    if (this.inflight) { this.again = true; return false; }
    if (this.timer) { clearTimeout(this.timer); this.timer = null; }
    this.inflight = true; this.saveState = 'saving'; this.saveError = '';
    const sent = JSON.stringify(p.doc) + p.title;
    try {
      const r: Project = await api('PUT', `/api/editor/projects/${p.id}`, { title: p.title, doc: p.doc, version: p.version });
      p.version = r.version; p.updated_at = r.updated_at;
      this.saveState = JSON.stringify(p.doc) + p.title === sent && !this.again ? 'saved' : 'dirty';
    } catch (e) {
      if (e instanceof ApiError && e.status === 409) { this.saveState = 'conflict'; this.saveError = e.message; }
      else { this.saveState = 'error'; this.saveError = errText(e); }
    } finally {
      this.inflight = false;
      if (this.again && this.saveState === 'dirty') { this.again = false; return this.save(p); }
      this.again = false;
    }
    return this.saveState === 'saved';
  }

  async resolve(keepMine: boolean) {
    const p = this.project;
    if (!p) return;
    try {
      const theirs: Project = await get(`/api/editor/projects/${p.id}`);
      theirs.doc = normalizeDoc(theirs.doc);
      if (keepMine) { p.version = theirs.version; this.saveState = 'dirty'; await this.save(); }
      else {
        this.project = theirs; this.past = []; this.future = []; this.counts();
        this.saveState = 'saved'; this.fixSel();
        await this.need([...theirs.doc.clips.map((c) => c.asset), ...theirs.doc.audio_clips.map((a) => a.asset)]);
      }
    } catch (e) { this.error = errText(e); }
  }
}
