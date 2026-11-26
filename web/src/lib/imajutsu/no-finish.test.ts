import assert from 'node:assert/strict';
import { test } from 'node:test';
import { defaultSpec, normalizeSpec } from './spec.ts';

test('a picture made from words starts on the model\'s own size: no quality tier, no 2K, nothing scaled afterwards', () => {
  for (const m of ['generate', 'advanced', 'edit', 'inpaint', 'outpaint', 'iphone_photo', 'upscale']) assert.ok(!('finish' in defaultSpec(m)));
  assert.deepEqual(defaultSpec('generate').size, { native: null, output: null });
  assert.deepEqual(defaultSpec('generate').aspect, { id: '16:9', w: 16, h: 9 });
});

test('a project saved with an older Quality / 2K choice still opens, and the choice is dropped', () => {
  const s: any = normalizeSpec({ mode: 'generate', finish: { quality: '768p', aspect: '4:3', enhance_2k: true } } as any);
  assert.ok(!('finish' in s));
  assert.deepEqual(s.size, { native: null, output: null });
});
