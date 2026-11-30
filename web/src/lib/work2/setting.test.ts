// Unit tests of the words for the model, reasoning and permissions (node --test, no browser).
import test from 'node:test';
import assert from 'node:assert/strict';
import * as S from './setting.ts';

const name = (m: { id: string; label: string }) => (m.id === 'm_a' ? 'Qwen A, Long' : m.label);
const choice = (over = {}) => ({ model: { id: 'm_a', label: 'qwen-a' }, from: 'profile', unusable: null,
  reasoning: { value: null, from: null, levels: ['on', 'off'], default: null }, ...over }) as any;
const res = (setting = choice(), inherited = choice()) => ({ id: null, label: null, setting, inherited }) as any;
const level = (v: string) => ({ on: 'Reasoning on', off: 'Reasoning off', high: 'High reasoning' })[v] ?? v;
const modeName = (m: string) => ({ ask: 'Ask', auto: 'Auto, asks when risky', full: 'Skip permissions' })[m] ?? m;

test('while loading, or when unknown, the model chip never shows a guessed name', () => {
  assert.equal(S.modelChipText('loading', null, name), 'Finding the model…');
  assert.equal(S.modelChipText('failed', null, name), 'The model is not known');
  assert.equal(S.modelChipText('ready', null, name), 'The model is not known');
});

test('a ready answer with no model says that no model is available', () => {
  assert.equal(S.modelChipText('ready', res(choice({ model: null, from: 'automatic' })), name), 'No model is available to you');
});

test('the model chip shows the real model name, also when the choice is inherited', () => {
  assert.equal(S.modelChipText('ready', res(), name), 'Qwen A, Long');
  assert.equal(S.modelChipText('ready', res(choice({ model: { id: 'm_b', label: 'qwen-b' } })), name), 'qwen-b');
});

test('an unusable saved choice shows the automatic pick it falls back to', () => {
  const r = res(choice({ model: { id: 'm_b', label: 'auto-b' }, from: 'automatic', unusable: { from: 'project', id: 'm_x' } }));
  assert.equal(S.modelChipText('ready', r, name), 'auto-b');
  assert.match(S.unusableNote(r.setting), /project is not available for Work/);
});

test('reasoning: a chosen level, else the model own setting, named with the measured default when there is one', () => {
  assert.equal(S.reasoningChipText('high', null, level), 'High reasoning');
  assert.equal(S.reasoningChipText(null, null, level), "Model's own setting");
  assert.equal(S.reasoningChipText(null, 'on', level), "Model's own setting: Reasoning on");
  assert.equal(S.reasoningChipText(null, 'off', level), "Model's own setting: Reasoning off");
  assert.equal(S.reasoningChipText('off', 'on', level), 'Reasoning off', 'a chosen level always wins over the default');
});

test('the give-back lines name the real value and its origin', () => {
  assert.equal(S.inheritedModelLine(choice(), name), 'Qwen A, Long (from the profile)');
  assert.equal(S.inheritedModelLine(choice({ from: 'automatic', model: { id: 'm_b', label: 'auto-b' } }), name), 'Automatic: auto-b');
  assert.equal(S.inheritedModelLine(choice({ model: null, from: 'automatic' }), name), 'Automatic: no model is available to you');
  const high = choice({ reasoning: { value: 'high', from: 'project', levels: ['low'], default: null } });
  assert.equal(S.inheritedReasoningLine(high, level), 'High reasoning (from the project)');
  assert.equal(S.inheritedReasoningLine(choice({ reasoning: { value: null, from: null, levels: ['on'], default: 'on' } }), level), "Model's own setting: Reasoning on");
  assert.equal(S.inheritedReasoningLine(choice(), level), "Model's own setting");
});

test('no unusable note when the choice is usable', () => {
  assert.equal(S.unusableNote(choice()), '');
});

test('permissions: the give-back button names the source and its real value, and the limit when there is one', () => {
  assert.equal(S.inheritPermissionLine({ mode: 'ask', cappedBy: null, chosen: 'ask' }, 'project', modeName), "Use the project's choice (Ask)");
  assert.equal(S.inheritPermissionLine({ mode: 'auto', cappedBy: null, chosen: 'auto' }, 'profile', modeName), "Use the profile's choice (Auto, asks when risky)");
  assert.equal(S.inheritPermissionLine({ mode: 'ask', cappedBy: null, chosen: 'ask' }, null, modeName), 'Use Ask (no project or profile choice)');
  assert.equal(S.inheritPermissionLine({ mode: 'auto', cappedBy: 'administrator', chosen: 'full' }, 'project', modeName),
    "Use the project's choice (Auto, asks when risky, limited to Auto, asks when risky by your administrator)");
});

