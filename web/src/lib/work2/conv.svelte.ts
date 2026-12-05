// One open Work conversation: its messages, the runs they started (each folded from its event stream), the live connection,
// and every action a person can take on it. Only what the server confirmed is shown as sent; until then a message is pending.
import { ApiError } from '../api';
import * as W from './client';
import { apply, emptyRun, isDone, seed, type RunFold } from './fold';
import { follow, type Conn } from './sse';
import { loadActive, upsertConversation, w2 } from './store.svelte';
import type { CancelMode, Conversation, Delivery, Message, WorkEvent } from './types';

export type Pending = { client_msg_id: string; text: string; kind: Delivery; state: 'sending' | 'failed'; error?: string; files: number };
const cmid = () => (globalThis.crypto?.randomUUID?.() ?? `c${Date.now().toString(36)}${Math.random().toString(36).slice(2)}`);

export class ConvView {
  cid = $state<string | null>(null);
  conv = $state<Conversation | null>(null);
  messages = $state<Message[]>([]);
  phase = $state<'idle' | 'loading' | 'ready' | 'missing' | 'error'>('idle');
  error = $state('');
  /** folded runs by id; replaced as a whole on every batch (immutable, see fold.ts) */
  runs = $state.raw<Record<string, RunFold>>({});
  /** the run being followed live */
  current = $state<string | null>(null);
  conn = $state<Conn>('off');
  pending = $state<Pending[]>([]);
  actionError = $state('');

  private stops = new Map<string, () => void>();
  private txs = new Map<string, Promise<{ steps: any[] }>>();
  private bufs = new Map<string, WorkEvent[]>();
  private raf = 0;
  private epoch = 0;

  /** The run currently followed while it has not reached a terminal state. */
  get live(): RunFold | null { const f = this.current ? this.runs[this.current] : null; return f && !isDone(f) ? f : null; }
  /** True while an execution is actively running or waiting (excluding post-Stop cancelling teardown so composer returns control). */
  get busy() { const f = this.live; return !!f && f.run.status !== 'cancelling'; }
  /** True while a stop request is still draining on the backend (Stopping vs Stopped). */
  get cancelling() { const f = this.live; return !!f && f.run.status === 'cancelling'; }
  get cancelMode(): CancelMode | null { return (this.live?.run.cancel_mode as CancelMode | undefined) ?? null; }

  async open(cid: string) {
    this.close();
    const mine = ++this.epoch;
    this.cid = cid; this.phase = 'loading'; this.error = ''; this.conv = null; this.messages = []; this.runs = {}; this.current = null; this.pending = []; this.actionError = '';
    try {
      const [c, m] = await Promise.all([W.conversation(cid), W.messages(cid)]);
      if (mine !== this.epoch) return;
      this.conv = c; this.messages = m; this.phase = 'ready';
      w2.title = c.title;
      const latest = c.last_run_id ?? [...m].reverse().find((x) => x.run_id)?.run_id ?? null;
      if (latest) await this.loadRun(latest, true);
    } catch (e) {
      if (mine !== this.epoch) return;
      if (e instanceof ApiError && e.status === 404) { this.phase = 'missing'; return; }
      this.phase = 'error'; this.error = W.errMsg(e);
    }
  }

  /** A run's snapshot (agents, counters, plan). With `live`, also follow its events (a finished run is replayed once, then closed). */
  async loadRun(rid: string, live = false) {
    const mine = this.epoch;
    if (!this.runs[rid]) this.runs = { ...this.runs, [rid]: emptyRun(rid) };
    try {
      const r = await W.run(rid);
      if (mine !== this.epoch) return;
      this.runs = { ...this.runs, [rid]: seed(this.runs[rid] ?? emptyRun(rid), r) };
    } catch (e) {
      if (mine !== this.epoch) return;
      if (!(e instanceof ApiError && e.status === 404)) this.actionError = W.errMsg(e);
      return;
    }
    if (live) { this.current = rid; this.follow(rid); }
  }

  /** Replay a finished run's events (to show its steps); idempotent. */
  replay(rid: string) { if (!this.stops.has(rid)) this.follow(rid); }

