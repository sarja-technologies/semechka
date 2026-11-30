import { test } from 'node:test';
import assert from 'node:assert/strict';
import { copyText } from './clipboard.ts';

/** A fake document: a body, a selection with one range, an active element, and a recorded execCommand. */
function fakeDoc(opts: { exec?: boolean | 'throw'; rangeCount?: number } = {}) {
  const log: string[] = [];
  let attached: any[] = [];
  const focusLog: string[] = [];
  const active = { focus: (o?: object) => focusLog.push(JSON.stringify(o ?? null)) };
  let ranges: any[] = Array.from({ length: opts.rangeCount ?? 1 }, (_, i) => ({ id: `r${i}`, cloneRange() { return this; } }));
  const selection = {
    get rangeCount() { return ranges.length; },
    getRangeAt: (i: number) => ranges[i],
    removeAllRanges: () => { log.push('removeAllRanges'); ranges = []; },
    addRange: (r: any) => { log.push(`addRange:${r.id}`); ranges.push(r); },
  };
  const box: any = { value: '', style: {}, setAttribute() {}, focus() { log.push('box.focus'); }, select() { log.push('box.select'); },
    setSelectionRange(a: number, b: number) { log.push(`setSelectionRange:${a}-${b}`); }, remove() { attached = attached.filter((x) => x !== box); log.push('box.remove'); } };
  const doc: any = {
    body: { appendChild(el: any) { attached.push(el); log.push('append'); return el; } },
    createElement(tag: string) { log.push(`create:${tag}`); return box; },
    getSelection: () => selection,
    activeElement: active,
    execCommand(cmd: string) {
      log.push(`exec:${cmd}`);
      if (opts.exec === 'throw') throw new Error('not allowed');
      return opts.exec !== false;
    },
  };
  return { doc, box, log, focusLog, attached: () => attached };
}

test('uses navigator.clipboard when it is there', async () => {
  const written: string[] = [];
  const res = await copyText('Hello **world**', { clipboard: { writeText: async (t) => { written.push(t); } }, doc: null });
  assert.equal(res, 'copied');
  assert.deepEqual(written, ['Hello **world**']);
});

test('falls back to a text box when navigator.clipboard is missing (plain http)', async () => {
  const f = fakeDoc();
  const res = await copyText('plain http text', { clipboard: null, doc: f.doc });
  assert.equal(res, 'copied');
  assert.ok(f.log.includes('exec:copy'));
  assert.equal(f.box.value, 'plain http text');
  assert.ok(f.log.includes('box.remove'), 'the text box is removed again');
  assert.equal(f.attached().length, 0, 'nothing is left on the page');
});

test('puts the focus and the selection back after the fallback', async () => {
  const f = fakeDoc({ rangeCount: 2 });
  await copyText('x', { clipboard: undefined, doc: f.doc });
  assert.ok(f.log.includes('removeAllRanges'));
  assert.ok(f.log.includes('addRange:r0') && f.log.includes('addRange:r1'), 'both ranges come back');
  assert.equal(f.focusLog.length, 1, 'the element that had focus is focused again');
});

test('a refused clipboard write falls back to the text box', async () => {
  const f = fakeDoc();
  const res = await copyText('refused first', { clipboard: { writeText: async () => { throw new Error('NotAllowedError'); } }, doc: f.doc });
  assert.equal(res, 'copied');
  assert.ok(f.log.includes('exec:copy'));
});

test('both ways failing reports failed, and does not throw', async () => {
  const f = fakeDoc({ exec: false });
  const res = await copyText('nope', { clipboard: { writeText: async () => { throw new Error('denied'); } }, doc: f.doc });
  assert.equal(res, 'failed');
  assert.equal(f.attached().length, 0);
});

test('an execCommand that throws reports failed and still restores the page', async () => {
  const f = fakeDoc({ exec: 'throw' });
  const res = await copyText('boom', { clipboard: null, doc: f.doc });
  assert.equal(res, 'failed');
  assert.ok(f.log.includes('box.remove'));
  assert.ok(f.log.includes('addRange:r0'));
});

test('no document and no clipboard: failed, never a claim of success', async () => {
  assert.equal(await copyText('anything', { clipboard: null, doc: null }), 'failed');
});

test('empty text is never copied', async () => {
  let called = false;
  const res = await copyText('', { clipboard: { writeText: async () => { called = true; } }, doc: null });
  assert.equal(res, 'failed');
  assert.equal(called, false);
});
