// Unit tests of which errors are worth a retry (node --test, no browser).
import test from 'node:test';
import assert from 'node:assert/strict';
import { isTemporary } from './errors.ts';

test('no connection, a busy or failing server: worth trying again', () => {
  assert.equal(isTemporary({ status: 0, message: 'Cannot reach the server.' }), true);
  assert.equal(isTemporary({ status: 503 }), true);
  assert.equal(isTemporary({ status: 500 }), true);
  assert.equal(isTemporary({ status: 429 }), true);
  assert.equal(isTemporary({ status: 408 }), true);
});

test('a missing project, one that is not the person\'s, or a profile not open here: not temporary', () => {
  assert.equal(isTemporary({ status: 404 }), false);
  assert.equal(isTemporary({ status: 403 }), false);
  assert.equal(isTemporary(new Error('This project belongs to a profile you do not have open here.')), false);
  assert.equal(isTemporary(null), false);
  assert.equal(isTemporary(undefined), false);
});