  private follow(rid: string) {
    this.stops.get(rid)?.();
    const f = this.runs[rid] ?? emptyRun(rid);
    const stop = follow(W.runEventsUrl(rid), (e) => this.queue(rid, e), {
      since: f.lastId,
      query: { focus: '*' },   // every agent's live words: each one can be watched without a new connection
      onState: (s) => { if (rid === this.current) this.conn = s; },
      onGiveUp: (e) => { if (rid === this.current) this.actionError = e.status === 404 ? 'This run no longer exists.' : e.message; },
      done: () => { const x = this.runs[rid]; return !!x && isDone(x); }
    });
    this.stops.set(rid, stop);
  }

  private queue(rid: string, e: WorkEvent) {
    const b = this.bufs.get(rid) ?? []; b.push(e); this.bufs.set(rid, b);
    if (this.raf) return;
    const flush = () => {
      this.raf = 0;
      let next = this.runs, changed = false;
      const finished: string[] = [];
      for (const [id, evs] of this.bufs) {
        if (!evs.length) continue;
        const before = next[id] ?? emptyRun(id);
        const after = apply(before, evs);
        if (after !== before) {
          next = { ...next, [id]: after }; changed = true;
          if (!isDone(before) && isDone(after)) finished.push(id);
        }
      }
      this.bufs.clear();
      if (changed) this.runs = next;
      for (const id of finished) void this.finished(id);
    };
    this.raf = typeof requestAnimationFrame === 'function' ? requestAnimationFrame(flush) : (setTimeout(flush, 30) as unknown as number);
  }

  /** A run ended: the saved answer replaces the live one, the badge updates, and a follow-up run (queued messages) is picked up. */
  private async finished(rid: string) {
    const cid = this.cid, mine = this.epoch;
    if (!cid) return;
    void loadActive();
    // trailing events (the mirrored answer, last artifacts) arrive right after the terminal status; then the stream is not needed
    setTimeout(() => { if (mine === this.epoch) { this.stops.get(rid)?.(); this.stops.delete(rid); } }, 5000);
    // a queued message becomes the next run once the server has started it, which may take a moment: look a few times
    for (let i = 0; i < 6; i++) {
      try {
        const [c, m] = await Promise.all([W.conversation(cid), W.messages(cid)]);
        if (mine !== this.epoch) return;
        this.conv = c; this.messages = m; upsertConversation(c);
        if (c.last_run_id && c.last_run_id !== rid && !this.runs[c.last_run_id]) { await this.loadRun(c.last_run_id, true); void loadActive(); return; }
        if (!m.some((x) => x.role === 'user' && !x.run_id)) return;
      } catch { return; /* the live view already shows the outcome */ }
      await new Promise((r) => setTimeout(r, 500 * (i + 1)));
      if (mine !== this.epoch || this.current !== rid) return;
    }
  }

  /** The reasoning of one model step. Step events only say a step had reasoning (has_reasoning); the text is in the agent's
   *  transcript, read once per agent and read again when it does not have the step yet (a running agent). */
  async reasoning(rid: string, aid: string, n: number | undefined): Promise<string> {
    const key = `${rid}:${aid}`;
    const pick = (steps: any[]) => String(steps.find((x) => x?.n === n && x?.reasoning)?.reasoning ?? '');
    const have = this.txs.get(key);
    if (have) { try { const got = pick((await have).steps ?? []); if (got) return got; } catch { /* read it again below */ } }
    const p = W.transcript(rid, aid);
    this.txs.set(key, p);
    try { return pick((await p).steps ?? []); } catch (e) { this.txs.delete(key); throw e; }
  }

  close() {
    this.epoch++;
    this.txs.clear();
    for (const s of this.stops.values()) s();
    this.stops.clear(); this.bufs.clear(); this.conn = 'off';
    if (this.raf && typeof cancelAnimationFrame === 'function') cancelAnimationFrame(this.raf);
    this.raf = 0;
  }

