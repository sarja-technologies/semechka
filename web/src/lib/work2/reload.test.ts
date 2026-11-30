// Unit tests of the list's reload timing, with a fake clock (node --test, no browser).
import test from 'node:test';
import assert from 'node:assert/strict';
import { createReloader } from './reload.ts';

function fakeClock() {
  let t = 0, id = 0;
  const timers = new Map<number, { at: number; fn: () => void }>();
  return {
    clock: {
      now: () => t,
      setTimeout: (fn: () => void, ms: number) => { const h = ++id; timers.set(h, { at: t + ms, fn }); return h; },
      clearTimeout: (h: unknown) => { timers.delete(h as number); }
    },
    /** moves time on, running every timer that falls due, in order */
    advance(ms: number) {
      const end = t + ms;
      for (;;) {
        let next: [number, { at: number; fn: () => void }] | undefined;
        for (const e of timers) if (e[1].at <= end && (!next || e[1].at < next[1].at)) next = e;
        if (!next) break;
        t = next[1].at; timers.delete(next[0]); next[1].fn();

      }
      t = end;
    },
    get now() { return t; },
    get waiting() { return timers.size; }
  };
}


const flush = () => new Promise<void>((r) => setImmediate(r));

test('a change loads at once; changes during the wait are one more load after the gap', async () => {
  const fc = fakeClock(); const starts: number[] = [];
  const r = createReloader(async () => { starts.push(fc.now); }, { clock: fc.clock });
  r.changed(); await flush();
  assert.deepEqual(starts, [0]);
  for (let i = 0; i < 4; i++) { fc.advance(200); r.changed(); }   // a busy second: four changes at t = 200..800
  await flush();
  assert.deepEqual(starts, [0]);                                  // still inside the 3 s gap
  fc.advance(2199); await flush();
  assert.deepEqual(starts, [0]);
  fc.advance(1); await flush();
  assert.deepEqual(starts, [0, 3000]);                            // exactly one more, at the gap
  fc.advance(10_000); await flush();
  assert.deepEqual(starts, [0, 3000]);                            // nothing changed since: no reload
});

test('never two reloads at once: a change during a reload waits for it to finish', async () => {
  const fc = fakeClock(); let active = 0, most = 0; const finish: (() => void)[] = [];
  const r = createReloader(() => new Promise<void>((res) => { active++; most = Math.max(most, active); finish.push(() => { active--; res(); }); }), { clock: fc.clock });
  r.changed(); await flush();
  r.changed(); fc.advance(5000); await flush();
  assert.equal(finish.length, 1);                                 // the second is held while the first runs
  finish[0](); await flush();
  fc.advance(0); await flush();
  assert.equal(finish.length, 2);
  assert.equal(most, 1);
});

test('no reload while the list cannot run; resume loads once what changed meanwhile', async () => {
  const fc = fakeClock(); let open = false; let loads = 0;
  const r = createReloader(async () => { loads++; }, { clock: fc.clock, canRun: () => open });
  r.changed(); r.changed(); fc.advance(10_000); await flush();
  assert.equal(loads, 0);
  open = true; r.resume(); await flush();
  assert.equal(loads, 1);
  fc.advance(10_000); await flush();
  assert.equal(loads, 1);
});

test('the gap holds across a list that closes and opens again, through the stored start time', async () => {
  const fc = fakeClock(); const starts: number[] = []; let stored = -Infinity;
  const first = createReloader(async () => {}, { clock: fc.clock, stamp: (t) => { stored = t; } });
  first.changed(); await flush(); first.cancel();
  fc.advance(1000);
  const second = createReloader(async () => { starts.push(fc.now); }, { clock: fc.clock, last: stored });
  second.changed(); await flush();
  assert.deepEqual(starts, []);
  fc.advance(2000); await flush();
  assert.deepEqual(starts, [3000]);
});

test('cancel drops a waiting reload, and a late reply is stale', async () => {
  const fc = fakeClock(); let late: (() => void) | null = null; const seen: boolean[] = []; let loads = 0;
  const r = createReloader((current) => new Promise<void>((res) => { loads++; late = () => { seen.push(current()); res(); }; }), { clock: fc.clock });
  r.changed(); await flush();
  r.changed();                                                    // a reload is waiting
  r.cancel();
  fc.advance(10_000); await flush();
  assert.equal(loads, 1);                                         // the waiting one never ran
  late!(); await flush();
  assert.deepEqual(seen, [false]);                                // the reply came after the cancel
  r.resume(); fc.advance(10_000); await flush();
  assert.equal(loads, 1);                                         // nothing is pending after a cancel
});

test('a failed reload does not stop later ones', async () => {
  const fc = fakeClock(); let n = 0;
  const r = createReloader(async () => { n++; if (n === 1) throw new Error('down'); }, { clock: fc.clock });
  r.changed(); await flush();
  r.changed(); fc.advance(3000); await flush();
  assert.equal(n, 2);
});
