// Unit tests of the orchestrator's waiting line (node --test, no browser).
import test from 'node:test';
import assert from 'node:assert/strict';
import { overseeText } from './doing.ts';

test('the orchestrator names the agents it waits for, and says so when there are none', () => {
  assert.equal(overseeText([]), 'Waiting for its agents to finish');
  assert.equal(overseeText(['Write the page']), 'Running Write the page, waiting for it to finish');
  assert.equal(overseeText(['Write the page', 'Check the numbers']), 'Running Write the page and Check the numbers, waiting for them to finish');
  assert.equal(overseeText(['A', 'B', 'C']), 'Running A, B and C, waiting for them to finish');
});

test('with more than three agents it names the first two and counts the rest', () => {
  assert.equal(overseeText(['A', 'B', 'C', 'D']), 'Running A and B and 2 more, waiting for them to finish');
  assert.equal(overseeText(['A', 'B', 'C', 'D', 'E', 'F']), 'Running A and B and 4 more, waiting for them to finish');
});
