import { test } from 'node:test';
import assert from 'node:assert/strict';
import { previewPromptOverrides } from './promptOverride.ts';
import { classifyVideoRoute, defaultVideoRole } from './videoAttachments.ts';

test('promptOverride parses explicit duration, FPS, aspect ratio, and resolution cleanly', () => {
  const a = previewPromptOverrides('A cinematic car commercial, 5 seconds, 24 FPS');
  assert.deepEqual(a.errors, []);
  assert.deepEqual(a.overrides, { seconds: 5, output_fps: 24 });

  const b = previewPromptOverrides('Create a 12-second launch video, 60 FPS, vertical 9:16');
  assert.deepEqual(b.errors, []);
  assert.deepEqual(b.overrides, { seconds: 12, output_fps: 60, aspect: '9:16' });

  const c = previewPromptOverrides('Create a 30-second commercial at 60 FPS', { minSeconds: 4, maxSeconds: 15, modelMax: 15, modelName: 'MiniMax H3' });
  assert.equal(c.errors.length, 1);
  assert.match(c.errors[0], /30s/);
  assert.equal(c.overrides.seconds, undefined);
});

test('videoAttachments classifies all H3 modes and rejects incompatible combinations', () => {
  assert.equal(classifyVideoRoute([]).mode, 't2v');
  assert.equal(classifyVideoRoute([{ kind: 'image', role: 'first_frame' }]).mode, 'i2v_first');
  assert.equal(classifyVideoRoute([{ kind: 'image', role: 'last_frame' }]).mode, 'i2v_last');
  assert.equal(classifyVideoRoute([{ kind: 'image', role: 'first_frame' }, { kind: 'image', role: 'last_frame' }]).mode, 'flf2v');
  assert.equal(classifyVideoRoute([{ kind: 'image', role: 'subject' }]).mode, 'r2v_image');
  assert.equal(classifyVideoRoute([{ kind: 'video', role: 'motion' }]).mode, 'r2v_video');
  assert.equal(classifyVideoRoute([{ kind: 'image', role: 'subject' }, { kind: 'audio', role: 'audio' }]).mode, 'omni_ref');
  assert.match(classifyVideoRoute([{ kind: 'image', role: 'first_frame' }, { kind: 'image', role: 'subject' }]).problem, /cannot be mixed/i);

  // Intelligent defaults: never assumes second image is another first frame
  assert.equal(defaultVideoRole('image', []), 'first_frame');
  assert.equal(defaultVideoRole('image', [{ kind: 'image', role: 'first_frame' }]), 'subject');
  assert.equal(defaultVideoRole('video', []), 'motion');
  assert.equal(defaultVideoRole('audio', []), 'audio');
});
