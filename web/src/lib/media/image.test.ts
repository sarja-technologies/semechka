import test from 'node:test';
import assert from 'node:assert/strict';
import { emptyChoice, FOREIGN, hasSettings, imageParams, shapesOf, startSize, withoutForeign, type ImageOptions } from './image.ts';

const sizes = (over: Partial<ImageOptions['sizes']> = {}): ImageOptions['sizes'] => ({
  policy: 'range', default: { w: 1024, h: 1024 }, free: { lo: 512, hi: 2048, multiple: 16, max_pixels: null }, follows_source: false,
  sizes: [
    { w: 1024, h: 1024, ratio: '1:1', name: 'Square', tier: 'standard' }, { w: 1184, h: 880, ratio: '4:3', name: 'Landscape', tier: 'standard' },
    { w: 1344, h: 768, ratio: '16:9', name: 'Wide', tier: 'standard' }, { w: 1440, h: 1440, ratio: '1:1', name: 'Square', tier: 'large' }],
  ...over });
const none = { negative_prompt: false, seed: true, steps: null, guidance: null, speed: false, schedulers: [] };
const opts = (c: Partial<ImageOptions['controls']> = {}, s = sizes()): ImageOptions => ({ sizes: s, controls: { ...none, ...c } });

test('a picture request carries the size and seed and nothing from video or post-processing', () => {
  const p = imageParams({ ...emptyChoice(), size: '1344x768', seed: '7' }, opts());
  assert.deepEqual(p, { width: 1344, height: 768, seed: 7 });
  for (const k of FOREIGN) assert.ok(!(k in p));
});

test('settings the model does not publish are never sent, even when the form still holds a value', () => {
  const p = imageParams({ ...emptyChoice(), size: '1024x1024', negative: 'blurry', steps: '30', guidance: '4', scheduler: 'euler', speed: 'fast' }, opts());
  assert.deepEqual(p, { width: 1024, height: 1024 });
});

test('published settings are sent; steps need the edit permission and are fixed in Fast', () => {
  const o = opts({ negative_prompt: true, steps: [1, 100], guidance: [1, 10], speed: true, schedulers: ['euler'] });
  const c = { ...emptyChoice(), size: '1024x1024', negative: ' noisy ', steps: '40', guidance: '4', scheduler: 'euler', speed: 'quality' as const };
  assert.deepEqual(imageParams(c, o, { editParams: true }), { width: 1024, height: 1024, negative_prompt: 'noisy', speed: 'quality', steps: 40, guidance: 4, scheduler: 'euler' });
  assert.ok(!('steps' in imageParams(c, o, { editParams: false })));
  assert.ok(!('steps' in imageParams({ ...c, speed: 'fast' }, o, { editParams: true })));
});

test('a model that follows the picture it is given is never sent a size', () => {
  const o = opts({}, sizes({ policy: 'source', follows_source: true, sizes: [], default: null }));
  assert.deepEqual(imageParams({ ...emptyChoice(), size: '1024x1024' }, o), {});
  assert.equal(startSize(o.sizes), '');
});

test('the start size is the model default when it is offered, else the first offered', () => {
  assert.equal(startSize(sizes()), '1024x1024');
  assert.equal(startSize(sizes({ default: { w: 999, h: 999 } })), '1024x1024');
});

test('shapes group the sizes by ratio in the order offered', () => {
  assert.deepEqual(shapesOf(sizes()).map((s) => [s.ratio, s.sizes.length]), [['1:1', 2], ['4:3', 1], ['16:9', 1]]);
});

test('withoutForeign strips video and post-processing fields', () => {
  assert.deepEqual(withoutForeign({ width: 512, quality: '1080p', enhance_2k: true, seconds: 5, fps: 24 }), { width: 512 });
});

test('seed is always a setting, steps only with the permission', () => {
  assert.ok(hasSettings(opts(), false));
  assert.ok(hasSettings(opts({ steps: [1, 10] }), true));
});
