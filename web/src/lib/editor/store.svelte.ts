// The Video Editor's state: the open project, the files it uses, what is selected, where the playhead is, undo/redo and saving.
// The project lives on the server (saved a moment after every change; a stale save is refused rather than merged), so closing the tab loses nothing.
import { ApiError, api, get, post } from '$lib/api';
import { errText } from '$lib/chat/thread.svelte';
import { fetchAsset, type Asset } from '$lib/media/assets';
import { MIN_CLIP, emptyDoc, len, type Aspect, type Clip, type Doc, type Fit, type Project, type ProjectSummary, type SaveState } from './types';
import { centredCrop, type Dim } from './geometry';

const uidc = () => 'c' + Math.random().toString(36).slice(2, 10);
const clone = <T,>(x: T): T => JSON.parse(JSON.stringify(x));
const round = (n: number) => Math.round(n * 1000) / 1000;

export class Editor {
  project = $state<Project | null>(null);
  projects = $state<ProjectSummary[]>([]);
  assets = $state<Record<string, Asset>>({});
  missing = $state<Record<string, boolean>>({});
  sel = $state<string | null>(null);
  t = $state(0);                 // the playhead, in seconds along the timeline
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

  get doc(): Doc { return this.project?.doc ?? emptyDoc(); }
  get clips(): Clip[] { return this.doc.clips; }
  /** start of every clip along the timeline */
  get offsets(): number[] { let a = 0; return this.clips.map((c) => { const o = a; a += len(c); return o; }); }
  get total(): number { return this.clips.reduce((a, c) => a + len(c), 0); }
  get selected(): Clip | null { return this.clips.find((c) => c.id === this.sel) ?? null; }
  dim = (assetId: string): Dim | null => { const a = this.assets[assetId]; return a?.width && a?.height ? { w: a.width, h: a.height } : null; };
  assetLen = (assetId: string): number => this.assets[assetId]?.duration ?? Infinity;

  /** Which clip the timeline time falls in, and how far into the source file that is. */
  at(t: number): { i: number; local: number } | null {
    const o = this.offsets, n = this.clips.length;
    if (!n) return null;
    for (let i = n - 1; i >= 0; i--) if (t >= o[i] - 1e-6) return { i, local: Math.min(this.clips[i].end, this.clips[i].start + Math.max(0, t - o[i])) };
    return { i: 0, local: this.clips[0].start };
  }

  // ---- opening ---------------------------------------------------------------------------------------------------------
  async list() {
    this.loading = true; this.error = '';
    try { this.projects = await get('/api/editor/projects'); } catch (e) { this.error = errText(e); } finally { this.loading = false; }
  }

  async open(id: string) {
    this.loading = true; this.error = '';
    try {
      const p: Project = await get(`/api/editor/projects/${id}`);
      this.project = p; this.past = []; this.future = []; this.counts(); this.saveState = 'saved'; this.t = 0; this.playing = false;
      this.sel = p.doc.clips[0]?.id ?? null;
      await this.need(p.doc.clips.map((c) => c.asset));
    } catch (e) { this.error = errText(e); this.project = null; } finally { this.loading = false; }
  }

  async create(title = 'Untitled project', clips: Asset[] = []): Promise<string | null> {
    this.error = '';
    try {
      const p: Project = await post('/api/editor/projects', { title, doc: emptyDoc() });
      await this.open(p.id);
      if (clips.length) await this.add(clips);
      return p.id;
    } catch (e) { this.error = errText(e); return null; }
  }

  async remove(id: string) {
    try { await api('DELETE', `/api/editor/projects/${id}`); this.projects = this.projects.filter((p) => p.id !== id); if (this.project?.id === id) this.project = null; }
    catch (e) { this.error = errText(e); }
  }

  close() { this.flush(); this.project = null; this.playing = false; this.sel = null; }

  /** Learn what the files on the timeline are (size, length). A file that is gone is marked, never silently dropped. */
  async need(ids: string[]) {
    await Promise.all([...new Set(ids)].filter((id) => !this.assets[id] && !this.missing[id]).map(async (id) => {
      try { this.assets[id] = await fetchAsset(id); } catch (e) { if (e instanceof ApiError && e.status === 404) this.missing[id] = true; }
    }));
  }

  // ---- editing (every change is one undo step) --------------------------------------------------------------------------
  private counts() { this.undoable = this.past.length; this.redoable = this.future.length; }
  private change(fn: (d: Doc) => void, merge = false) {
    if (!this.project) return;
    const before = JSON.stringify(this.project.doc);
    if (!merge || !this.past.length) { this.past.push(before); if (this.past.length > 80) this.past.shift(); }
    this.future = [];
    fn(this.project.doc);
    this.counts(); this.touch();
  }
  /** a burst of edits to one thing (dragging a trim handle, a slider) is a single undo step */
  private burstKey = '';
  private burstAt = 0;
  private edit(key: string, fn: (d: Doc) => void) {
    const merge = this.burstKey === key && Date.now() - this.burstAt < 900;
    this.burstKey = key; this.burstAt = Date.now();
    this.change(fn, merge);
  }
  undo() { const s = this.past.pop(); if (s === undefined || !this.project) return; this.future.push(JSON.stringify(this.project.doc)); this.project.doc = JSON.parse(s); this.fixSel(); this.counts(); this.touch(); }
  redo() { const s = this.future.pop(); if (s === undefined || !this.project) return; this.past.push(JSON.stringify(this.project.doc)); this.project.doc = JSON.parse(s); this.fixSel(); this.counts(); this.touch(); }
  private fixSel() { if (this.sel && !this.clips.some((c) => c.id === this.sel)) this.sel = this.clips[0]?.id ?? null; this.t = Math.min(this.t, this.total); }

