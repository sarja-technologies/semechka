import assert from 'node:assert/strict';
import { test } from 'node:test';
import { defaultSpec, normalizeSpec } from './spec.ts';

test('a picture made from words starts on 1080p, 16:9; the modes that follow a picture have no quality choice', () => {
  assert.deepEqual(defaultSpec('generate').finish, { quality: '1080p', aspect: '16:9', enhance_2k: false });
  assert.deepEqual(defaultSpec('generate').aspect, { id: '16:9', w: 16, h: 9 });
  for (const m of ['edit', 'inpaint', 'outpaint', 'iphone_photo', 'upscale']) assert.equal(defaultSpec(m).finish, null);
});

test('a project saved before the choice existed keeps the older controls; a saved choice is read back', () => {
  assert.equal(normalizeSpec({ mode: 'generate' } as any).finish, null);
  assert.deepEqual(normalizeSpec({ mode: 'generate', finish: { quality: '768p', aspect: '4:3', enhance_2k: true } } as any).finish, { quality: '768p', aspect: '4:3', enhance_2k: true });
  assert.equal(normalizeSpec({ mode: 'generate', finish: { quality: '', aspect: '' } } as any).finish, null);
});
