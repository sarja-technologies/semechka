import test from 'node:test';
import assert from 'node:assert/strict';
import { apply, emptyRun, stripThink } from './fold.ts';
import { groupTools, liveRunHeadline, runActivityGroups } from './activity.ts';

test('stripThink removes closed, orphan and unclosed thought blocks cleanly', () => {
  assert.equal(stripThink('<think>private plan</think>Visible answer'), 'Visible answer');
  assert.equal(stripThink('orphan</think>Hello <thinking>secret'), 'Hello ');
  assert.equal(stripThink('Plain text without tags'), 'Plain text without tags');
});

test('groupTools produces concise ChatGPT Work-style labels from real execution events', () => {
  const groups = groupTools([
    { id: '1', agent_id: 'L', tool: 'read_file', title: 'Read pyproject.toml', args: { path: 'backend/pyproject.toml' }, status: 'succeeded', output: '' },
    { id: '2', agent_id: 'L', tool: 'read_file', title: 'Read deploy.yml', args: { path: '.github/workflows/deploy.yml' }, status: 'succeeded', output: '' },
    { id: '3', agent_id: 'A', tool: 'web_search', title: 'Search', args: { q: 'heat pump subsidies' }, status: 'succeeded', summary: 'Found 11 results', output: '' },
    { id: '4', agent_id: 'B', tool: 'web_search', title: 'Search', args: { q: 'nordic installers' }, status: 'running', summary: 'Found 8 results', output: '' },
    { id: '5', agent_id: 'A', tool: 'fetch_url', title: 'Read', args: { url: 'https://example.org/a.pdf' }, status: 'succeeded', output: '' },
    { id: '6', agent_id: 'B', tool: 'read_pdf', title: 'Read', args: { url: 'https://example.org/b.pdf' }, status: 'succeeded', output: '' },
    { id: '7', agent_id: 'L', tool: 'search_knowledge', title: 'Search', args: { q: 'pilot brief' }, status: 'succeeded', output: '' },
    { id: '8', agent_id: 'L', tool: 'cross_reference', title: 'Check', args: {}, status: 'succeeded', output: '' },
    { id: '9', agent_id: 'L', tool: 'edit_file', title: 'Edit a.py', args: { path: 'src/a.py' }, status: 'succeeded', output: '' },
    { id: '10', agent_id: 'L', tool: 'write_file', title: 'Write b.py', args: { path: 'src/b.py' }, status: 'succeeded', output: '' },
    { id: '11', agent_id: 'L', tool: 'run_command', title: 'pytest', args: { command: 'pytest -q tests/' }, status: 'running', output: '' }
  ]);
  assert.deepEqual(groups.map((g) => g.label), [
    'Inspected 2 workspace items',
    'Searching 19 websites',
    'Read 2 documents',
    'Searched your library',
    'Compared research findings (1 check)',
    'Edited 2 files',
    'Running automated tests'
  ]);
});

test('liveRunHeadline reflects active operations and stopping modes rather than indefinite Thinking', () => {
  let f = apply(emptyRun('r1'), [
    { id: 1, type: 'run_status', status: 'running' },
    { id: 2, type: 'agent_started', agent_id: 'L', role: 'orchestrator' },
    { id: 3, type: 'tool_call', agent_id: 'L', tool_call_id: 't1', tool: 'run_command', args: { command: 'pytest' }, status: 'running' }
  ]);
  assert.equal(liveRunHeadline(f, '4 s'), 'Running automated tests · 4 s');
  f = apply(f, [{ id: 4, type: 'run_status', status: 'cancelling', cancel_mode: 'graceful', graceful_stop: true }]);
  assert.equal(liveRunHeadline(f, '5 s'), 'Stopping gracefully…');
  f = apply(f, [{ id: 5, type: 'run_status', status: 'cancelled' }]);
  assert.equal(liveRunHeadline(f, '6 s'), 'Stopped after 6 s');
  assert.equal(runActivityGroups(f).length, 1);
});