  async add(assets: Asset[]) {
    const vids = assets.filter((a) => a.kind === 'video' && a.duration);
    await this.need(vids.map((a) => a.id));
    for (const a of vids) this.assets[a.id] = a;
    if (!vids.length) { this.error = 'Only videos can go on the timeline.'; return; }
    this.error = '';
    let last = '';
    this.change((d) => { for (const a of vids) { const c: Clip = { id: uidc(), asset: a.id, start: 0, end: round(a.duration!), volume: 1, mute: false, crop: null, rotate: 0, flip: false, label: (a.name ?? 'Clip').replace(/\.[A-Za-z0-9]{1,5}$/, '').slice(0, 120) }; d.clips.push(c); last = c.id; } });
    this.sel = last;
  }

  /** Cut the selected clip (or the one under the playhead) in two at the playhead. */
  split(): boolean {
    const hit = this.at(this.t);
    if (!hit) return false;
    const c = this.clips[hit.i], cut = round(hit.local);
    if (cut - c.start < MIN_CLIP || c.end - cut < MIN_CLIP) { this.error = 'Move the playhead inside a clip, at least 0.1 s from its ends, to split it.'; return false; }
    this.error = '';
    const second: Clip = { ...clone(c), id: uidc(), start: cut };
    this.change((d) => { const i = d.clips.findIndex((x) => x.id === c.id); d.clips[i].end = cut; d.clips.splice(i + 1, 0, second); });
    this.sel = second.id;
    return true;
  }

  removeClip(id: string) {
    const i = this.clips.findIndex((c) => c.id === id);
    if (i < 0) return;
    this.change((d) => { d.clips.splice(i, 1); });
    this.sel = this.clips[Math.min(i, this.clips.length - 1)]?.id ?? null;
    this.t = Math.min(this.t, this.total);
  }
  duplicate(id: string) {
    const i = this.clips.findIndex((c) => c.id === id);
    if (i < 0) return;
    const copy = { ...clone(this.clips[i]), id: uidc() };
    this.change((d) => { d.clips.splice(i + 1, 0, copy); });
    this.sel = copy.id;
  }
  move(id: string, to: number) {
    const i = this.clips.findIndex((c) => c.id === id);
    to = Math.max(0, Math.min(this.clips.length - 1, to));
    if (i < 0 || i === to) return;
    this.change((d) => { const [c] = d.clips.splice(i, 1); d.clips.splice(to, 0, c); });
  }

  patch(id: string, p: Partial<Clip>, key = '') {
    const apply = (d: Doc) => { const c = d.clips.find((x) => x.id === id); if (c) Object.assign(c, p); };
    key ? this.edit(`${id}:${key}`, apply) : this.change(apply);
  }
  /** Set the part of the source file a clip uses, kept inside the file and at least MIN_CLIP long. */
  trim(id: string, start: number | null, end: number | null, key = 'trim') {
    const c = this.clips.find((x) => x.id === id);
    if (!c) return;
    const max = this.assetLen(c.asset);
    let s = start ?? c.start, e = end ?? c.end;
    s = Math.max(0, Math.min(s, e - MIN_CLIP)); e = Math.min(isFinite(max) ? max : e, Math.max(e, s + MIN_CLIP));
    if (start != null && e - s < MIN_CLIP) s = e - MIN_CLIP;
    this.patch(id, { start: round(s), end: round(e) }, key);
  }
  rotate(id: string, by: 90 | -90) { const c = this.clips.find((x) => x.id === id); if (c) this.patch(id, { rotate: ((((c.rotate + by) % 360) + 360) % 360) as Clip['rotate'], crop: null }); }
  cropTo(id: string, ratio: number | null) { const c = this.clips.find((x) => x.id === id), d = c ? this.dim(c.asset) : null; if (c && d) this.patch(id, { crop: centredCrop(d, c.rotate, ratio) }); }
  setCanvas(p: Partial<{ aspect: Aspect; fit: Fit; fps: number | null }>) { this.change((d) => { Object.assign(d.canvas, p); }); }
  setVolume(v: number) { this.edit('master', (d) => { d.volume = Math.max(0, Math.min(2, v)); }); }
  rename(title: string) { if (this.project) { this.project.title = title.slice(0, 120); this.touch(); } }

  // ---- saving -----------------------------------------------------------------------------------------------------------
  private touch() { this.saveState = 'dirty'; if (this.timer) clearTimeout(this.timer); this.timer = setTimeout(() => this.save(), 900); }
  flush() { if (this.timer) { clearTimeout(this.timer); this.timer = null; } if (this.saveState === 'dirty') return this.save(); }

  async save(): Promise<boolean> {
    const p = this.project;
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
      if (this.again && this.saveState === 'dirty') { this.again = false; return this.save(); }
      this.again = false;
    }
    return this.saveState === 'saved';
  }

  /** After a conflict: take the server's version (losing this tab's edits) or overwrite it with this tab's. */
  async resolve(keepMine: boolean) {
    const p = this.project;
    if (!p) return;
    try {
      const theirs: Project = await get(`/api/editor/projects/${p.id}`);
      if (keepMine) { p.version = theirs.version; this.saveState = 'dirty'; await this.save(); }
      else { this.project = theirs; this.past = []; this.future = []; this.counts(); this.saveState = 'saved'; this.fixSel(); await this.need(theirs.doc.clips.map((c) => c.asset)); }
    } catch (e) { this.error = errText(e); }
  }
}
