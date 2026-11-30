// Throttled reloads for a list that follows a run's changes (files, mostly). At most one reload starts every `gap` ms; a change
// during a reload waits for it to finish, then one more reload runs after the last change, so the list ends up right. Nothing
// reloads while `canRun` is false (the list is closed, a full view is open, or the page is hidden); the change is kept and
// `resume()` runs it. `cancel()` drops a waiting reload and makes a late reply count as stale (`current()` is false).
// Plain TypeScript with an injectable clock, so the timing is tested with a fake clock (reload.test.ts).

export type Clock = { now(): number; setTimeout(fn: () => void, ms: number): unknown; clearTimeout(h: unknown): void };
export const realClock: Clock = {
  now: () => Date.now(),
  setTimeout: (fn, ms) => setTimeout(fn, ms),
  clearTimeout: (h) => clearTimeout(h as ReturnType<typeof setTimeout>)
};

export type Reloader = { changed(): void; resume(): void; cancel(): void };
export type ReloaderOptions = {
  /** the least time between two reloads starting (ms) */
  gap?: number;
  clock?: Clock;
  /** false while nothing should reload (the list is hidden, or the page is) */
  canRun?: () => boolean;
  /** when the last reload started (ms, from `clock.now()`): keeps the gap across a list that closes and opens again */
  last?: number;
  /** called with the start time of each reload */
  stamp?: (t: number) => void;
};

export function createReloader(load: (current: () => boolean) => Promise<unknown>, o: ReloaderOptions = {}): Reloader {
  const gap = o.gap ?? 3000, clock = o.clock ?? realClock, canRun = o.canRun ?? (() => true);
  let dirty = false, running = false, timer: unknown = null, last = o.last ?? -Infinity, gen = 0;

  function schedule() {
    if (!dirty || running || timer !== null || !canRun()) return;
    const wait = Math.max(0, last + gap - clock.now());
    if (wait === 0) { start(); return; }
    timer = clock.setTimeout(() => { timer = null; start(); }, wait);
  }
  function start() {
    if (!dirty || running || !canRun()) return;
    dirty = false; running = true;
    last = clock.now(); o.stamp?.(last);
    const g = gen;
    const done = () => { if (g !== gen) return; running = false; schedule(); };
    Promise.resolve().then(() => load(() => g === gen)).then(done, done);
  }

  return {
    changed() { dirty = true; schedule(); },
    resume() { schedule(); },
    cancel() {
      gen++; dirty = false; running = false;
      if (timer !== null) { clock.clearTimeout(timer); timer = null; }
    }
  };
}
