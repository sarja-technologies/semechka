// 3D Studio state for one open screen: the Spark's status, the person's jobs (newest first) and the job being looked at. Jobs belong to the server: leaving the
// screen stops the polling and nothing else, the jobs keep running. A job that is not finished is re-read every few seconds; a finished one is read once.
import { errText } from '$lib/chat/thread.svelte';
import * as api from './api';
import { ACTIVE, type Job, type Status } from './types';

const PAGE = 20;

export class Studio3D {
  status = $state<Status | null>(null);
  statusError = $state('');
  jobs = $state<Job[]>([]);
  next = $state<number | null>(null);
  loaded = $state(false);
  loading = $state(false);
  error = $state('');
  serviceDown = $state(false);
  scope = $state<'mine' | 'all'>('mine');
  selectedId = $state<string | null>(null);
  detail = $state<Job | null>(null);
  detailError = $state('');
  private timer: ReturnType<typeof setTimeout> | null = null;
  private stopped = true;
  private gen = 0;
  private statusAt = 0;

  get active() { return this.jobs.filter(ACTIVE); }
  get selected(): Job | null { return this.detail && this.detail.id === this.selectedId ? this.detail : null; }

  start() { this.stopped = false; this.loadStatus(); this.loadJobs(); this.schedule(); }
  stop() { this.stopped = true; if (this.timer) clearTimeout(this.timer); this.timer = null; }

  async loadStatus() {
    this.statusAt = Date.now();
    try { this.status = await api.status(); this.statusError = ''; } catch (e) { this.statusError = errText(e); }
  }

  async loadJobs() {
    const g = ++this.gen;
    this.loading = true; this.error = '';
    try {
      const r = await api.listJobs({ scope: this.scope, limit: PAGE });
      if (g !== this.gen) return;
      this.jobs = r.items; this.next = r.next; this.serviceDown = r.service_down; this.loaded = true;
      this.syncDetail();
    } catch (e) { if (g === this.gen) this.error = errText(e); }
    finally { if (g === this.gen) this.loading = false; }
  }

  async more() {
    if (this.next == null) return;
    try {
      const r = await api.listJobs({ scope: this.scope, limit: PAGE, before: this.next });
      const have = new Set(this.jobs.map((j) => j.id));
      this.jobs = [...this.jobs, ...r.items.filter((j) => !have.has(j.id))];
      this.next = r.next;
    } catch (e) { this.error = errText(e); }
  }

  setScope(s: 'mine' | 'all') { if (s === this.scope) return; this.scope = s; this.jobs = []; this.loaded = false; this.loadJobs(); }

  /** The list row of the selected job moves the detail along without another request; the detail itself is read when selected and while it is active. */
  private syncDetail() {
    if (!this.detail) return;
    const row = this.jobs.find((j) => j.id === this.detail!.id);
    if (row) this.detail = { ...this.detail, status: row.status, stage: row.stage, progress: row.progress, wait_reason: row.wait_reason, error: row.error, finished_at: row.finished_at, service_down: row.service_down };
  }

  async select(id: string | null) {
    this.selectedId = id; this.detailError = '';
    if (!id) { this.detail = null; return; }
    const row = this.jobs.find((j) => j.id === id);
    if (row && this.detail?.id !== id) this.detail = { ...row, result: null };
    await this.refreshDetail(id);
  }

  async refreshDetail(id = this.selectedId) {
    if (!id) return;
    try {
      const d = await api.getJob(id);
      if (this.selectedId !== id) return;
      this.detail = d; this.detailError = '';
      const i = this.jobs.findIndex((j) => j.id === id);
      if (i >= 0) this.jobs[i] = { ...this.jobs[i], status: d.status, stage: d.stage, progress: d.progress, wait_reason: d.wait_reason, error: d.error, finished_at: d.finished_at, summary: d.summary, has_analysis: d.has_analysis, service_down: d.service_down };
    } catch (e: any) {
      if (this.selectedId === id) { this.detailError = errText(e); if (e?.status === 404) { this.detail = null; this.selectedId = null; } }
    }
  }

  async begin(body: Record<string, unknown>): Promise<Job> {
    const j = await api.startJob(body);
    this.jobs = [j, ...this.jobs.filter((x) => x.id !== j.id)];
    await this.select(j.id);
    this.loadStatus();
    return j;
  }

  /** Put a job that was started elsewhere (a photo reconstruction) into the list and look at it. */
  async adopt(j: Job) { this.jobs = [j, ...this.jobs.filter((x) => x.id !== j.id)]; await this.select(j.id); this.loadStatus(); }

  async cancel(id: string) {
    try {
      const j = await api.cancelJob(id);
      const i = this.jobs.findIndex((x) => x.id === id);
      if (i >= 0) this.jobs[i] = { ...this.jobs[i], ...j, result: undefined };
      if (this.selectedId === id) this.detail = j;
      this.loadStatus();
    } catch (e) { this.error = errText(e); }
  }

  async remove(id: string) {
    try {
      await api.removeJob(id);
      this.jobs = this.jobs.filter((j) => j.id !== id);
      if (this.selectedId === id) await this.select(null);
    } catch (e) { this.error = errText(e); }
  }

  private schedule() {
    if (this.stopped) return;
    if (this.timer) clearTimeout(this.timer);
    const busy = this.active.length > 0 || (this.detail && ACTIVE(this.detail));
    this.timer = setTimeout(async () => {
      if (this.stopped) return;
      if (document.visibilityState !== 'hidden') {
        if (busy) { await this.loadJobs(); if (this.detail && (ACTIVE(this.detail) || (this.detail.status === 'succeeded' && !this.detail.result))) await this.refreshDetail(); }
        if (Date.now() - this.statusAt > 10000) await this.loadStatus();
      }
      this.schedule();
    }, busy ? 3000 : 10000);
  }
}
