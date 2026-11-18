// The Generation History of one screen: pages of the person's real jobs, newest first, with the running ones refreshed while the screen is open.
// Jobs are owned by the server; this object only reads them. Leaving the screen stops the polling and nothing else: the jobs keep running.
import { api, get, post, qs } from '$lib/api';
import { errText } from '$lib/chat/thread.svelte';
import { ACTIVE, type HistoryRow } from './types';

export type HistoryFilter = 'all' | 'image' | 'video';
const PAGE = 15;

export class History {
  items = $state<HistoryRow[]>([]);
  next = $state<string | null>(null);
  loading = $state(false);
  loadingMore = $state(false);
  loaded = $state(false);
  error = $state('');
  filter = $state<HistoryFilter>('all');
  private timer: ReturnType<typeof setTimeout> | null = null;
  private stopped = false;
  private gen = 0;
  /** called with a job when it has just finished, so a screen can react (show the result) */
  onfinish?: (r: HistoryRow) => void;

  get active() { return this.items.filter(ACTIVE); }

  private url(cursor?: string | null) {
    return `/api/history${qs({ limit: PAGE, kind: this.filter === 'all' ? undefined : this.filter, cursor: cursor ?? undefined })}`;
  }

  /** Load the first page again (opening the screen, changing the filter, after starting a job). Rows already shown stay until the new page arrives. */
  async load() {
    const g = ++this.gen;
    this.loading = true; this.error = '';
    try {
      const r = await get(this.url());
      if (g !== this.gen) return;
      this.items = this.merge(r.items, this.items.length ? this.items : []);
      this.next = r.next;
      this.loaded = true;
    } catch (e) { if (g === this.gen) this.error = errText(e); }
    finally { if (g === this.gen) this.loading = false; }
    this.schedule();
  }

  /** Older jobs, appended below. A job already shown is never added twice. */
  async more() {
    if (!this.next || this.loadingMore) return;
    const g = this.gen;
    this.loadingMore = true; this.error = '';
    try {
      const r = await get(this.url(this.next));
      if (g !== this.gen) return;
      const have = new Set(this.items.map((i) => i.id));
      this.items = [...this.items, ...r.items.filter((i: HistoryRow) => !have.has(i.id))];
      this.next = r.next;
    } catch (e) { this.error = errText(e); }
    finally { this.loadingMore = false; }
  }

  setFilter(f: HistoryFilter) { if (f === this.filter) return; this.filter = f; this.items = []; this.next = null; this.loaded = false; this.load(); }

  /** Put a row in at the right place (or replace it). Used the moment a job is started, before the next page poll sees it. */
  upsert(r: HistoryRow) {
    const i = this.items.findIndex((x) => x.id === r.id);
    if (i >= 0) { this.items[i] = r; return; }
    if (this.filter !== 'all' && r.kind !== this.filter) return;
    this.items = [r, ...this.items].sort((a, b) => b.created_at - a.created_at);
    this.schedule();
  }

  /** Fetch one job (a job just started somewhere on this screen). */
  async track(id: string) {
    try { this.upsert(await get(`/api/history/${id}`)); } catch { /* the next page load shows it */ }
  }

  async cancel(id: string) {
    try { await post(`/api/media/jobs/${id}/cancel`, {}); await this.track(id); } catch (e) { this.error = errText(e); }
  }

  /** Remove a finished job (and its stored results) after the person confirms; the server refuses while it is running. */
  async remove(id: string) {
    try { await api('DELETE', `/api/media/jobs/${id}`); this.items = this.items.filter((i) => i.id !== id); }
    catch (e) { this.error = errText(e); }
  }

  private merge(fresh: HistoryRow[], old: HistoryRow[]) {
    // the first page replaces what is shown at the top; older rows already loaded below it are kept, so a refresh never collapses a long list
    const ids = new Set(fresh.map((r) => r.id));
    const oldest = fresh.length ? fresh[fresh.length - 1].created_at : Infinity;
    return [...fresh, ...old.filter((r) => !ids.has(r.id) && r.created_at < oldest)];
  }

  private schedule() {
    if (this.timer || this.stopped || !this.active.length) return;
    this.timer = setTimeout(async () => { this.timer = null; await this.poll(); this.schedule(); }, 3000);
  }

  private async poll() {
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
    for (const r of this.active.slice(0, 6)) {
      try {
        const fresh: HistoryRow = await get(`/api/history/${r.id}`);
        const was = r.status;
        this.upsert(fresh);
        if (ACTIVE({ status: was }) && !ACTIVE(fresh)) this.onfinish?.(fresh);
      } catch { /* try again on the next tick */ }
    }
  }

  start() { this.stopped = false; this.schedule(); }
  stop() { this.stopped = true; if (this.timer) clearTimeout(this.timer); this.timer = null; }
}
