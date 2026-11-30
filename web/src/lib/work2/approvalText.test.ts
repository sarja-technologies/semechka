// Unit tests of what an approval card shows as the command (node --test, no browser). The card itself is checked in
// web/e2e_work2/look-5.spec.ts.
import test from 'node:test';
import assert from 'node:assert/strict';
import { approvalCommand } from './approvalText.ts';

const CMD = "curl -s https://vendor.example.test/prices | tee out_**.txt\n# not a heading\nprint('_x_ <tag> > y')\necho done";

test('the main argument is the command, exactly, with its line breaks and marks', () => {
  assert.equal(approvalCommand('run_command', { command: CMD }, '$ curl -s https://vendor.example.test/prices').command, CMD);
});

test('a long command is not cut: the title is only a summary', () => {
  const long = 'echo ' + 'x'.repeat(400);
  const { command } = approvalCommand('run_command', { command: long }, '$ echo xxxx');
  assert.equal(command, long);
});

test('the title is the fallback when the main argument is missing or not text', () => {
  assert.equal(approvalCommand('run_command', {}, 'Run a command').command, 'Run a command');
  assert.equal(approvalCommand('run_command', { command: 42 }, 'Run a command').command, 'Run a command');
  assert.equal(approvalCommand('run_command', null, 'Run a command').command, 'Run a command');
  assert.equal(approvalCommand('run_command', { command: '' }, 'Run a command').command, 'Run a command');
});

test('a main argument that is not plain text is still shown in full, under the title', () => {
  const list = ['sh', '-c', 'echo one && ' + 'x'.repeat(300)];
  const { command, detail } = approvalCommand('run_command', { command: list, timeout: 30 }, '$ sh -c echo one');
  assert.equal(command, '$ sh -c echo one');
  assert.equal(detail, `command: ${JSON.stringify(list)}\ntimeout: 30`);   // nothing that will run is left out
});

test('an unknown tool shows its title', () => {
  assert.equal(approvalCommand('mystery_tool', { x: 'y' }, 'Do the thing').command, 'Do the thing');
});

test('the other arguments follow, without the main one, and keep their names', () => {
  const { command, detail } = approvalCommand('write_file', { path: 'notes/__init__.py', content: 'x = 1\n', mode: 'create' }, 'Write notes/__init__.py');
  assert.equal(command, 'notes/__init__.py');
  assert.equal(detail, 'content: x = 1\n\nmode: create');
});

test('empty and missing arguments are left out of the detail', () => {
  assert.equal(approvalCommand('run_command', { command: CMD, timeout: '', cwd: null }, '').detail, '');
  assert.equal(approvalCommand('run_command', { command: CMD, timeout: 30 }, '').detail, 'timeout: 30');
});
