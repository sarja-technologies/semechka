import { test } from 'node:test';
import assert from 'node:assert/strict';
import { speedText, speedWords } from './speed.ts';

test('a real speed reads as N tok/s, one decimal at most', () => {
  assert.equal(speedText(27.5), '27.5 tok/s');
  assert.equal(speedText(33.333), '33.3 tok/s');
  assert.equal(speedText(41), '41 tok/s');
});

test('nothing is shown when there is no real speed', () => {
  for (const v of [undefined, null, 0, -3, NaN, Infinity, '27', true]) assert.equal(speedText(v), '', String(v));
  assert.equal(speedText(0.04), '', 'too slow to show: no 0 tok/s');
});

test('a screen reader hears the words in full, and nothing without a real speed', () => {
  assert.equal(speedWords(70), '70 tokens per second');
  assert.equal(speedWords(27.5), '27.5 tokens per second');
  assert.equal(speedWords(0), '');
  assert.equal(speedWords(null), '');
});
