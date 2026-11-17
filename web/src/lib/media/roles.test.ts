// Which attachment plays which part in the ordinary chat: pictures beyond what a model takes are kept and marked "not used", never dropped or blocking.
import test from 'node:test';
import assert from 'node:assert/strict';
import { autoAssign, currentOperation, evaluate, plainSlots, profileSlots } from './roles.ts';
import { portraitSizes } from './preset.ts';

const pics = (n: number) => Array.from({ length: n }, (_, i) => ({ key: `k${i + 1}`, kind: 'image' as const, name: `pic${i + 1}.png`, role: null as string | null, roleAuto: true }));

test('an editing model that takes 4 pictures: the first is the picture to change, the next three are references', () => {
  const slots = plainSlots('image', { needSource: false, canUseSource: true, vision: true, refs: 4, alias: 'FLUX' });
  assert.deepEqual(slots.map((s) => [s.input, s.max]), [['source', 1], ['ref', 3]]);
  const items = pics(3);
  autoAssign(items, slots);
  assert.deepEqual(items.map((i) => i.role), ['source', 'ref', 'ref']);
  const v = evaluate(items, slots, null);
  assert.deepEqual(Object.values(v.state), ['used', 'used', 'used']);
  assert.equal(v.problems.length, 0);
});

test('more pictures than the model takes: the extras are marked not used with the reason, and nothing blocks', () => {
  const slots = plainSlots('image', { needSource: false, canUseSource: true, vision: true, refs: 3, alias: 'Qwen Edit' });
  const items = pics(5);
  autoAssign(items, slots);
  const v = evaluate(items, slots, null);
  assert.deepEqual(items.map((i) => v.state[i.key]), ['used', 'used', 'used', 'unused', 'unused']);
  assert.match(v.why.k4, /Qwen Edit takes 3 pictures in all/);
  assert.equal(v.problems.length, 0);
  assert.match(v.notes.join(' '), /2 pictures are not used/);
});

test('a model that restyles from one picture takes exactly one; the second is not used and says why', () => {
  const slots = plainSlots('image', { needSource: false, canUseSource: true, vision: true, refs: 0, alias: 'Z' });
  assert.deepEqual(slots.map((s) => s.input), ['source']);
  const items = pics(2);
  autoAssign(items, slots);
  const v = evaluate(items, slots, null);
  assert.deepEqual(items.map((i) => v.state[i.key]), ['used', 'unused']);
  assert.match(v.why.k2, /Z takes one picture/);
});

test('a model that cannot use pictures: all are not used with the given reason', () => {
  const slots = plainSlots('image', { needSource: false, canUseSource: false, vision: true, refs: 0 });
  assert.deepEqual(slots, []);
  const items = pics(2);
  const v = evaluate(items, slots, null, { noSlot: { image: 'X makes pictures from words only.' } });
  assert.deepEqual(items.map((i) => v.state[i.key]), ['unused', 'unused']);
  assert.equal(v.why.k1, 'X makes pictures from words only.');
});

test('a chat model that cannot see pictures takes none; one that can reads up to ten and flags the eleventh', () => {
  assert.deepEqual(plainSlots('text', { needSource: false, canUseSource: false, vision: false }), []);
  const slots = plainSlots('text', { needSource: false, canUseSource: false, vision: true, alias: 'Qwen' });
  const items = pics(11);
  autoAssign(items, slots);
  const v = evaluate(items, slots, null);
  assert.equal(items.filter((i) => v.state[i.key] === 'used').length, 10);
  assert.equal(v.state.k11, 'unused');
});

test('a model that needs a source picture blocks only until one is attached', () => {
  const slots = plainSlots('image', { needSource: true, canUseSource: true, vision: true, refs: 3 });
  assert.equal(slots[0].min, 1);
  assert.equal(evaluate([], slots, null).problems.length, 1);
  const items = pics(1);
  autoAssign(items, slots);
  assert.equal(evaluate(items, slots, null).problems.length, 0);
});

test('portrait sizes: 720x1280 where valid, a larger 9:16 only when it fits the model and really is larger', () => {
  assert.deepEqual(portraitSizes({ min_side: 256, max_side: 2048, multiple: 16 }).map((s) => [s.w, s.h]), [[720, 1280], [1008, 1792]]);
  assert.deepEqual(portraitSizes({ min_side: 256, max_side: 2048, multiple: 8 }).map((s) => [s.w, s.h]), [[720, 1280], [1080, 1920]]);
  // a model limited to 1024 on a side cannot do 720x1280: its largest 9:16 is offered, labelled as such
  const small = portraitSizes({ min_side: 256, max_side: 1024, multiple: 8 });
  assert.equal(small.length, 1); assert.equal(small[0].h, 1024); assert.match(small[0].note, /largest/);
  for (const s of portraitSizes({ multiple: 16 })) assert.equal(s.w * 16, s.h * 9);
});

// ---- MiniMax H3 reference-to-video: up to nine pictures, named Image 1 ... Image 9 -------------------------------------------------------
test('H3 reference mode: every picture is a numbered reference, up to nine, and the tenth is a visible problem (never dropped)', () => {
  const slots = plainSlots('video', { needSource: false, canUseSource: true, vision: true, refs: 9, alias: 'MiniMax H3', refMode: true });
  assert.deepEqual(slots.map((s) => [s.input, s.max, s.numbered]), [['ref', 9, 'Image']]);
  const nine = pics(9);
  autoAssign(nine, slots);
  assert.ok(nine.every((i) => i.role === 'ref'));
  assert.equal(evaluate(nine, slots, null).problems.length, 0);
  const ten = pics(10);
  autoAssign(ten, slots);
  const v = evaluate(ten, slots, null);
  assert.equal(v.problems.length, 1);
  assert.match(v.problems[0], /Only 9 reference pictures can be used: 10 are attached\. Remove one/);
});

test('H3 first-frame mode is unchanged: one picture, the second is kept as not used', () => {
  const slots = plainSlots('video', { needSource: false, canUseSource: true, vision: true, refs: 9, alias: 'MiniMax H3' });
  assert.deepEqual(slots.map((s) => [s.input, s.max]), [['source', 1]]);
  const items = pics(2);
  autoAssign(items, slots);
  assert.equal(evaluate(items, slots, null).state.k2, 'unused');          // as before: the second is kept, marked not used
});

test('the reference profile takes the engine\'s nine, not the 64 it merely accepts', () => {
  const prof = { id: 'openjutsu-reference-video', operations: ['reference_video'], reference_policy: { reference_video: { min: 1, active_max: 9 } },
    inputs_schema: { refs: { type: 'file', kind: 'image', multi: true, required: true, max_files: 64, label: 'Reference pictures', operations: ['reference_video'] } } };
  const op = currentOperation(prof, {});
  assert.equal(op, 'reference_video');
  const [refs] = profileSlots(prof, op);
  assert.deepEqual([refs.min, refs.max, refs.numbered], [1, 9, 'Image']);
  const old = { ...prof, reference_policy: undefined };            // an older engine without the policy: still nine, never 64
  assert.equal(profileSlots(old, 'reference_video')[0].max, 9);
  const items = pics(10);
  autoAssign(items, [refs]);
  assert.match(evaluate(items, [refs], op).problems[0], /Only 9 reference pictures can be used for reference video: 10 are attached/);
});
