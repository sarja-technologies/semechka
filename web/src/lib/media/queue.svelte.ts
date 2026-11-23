// Shared reactive media generation queue store backed by Semechka's persistent server-side queue (/api/media/queue).
// Used by Experiments Video Queue (Phase 2) and designed for direct reuse in Video Studio (Phase 3, with projectId).
import { api, get, post, qs } from '$lib/api';
import { errText } from '$lib/chat/thread.svelte';

export type DisplayStatus = 'pending' | 'generating' | 'enhancing' | 'interpolating' | 'completed' | 'failed' | 'cancelled';

export type QueueJob = {
  id: string;
  kind: 'image' | 'video';
  status: 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';
  display_status: DisplayStatus;
  model_id: string;
  model: string | null;
  prompt: string;
  params: Record<string, any>;
  applied?: Record<string, any> | null;
  progress: number | null;
  progress_text: string;
  queue_position: number | null;
  queue_order: number | null;
  dispatched: boolean;
  project_id?: string | null;
  origin?: string | null;
  origin_client?: string | null;
  batch_id?: string | null;
  retry_of?: string | null;
  can_cancel: boolean;
  can_retry: boolean;
  can_reorder: boolean;
  elapsed_s: number;
  error: string | null;
  save: boolean;
  created_at: number;
  started_at?: number | null;
  finished_at?: number | null;
  assets: any[];
  stage?: string | null;
};

export type QueueCounts = {
  active: number;
  pending: number;
  completed: number;
  failed: number;
  cancelled: number;
};

export class MediaQueue {
  kind: 'image' | 'video' | undefined;
  projectId: string | undefined;
  active = $state<QueueJob[]>([]);
  pending = $state<QueueJob[]>([]);
  finished = $state<QueueJob[]>([]);
  counts = $state<QueueCounts>({ active: 0, pending: 0, completed: 0, failed: 0, cancelled: 0 });
  concurrency = $state(1);
  maxQueued = $state(20);
  loading = $state(false);
  loaded = $state(false);
  error = $state('');
  busyIds = $state<Record<string, boolean>>({});
  oncomplete?: (j: QueueJob) => void;

  private timer: ReturnType<typeof setTimeout> | null = null;
  private stopped = false;
  private gen = 0;
  private knownActive = new Set<string>();

  constructor(opts: { kind?: 'image' | 'video'; projectId?: string } = {}) {
    this.kind = opts.kind;
    this.projectId = opts.projectId;
  }

  get hasLive(): boolean {
    return this.active.length > 0 || this.pending.length > 0;
  }

  get all(): QueueJob[] {
    return [...this.active, ...this.pending, ...this.finished];
  }

  private url() {
    return `/api/media/queue${qs({ kind: this.kind, project_id: this.projectId, limit: 50 })}`;
  }

  async load(silent = false): Promise<void> {
    const g = ++this.gen;
    if (!silent && !this.loaded) this.loading = true;
    try {
      const r: any = await get(this.url());
      if (g !== this.gen) return;
      const prevActive = new Set(this.knownActive);
      const nextActive: QueueJob[] = Array.isArray(r.active) ? r.active : [];
      const nextPending: QueueJob[] = Array.isArray(r.pending) ? r.pending : [];
      const nextFinished: QueueJob[] = Array.isArray(r.finished) ? r.finished : [];
      this.active = nextActive;
      this.pending = nextPending;
      this.finished = nextFinished;
      this.counts = r.counts ?? {
        active: nextActive.length,
        pending: nextPending.length,
        completed: nextFinished.filter((x) => x.status === 'completed').length,
        failed: nextFinished.filter((x) => x.status === 'failed').length,
        cancelled: nextFinished.filter((x) => x.status === 'cancelled').length
      };
      if (typeof r.concurrency === 'number') this.concurrency = r.concurrency;
      if (typeof r.max_queued === 'number') this.maxQueued = r.max_queued;
      this.error = '';
      this.loaded = true;

      this.knownActive = new Set([...nextActive, ...nextPending].map((j) => j.id));
      if (prevActive.size > 0 && this.oncomplete) {
        for (const j of nextFinished) {
          if (prevActive.has(j.id)) this.oncomplete(j);
        }
      }
    } catch (e) {
      if (g === this.gen && !silent) this.error = errText(e);
    } finally {
      if (g === this.gen) this.loading = false;
    }
    this.schedule();
  }

  async enqueue(body: Record<string, unknown>): Promise<QueueJob> {
    const created: QueueJob = await post('/api/media/jobs', {
      ...body,
      ...(this.projectId ? { project_id: this.projectId } : {}),
      enqueue: true
    });
    await this.load(true);
    return created;
  }

  async cancel(id: string): Promise<void> {
    this.busyIds = { ...this.busyIds, [id]: true };
    try {
      await post(`/api/media/jobs/${id}/cancel`, {});
      await this.load(true);
    } catch (e) {
      this.error = errText(e);
    } finally {
      const next = { ...this.busyIds };
      delete next[id];
      this.busyIds = next;
    }
  }

  async retry(id: string): Promise<QueueJob | null> {
    this.busyIds = { ...this.busyIds, [id]: true };
    try {
      const created: QueueJob = await post(`/api/media/jobs/${id}/retry`, {});
      await this.load(true);
      return created;
    } catch (e) {
      this.error = errText(e);
      return null;
    } finally {
      const next = { ...this.busyIds };
      delete next[id];
      this.busyIds = next;
    }
  }

  async reorder(jobIds: string[]): Promise<void> {
    if (jobIds.length < 2) return;
    // Optimistically reorder local pending list for instant feedback, then persist atomically on server.
    const byId = new Map(this.pending.map((j) => [j.id, j]));
    const nextPending = jobIds.map((id) => byId.get(id)).filter(Boolean) as QueueJob[];
    if (nextPending.length === this.pending.length) {
      this.pending = nextPending.map((j, idx) => ({ ...j, queue_position: idx + 1 }));
    }
    try {
      await post('/api/media/jobs/reorder', { job_ids: jobIds });
      await this.load(true);
    } catch (e) {
      this.error = errText(e);
      await this.load(true);
    }
  }

  async move(id: string, delta: -1 | 1): Promise<void> {
    const idx = this.pending.findIndex((j) => j.id === id);
    if (idx < 0) return;
    const to = idx + delta;
    if (to < 0 || to >= this.pending.length) return;
    const ids = this.pending.map((j) => j.id);
    [ids[idx], ids[to]] = [ids[to], ids[idx]];
    await this.reorder(ids);
  }

  async remove(id: string): Promise<void> {
    this.busyIds = { ...this.busyIds, [id]: true };
    try {
      await api('DELETE', `/api/media/jobs/${id}`);
      this.finished = this.finished.filter((j) => j.id !== id);
      await this.load(true);
    } catch (e) {
      this.error = errText(e);
    } finally {
      const next = { ...this.busyIds };
      delete next[id];
      this.busyIds = next;
    }
  }

  private schedule(): void {
    if (this.stopped) return;
    if (this.timer) clearTimeout(this.timer);
    const delay = this.hasLive ? 1500 : 8000;
    this.timer = setTimeout(async () => {
      this.timer = null;
      if (this.stopped) return;
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') {
        this.schedule();
        return;
      }
      await this.load(true);
    }, delay);
  }

  start(): void {
    this.stopped = false;
    this.load();
  }

  stop(): void {
    this.stopped = true;
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
  }
}
