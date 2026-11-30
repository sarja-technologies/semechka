import { test } from 'node:test';
import { readFileSync } from 'node:fs';
import assert from 'node:assert/strict';
import { STATE_WORDS, STATE_LOOK, stateLook, stateWord } from './status.ts';
import { look } from './format.ts';
import { statusWord } from './sidebar.ts';

test('working, waiting, needs approval, done, partly done, stopped and failed all read differently', () => {
  const words = ['running', 'waiting_children', 'waiting_approval', 'succeeded', 'partial_success', 'cancelled', 'failed'].map(stateWord);
  assert.deepEqual(words, ['Running', 'Waiting for its agents', 'Needs approval', 'Done', 'Partly done', 'Stopped', 'Failed']);
  assert.equal(new Set(words).size, words.length);
});

test('an unknown state shows its own name, and no state shows a guess', () => {
  assert.equal(stateWord('some_new_state'), 'some new state');
  assert.equal(stateWord(undefined), 'Unknown');
});

test('every place shows the same words: the look, the sidebar and the table agree for every state', () => {
  for (const s of Object.keys(STATE_WORDS)) {
    assert.equal(look(s).label, STATE_WORDS[s], s);
    assert.equal(look(s).label, stateWord(s), s);
    assert.equal(statusWord(s), STATE_WORDS[s], s);
  }
  assert.equal(look('no_such_state').label, 'no such state');
  assert.equal(look('').label, 'Unknown');
});

test('the words that the browser specs and the doing line rely on are unchanged', () => {
  assert.equal(stateWord('waiting_children'), 'Waiting for its agents');
  assert.equal(stateWord('running'), 'Running');
  assert.equal(stateWord('cancelled'), 'Stopped');
});

// every status the server can send (journal.py sets and the run, agent, task and call states it writes)
const SERVER = ['running', 'planning', 'planned', 'wrapping_up', 'queued', 'pending', 'ready', 'requested', 'approved', 'retry_wait',
  'waiting_approval', 'awaiting_approval', 'waiting_children', 'waiting_input', 'paused', 'interrupted', 'cancelling',
  'succeeded', 'partial_success', 'failed', 'denied', 'blocked', 'skipped', 'cancelled'];
const tones = (t: string) => SERVER.filter((s) => stateLook(s).tone === t).sort();

test('every status the server can send has a colour meaning and a shape', () => {
  for (const s of SERVER) {
    assert.ok(STATE_LOOK[s], `no colour meaning for ${s}`);
    assert.ok(['run', 'warn', 'ok', 'bad', 'idle'].includes(stateLook(s).tone), s);
    assert.ok(stateLook(s).icon, `no shape for ${s}`);
  }
  assert.deepEqual(stateLook('no_such_state'), { tone: 'idle', icon: 'ring' });   // unknown: neutral
});

test('blue is only for a state that really is working', () => {
  assert.deepEqual(tones('run'), ['approved', 'planning', 'running', 'wrapping_up']);
});

test('amber is for the person to act, or partly done; never green', () => {
  assert.deepEqual(tones('warn'), ['awaiting_approval', 'blocked', 'partial_success', 'planned', 'waiting_approval', 'waiting_input']);
  assert.notEqual(stateLook('partial_success').tone, 'ok');
});

test('green is only done; red is only a failure; stopped, refused, waiting for agents and paused are neutral', () => {
  assert.deepEqual(tones('ok'), ['succeeded']);
  assert.deepEqual(tones('bad'), ['failed']);
  for (const s of ['cancelled', 'cancelling', 'denied', 'waiting_children', 'paused', 'queued']) assert.equal(stateLook(s).tone, 'idle', s);
});

// The icon names the shapes use: the CSS shapes, and names that Icon.svelte really draws.
const ICON_FILE = readFileSync(new URL('../components/Icon.svelte', import.meta.url), 'utf8');
const ICON_NAMES = new Set([...ICON_FILE.matchAll(/([A-Za-z][A-Za-z0-9]*): '[MmLlHhVvCcSsZz]/g)].map((m) => m[1]));
const CSS_SHAPES = new Set(['dot', 'ring', 'half']);

test('every icon name a status uses is drawn by Icon.svelte (a missing one leaves an empty space)', () => {
  for (const [status, { icon }] of Object.entries(STATE_LOOK)) {
    if (CSS_SHAPES.has(icon)) continue;
    assert.ok(ICON_NAMES.has(icon), `${status} uses icon "${icon}", which Icon.svelte does not draw`);
  }
  assert.ok(ICON_NAMES.size > 40, `found ${ICON_NAMES.size} icon names`);
});

test('no two statuses people can see with different words share an icon', () => {
  const wordsByIcon = new Map<string, Set<string>>();
  for (const status of Object.keys(STATE_LOOK)) {
    const { icon } = STATE_LOOK[status];
    if (!wordsByIcon.has(icon)) wordsByIcon.set(icon, new Set());
    wordsByIcon.get(icon)!.add(stateWord(status));
  }
  for (const [icon, words] of wordsByIcon) assert.equal(words.size, 1, `${icon} is shared by ${[...words].join(', ')}`);
});

test('the default ring is for an unknown status only: no known status uses it', () => {
  for (const [status, { icon }] of Object.entries(STATE_LOOK)) assert.notEqual(icon, 'ring', status);
  assert.equal(stateLook('some_new_state').icon, 'ring');
});