test('permissions: the chip tooltip says the value and where it comes from', () => {
  assert.equal(S.permissionTitle('ask', 'project', null, modeName), 'Permissions: Ask, from the project');
  assert.equal(S.permissionTitle('ask', null, null, modeName), 'Permissions: Ask');
  assert.equal(S.permissionTitle('auto', 'conversation', 'administrator', modeName), 'Permissions: Auto, asks when risky, from this conversation: your administrator allows no more');
  assert.equal(S.permissionSource({ conversation: null, project: 'ask', profile: 'auto' }), 'project');
  assert.equal(S.permissionSource({ conversation: null, project: null, profile: null }), null);
});

test('reasoning chip: a level is named in words and is on; off stays off, never on', () => {
  const word = (v: string) => S.REASONING_WORD[v] ?? v;
  assert.deepEqual(S.reasoningChip('high', null, word), { text: 'Reasoning: High', state: 'on' });
  assert.deepEqual(S.reasoningChip('on', null, word), { text: 'Reasoning: On', state: 'on' });
  assert.deepEqual(S.reasoningChip('off', null, word), { text: 'Reasoning: Off', state: 'off' });
  assert.deepEqual(S.reasoningChip('off', 'on', word), { text: 'Reasoning: Off', state: 'off' }, 'a chosen level wins over the default');
});

test('reasoning chip: the model own setting is named with its level when the server measured it', () => {
  const word = (v: string) => S.REASONING_WORD[v] ?? v;
  assert.deepEqual(S.reasoningChip(null, 'medium', word), { text: 'Reasoning: Medium (model\'s own setting)', state: 'on' });
  assert.deepEqual(S.reasoningChip(null, 'off', word), { text: 'Reasoning: Off (model\'s own setting)', state: 'off' });
  assert.deepEqual(S.reasoningChip(null, null, word), { text: "Reasoning: model's own setting", state: 'unknown' }, 'unknown is neutral');
});

test('reasoning menu: the ticked row is always what a run uses', () => {
  // nothing chosen anywhere: the model's own setting
  assert.equal(S.reasoningRow(null, null, null), 'default');
  assert.equal(S.reasoningRow('', null, undefined), 'default');
  // the project's or profile's choice is its own row, also when that choice is the model's own setting
  assert.equal(S.reasoningRow(null, 'high', 'profile'), S.INHERIT_ROW);
  assert.equal(S.reasoningRow(null, null, 'project'), S.INHERIT_ROW);
  // this conversation's own choice wins over them
  assert.equal(S.reasoningRow('default', null, 'profile'), 'default');
  assert.equal(S.reasoningRow('default', null, null), 'default');
  assert.equal(S.reasoningRow('off', 'off', 'profile'), 'off');
  // a level this model does not have: the row of the level the server fitted it to
  assert.equal(S.reasoningRow('high', 'on', null), 'on');
  assert.equal(S.reasoningRow('high', null, null), 'high');
});

test('a model without a reasoning choice says so', () => {
  assert.equal(S.REASONING_UNSUPPORTED, 'Reasoning: not supported');
});

test('permission colour: Skip permissions red, Auto amber, Ask green', () => {
  assert.equal(S.permissionTone('full'), 'danger');
  assert.equal(S.permissionTone('auto'), 'warn');
  assert.equal(S.permissionTone('ask'), 'success');
});

test('a late answer for an older request never replaces a newer one', () => {
  const gate = S.latestOnly();
  const first = gate.next();
  const second = gate.next();
  assert.equal(gate.isLatest(first), false, 'the older request is no longer wanted');
  assert.equal(gate.isLatest(second), true);
  assert.equal(gate.isLatest(gate.next()), true);
});

test('a permission is shown only when everything that decides it has loaded, and is never guessed', () => {
  const all = { limit: true, conversation: true, own: null, profile: true, projectId: null, project: false, loading: false };
  assert.equal(S.permissionState(all), 'known');
  assert.equal(S.permissionState({ ...all, projectId: 'p1', project: true }), 'known');
  // the conversation's own choice decides on its own, but never before the administrator's limit is known
  assert.equal(S.permissionState({ ...all, own: 'full', profile: false, projectId: 'p1', project: false, loading: true }), 'known');
  assert.equal(S.permissionState({ ...all, own: 'full', limit: false, loading: true }), 'loading');
  // anything missing: still loading, or it could not load
  for (const missing of [{ limit: false }, { conversation: false }, { profile: false }, { projectId: 'p1', project: false }]) {
    assert.equal(S.permissionState({ ...all, ...missing, loading: true }), 'loading');
    assert.equal(S.permissionState({ ...all, ...missing, loading: false }), 'unknown');
  }
});
