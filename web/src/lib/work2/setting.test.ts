// Unit tests of the words for the model, reasoning and permissions (node --test, no browser).
import test from 'node:test';
import assert from 'node:assert/strict';
import * as S from './setting.ts';

const name = (id: string, fb: string) => (id === 'm_a' ? 'Qwen A, Long' : fb);
const choice = (over = {}) => ({ model: { id: 'm_a', label: 'qwen-a' }, from: 'profile', unusable: null,
  reasoning: { value: null, from: null, levels: ['on', 'off'], default: null }, ...over }) as any;
const res = (setting = choice(), inherited = choice()) => ({ id: null, label: null, setting, inherited }) as any;
const level = (v: string) => ({ on: 'Reasoning on', off: 'Reasoning off', high: 'High reasoning' })[v] ?? v;
const modeName = (m: string) => ({ ask: 'Ask', auto: 'Automatic', full: 'Skip permissions' })[m] ?? m;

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
  assert.equal(S.inheritPermissionLine({ mode: 'auto', cappedBy: null, chosen: 'auto' }, 'profile', modeName), "Use the profile's choice (Automatic)");
  assert.equal(S.inheritPermissionLine({ mode: 'ask', cappedBy: null, chosen: 'ask' }, null, modeName), 'Use Ask (no project or profile choice)');
  assert.equal(S.inheritPermissionLine({ mode: 'auto', cappedBy: 'administrator', chosen: 'full' }, 'project', modeName),
    "Use the project's choice (Automatic, limited to Automatic by your administrator)");
});

test('permissions: the chip tooltip says the value and where it comes from', () => {
  assert.equal(S.permissionTitle('ask', 'project', null, modeName), 'Permissions: Ask, from the project');
  assert.equal(S.permissionTitle('ask', null, null, modeName), 'Permissions: Ask');
  assert.equal(S.permissionTitle('auto', 'conversation', 'administrator', modeName), 'Permissions: Automatic, from this conversation: your administrator allows no more');
  assert.equal(S.permissionSource({ conversation: null, project: 'ask', profile: 'auto' }), 'project');
  assert.equal(S.permissionSource({ conversation: null, project: null, profile: null }), null);
});

test('a late answer for an older request never replaces a newer one', () => {
  const gate = S.latestOnly();
  const first = gate.next();
  const second = gate.next();
  assert.equal(gate.isLatest(first), false, 'the older request is no longer wanted');
  assert.equal(gate.isLatest(second), true);
  assert.equal(gate.isLatest(gate.next()), true);
});
