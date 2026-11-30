import { test } from 'node:test';
import assert from 'node:assert/strict';
import { CUT, findAnswer, resultView, type CallLike, type StepLike } from './agentResult.ts';

const A = 'wag_lead';
const fin = (result: unknown, status = 'succeeded', step_n: number | null = 3, agent_id = A): CallLike =>
  ({ tool: 'finish', status, step_n, agent_id, args: { result } });
const say = (n: number, text: string, tps: number | null = null): StepLike => ({ n, text, tps });

/** journal.py clip() at 6fc1a33: the first n-120 characters, then the note. */
function clip(text: string, n: number): string {
  if (text.length <= n) return text;
  const head = Math.max(0, n - 120);
  return `${text.slice(0, head)}\n[... ${text.length - head} characters cut ...]`;
}

test('the answer is the full result of the last successful finish call, with the speed of its reply', () => {
  const long = 'Heat pumps grew 18%. '.repeat(80);
  const a = findAnswer(A, [fin('Earlier draft', 'succeeded', 2), fin(long, 'succeeded', 3)], [say(2, 'draft'), say(3, 'Wrote it.', 27.5)]);
  assert.deepEqual(a, { text: long, n: 3, tps: 27.5, source: 'finish', shortened: false });
});

test('a failed or denied finish call, and another agent\'s, never count', () => {
  assert.equal(findAnswer(A, [fin('Nope', 'failed'), fin('No', 'denied')], []), null);
  assert.equal(findAnswer(A, [fin('Other agent', 'succeeded', 3, 'wag_other')], []), null);
  const a = findAnswer(A, [fin('Failed one', 'failed', 4), fin('Real', 'succeeded', 2)], [say(2, 'Real', 9)]);
  assert.equal(a?.text, 'Real');
  assert.equal(a?.tps, 9);
});

test('with no finish call, the last saved words are the answer; an empty finish result is not one', () => {
  assert.deepEqual(findAnswer(A, [fin('   ')], [say(1, 'First'), say(2, 'Last words', 12)]),
    { text: 'Last words', n: 2, tps: 12, source: 'message', shortened: false });
  assert.equal(findAnswer(A, [], [say(1, '  ')]), null);
});

test('a short result and a result that differs only by a longer one are not hidden', () => {
  const short = findAnswer(A, [fin('Done')], []);
  assert.equal(resultView(short, 'Done with errors', true).summary, 'Done with errors');
  assert.equal(resultView(short, 'Done', true).summary, null);
  assert.equal(resultView(short, 'Done.', true).summary, 'Done.');
});

test('a cut copy of the same answer is shown once, and a different text is never hidden', () => {
  const full = 'Intro line.\n\n' + 'x'.repeat(900);
  const a = findAnswer(A, [fin(full)], []);
  const saved = clip(full, 590);
  assert.ok(CUT.test(saved));
  assert.deepEqual(resultView(a, saved, true), { answer: a, summary: null, note: '' });
  const other = clip('A different result, longer than the cut limit. '.repeat(20), 590);
  const v = resultView(a, other, true);
  assert.equal(v.summary, other);
  assert.equal(v.note, 'shortened');
});

test('a cut inside a code block or a long link is still recognised exactly', () => {
  const full = '```ts\n' + 'const v = 1;\n'.repeat(80) + '```\n\nSee https://example.test/' + 'p'.repeat(300);
  const a = findAnswer(A, [fin(full)], []);
  assert.deepEqual(resultView(a, clip(full, 590), true).summary, null);
});

test('a result that only looks like a cut copy (wrong count) is shown, not hidden', () => {
  const full = 'word '.repeat(300);
  const a = findAnswer(A, [fin(full)], []);
  const wrong = full.slice(0, 470) + '\n[... 999 characters cut ...]';
  assert.equal(resultView(a, wrong, true).summary, wrong);
});

test('a result that contains the note text itself is compared as text, not cut', () => {
  const full = 'Notes:\n[... 4 characters cut ...]\nend';
  const a = findAnswer(A, [fin(full)], []);
  assert.equal(resultView(a, full, true).summary, null);
  const v = resultView(findAnswer(A, [fin('Short answer')], []), full, true);
  assert.equal(v.summary, full);
  assert.equal(v.note, '');
});

test('no answer: the saved Result says it is shortened only once the words have loaded', () => {
  const cut = clip('y'.repeat(2000), 590);
  assert.deepEqual(resultView(null, cut, false), { answer: null, summary: null, note: '' });
  assert.deepEqual(resultView(null, cut, true), { answer: null, summary: cut, note: 'only-shortened' });
  assert.deepEqual(resultView(null, 'Complete short result', true), { answer: null, summary: 'Complete short result', note: '' });
  assert.deepEqual(resultView(null, '', true), { answer: null, summary: null, note: '' });
});