  /** Send a message. Without a running run it starts one; while one runs, `kind` says how it reaches the lead. `files` are
   *  uploaded first (they become attachments of this message). Returns false when nothing was sent. */
  async send(
    text: string,
    kind: Delivery = 'message',
    files: { file?: File; to: 'conversation' | 'knowledge' | 'artifact'; libraryAsset?: { id: string; name?: string; title?: string }; title?: string }[] = []
  ): Promise<boolean> {
    const cid = this.cid;
    const names = files.map((f) => f.file?.name || f.title || f.libraryAsset?.title || f.libraryAsset?.name || 'attachment');
    const bodyText = text.trim() || (files.length ? `Attached: ${names.join(', ')}` : '');
    if (!cid || !bodyText) return false;
    const p: Pending = { client_msg_id: cmid(), text: bodyText, kind: this.busy ? kind : 'message', state: 'sending', files: files.length };
    this.pending = [...this.pending, p];
    this.actionError = '';
    try {
      const attachments = [];
      for (const f of files) {
        if (f.libraryAsset) {
          attachments.push({ source_id: f.libraryAsset.id, title: f.libraryAsset.title || f.libraryAsset.name || 'Library item' });
        } else if (f.file) {
          attachments.push(await this.attach(f.file, f.to === 'artifact' ? 'conversation' : f.to));
        }
      }
      const r = await W.sendMessage(cid, { text: p.text, kind: p.kind, client_msg_id: p.client_msg_id, ...(attachments.length ? { attachments } : {}) });
      const m = await W.messages(cid).catch(() => null);
      if (cid !== this.cid) return true;
      if (m) this.messages = m;
      this.pending = this.pending.filter((x) => x.client_msg_id !== p.client_msg_id);
      if (r.delivered === 'new_run' && r.run_id) { await this.loadRun(r.run_id, true); void loadActive(); }
      if (this.conv) { this.conv = { ...this.conv, last_active_at: Date.now() / 1000, ...(r.delivered === 'new_run' ? { last_run_id: r.run_id } : {}) }; upsertConversation(this.conv); }
      return true;
    } catch (e) {
      this.pending = this.pending.map((x) => (x.client_msg_id === p.client_msg_id ? { ...x, state: 'failed', error: W.errMsg(e) } : x));
      return false;
    }
  }
  dismiss(client_msg_id: string) { this.pending = this.pending.filter((x) => x.client_msg_id !== client_msg_id); }

  /** A file goes into the conversation's workspace (uploads/) or into the knowledge of the project (or of the profile when
   *  the conversation has no project); the message refers to it. */
  private async attach(file: File, to: 'conversation' | 'knowledge') {
    const c = this.conv!;
    if (to === 'knowledge') {
      const k = await W.addKnowledgeFile(c.project_id ? { project: c.project_id } : { profile: c.profile_id }, file);
      return { source_id: k.id, title: k.title || file.name };
    }
    const path = `uploads/${file.name}`;
    try {
      await W.wsUpload(c.project_id ? { project: c.project_id } : { conversation: c.id }, path, file);
      return { workspace_path: path, title: file.name };
    } catch (e) {
      // Fallback for non-persistent execution hosts (e.g. sandbox only): store as conversation artifact/knowledge source
      if (e instanceof ApiError && (e.status === 503 || e.code === 'exec_unavailable' || e.code === 'refused')) {
        const fd = new FormData();
        fd.append('file', file, file.name);
        fd.append('title', file.name);
        const a = await W.uploadArtifact(c.id, fd);
        return { artifact_id: a.id, title: a.title || file.name };
      }
      throw e;
    }
  }

  private async act(fn: () => Promise<unknown>) {
    this.actionError = '';
    try { await fn(); return true; } catch (e) { this.actionError = W.errMsg(e); return false; }
  }
  stop(mode: CancelMode = 'normal') { const r = this.current; return r ? this.act(() => W.cancelRun(r, mode)) : Promise.resolve(false); }
  pause() { const r = this.current; return r ? this.act(() => W.pauseRun(r)) : Promise.resolve(false); }
  resume() { const r = this.current; return r ? this.act(() => W.resumeRun(r)) : Promise.resolve(false); }
  approvePlan(rid: string) { return this.act(() => W.approvePlan(rid)); }
  revisePlan(rid: string, tasks: unknown[]) { return this.act(() => W.revisePlan(rid, tasks)); }
  cancelAgent(aid: string, mode?: CancelMode) { return this.act(() => W.cancelAgent(aid, mode)); }
  /** A decision someone else (another tab) already made answers 409: the stream says how it ended, so that is not an error. */
  async decide(tcid: string, d: 'approve' | 'deny', note?: string) {
    this.actionError = '';
    try { await W.decide(tcid, d, note); return true; }
    catch (e) { if (e instanceof ApiError && e.status === 409) return true; this.actionError = W.errMsg(e); return false; }
  }

  async update(b: Parameters<typeof W.updateConversation>[1]) {
    if (!this.cid) return false;
    return this.act(async () => { const c = await W.updateConversation(this.cid!, b); this.conv = { ...this.conv, ...c }; upsertConversation(this.conv!); if (b.title) w2.title = c.title; });
  }
}
