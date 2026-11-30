import { test } from 'node:test';
import assert from 'node:assert/strict';
import { agentRowOpen, chatRowOpen, type ListedRun } from './sidebarOpen.ts';

const runs: ListedRun[] = [
  { conversation_id: 'c1', agents: [{ id: 'a1' }, { id: 'a2' }] },
  { conversation_id: 'c2', agents: [{ id: 'a3' }] },
  { conversation_id: 'c3' },
];

test('no agent open: the open conversation is the only row that looks open', () => {
  assert.equal(agentRowOpen(runs, 'c1', null), false);
  assert.equal(chatRowOpen('c1', runs, 'c1', null), true);
  assert.equal(chatRowOpen('c2', runs, 'c1', null), false);
});

test('an agent listed under the open conversation: its row is open and the chat row is not', () => {
  assert.equal(agentRowOpen(runs, 'c1', 'a2'), true);
  assert.equal(chatRowOpen('c1', runs, 'c1', 'a2'), false);
});

test('an agent of another conversation does not open a row here', () => {
  assert.equal(agentRowOpen(runs, 'c1', 'a3'), false);
  assert.equal(chatRowOpen('c1', runs, 'c1', 'a3'), true);
});

test('an agent that is no longer running (not listed) leaves the chat row open, so one row still looks open', () => {
  assert.equal(agentRowOpen(runs, 'c3', 'a1'), false);
  assert.equal(chatRowOpen('c3', runs, 'c3', 'a1'), true);
});

test('no open conversation: no row looks open', () => {
  assert.equal(chatRowOpen('c1', runs, null, null), false);
  assert.equal(agentRowOpen(runs, null, 'a1'), false);
});
