import test from 'node:test';
import assert from 'node:assert/strict';
import { apply, emptyRun, stripThink } from './fold.ts';
import { combineActivityGroups, dedupeSources, groupTools, liveRunHeadline, publicFaviconUrl, runActivityGroups } from './activity.ts';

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

test('combineActivityGroups merges adjacent completed execution groups while preserving all tool IDs and sources', () => {
  const sources = [
    { id: 's1', n: 1, url: 'https://www.ushmm.org/stalingrad', title: 'Stalingrad — USHMM', tool_call_id: 'w1', snippet: 'Historical overview' },
    { id: 's2', n: 2, url: 'https://academic.oup.com/history', title: 'Oxford Academic', tool_call_id: 'w1' }
  ];
  const groups = groupTools([
    { id: 'c1', agent_id: 'L', tool: 'run_command', title: '$ echo 1', args: { command: 'echo 1' }, status: 'succeeded', output: '1' },
    { id: 'c2', agent_id: 'L', tool: 'run_command', title: '$ echo 2', args: { command: 'echo 2' }, status: 'succeeded', output: '2' },
    { id: 'c3', agent_id: 'L', tool: 'run_command', title: '$ echo 3', args: { command: 'echo 3' }, status: 'succeeded', output: '3' },
    { id: 'w1', agent_id: 'L', tool: 'search_web', title: 'Search', args: { q: 'Battle of Stalingrad' }, status: 'succeeded', output: '' }
  ], sources);
  const combined = combineActivityGroups(groups);
  assert.equal(combined.length, 1);
  assert.equal(combined[0].label, 'Ran 3 commands and searched the web');
  assert.deepEqual(combined[0].tools.map((t) => t.id), ['c1', 'c2', 'c3', 'w1']);
  assert.deepEqual(combined[0].sources.map((s) => s.domain), ['ushmm.org', 'academic.oup.com']);

  const sixFiles = combineActivityGroups(groupTools(
    ['a.ts', 'b.ts', 'c.ts', 'd.ts', 'e.ts', 'f.ts'].map((p, i) => ({
      id: `r${i}`, agent_id: 'L', tool: 'read_file', title: `Read ${p}`, args: { path: `src/${p}` }, status: 'succeeded', output: ''
    }))
  ));
  assert.equal(sixFiles[0].label, 'Inspected 6 project files');

  const twoArtifacts = combineActivityGroups(groupTools([
    { id: 'd1', agent_id: 'L', tool: 'create_document', title: 'Brief', args: { title: 'Brief.docx' }, status: 'succeeded', output: '' },
    { id: 'd2', agent_id: 'L', tool: 'publish_artifact', title: 'Chart', args: { title: 'Chart.html' }, status: 'succeeded', output: '' }
  ]));
  assert.equal(twoArtifacts[0].label, 'Created 2 artifacts');

  // Running group never combines with completed predecessor
  const splitRunning = combineActivityGroups(groupTools([
    { id: 'c4', agent_id: 'L', tool: 'run_command', title: '$ ls', args: { command: 'echo ok' }, status: 'succeeded', output: '' },
    { id: 'w2', agent_id: 'L', tool: 'web_search', title: 'Search', args: { q: 'live query' }, status: 'running', output: '' }
  ]));
  assert.equal(splitRunning.length, 2);
  assert.equal(splitRunning[1].label, 'Researching live query');
});

test('dedupeSources and research groups collect deduplicated favicon metadata and guard private hosts', () => {
  const deduped = dedupeSources([
    { id: '1', url: 'https://www.iwm.org.uk/', title: '', snippet: 'Imperial War Museums' },
    { id: '2', n: 1, url: 'https://iwm.org.uk', title: 'Battle of Stalingrad | IWM' },
    { id: '3', n: 2, url: 'https://academic.oup.com/article', title: 'Oxford Study', query: 'stalingrad' },
    { id: '4', url: 'http://localhost:8080/internal', title: 'Local' }
  ]);
  assert.equal(deduped.length, 3);
  assert.equal(deduped[0].domain, 'iwm.org.uk');
  assert.equal(deduped[0].n, 1);
  assert.equal(deduped[0].title, 'Battle of Stalingrad | IWM');
  assert.equal(deduped[0].snippet, 'Imperial War Museums');
  assert.equal(deduped[0].favicon_url, '/api/work/v2/favicon?domain=iwm.org.uk');
  assert.equal(deduped[2].favicon_url, null);
  assert.equal(publicFaviconUrl('http://192.168.1.10/admin'), null);
  assert.equal(publicFaviconUrl('http://svc.local/api'), null);

  const groups = groupTools([
    { id: 'rd1', agent_id: 'L', tool: 'read_docs', title: 'Read', args: { url: 'https://academic.oup.com/article' }, status: 'succeeded', output: '' }
  ], deduped);
  assert.equal(groups[0].sources.length, 1);
  assert.equal(groups[0].sources[0].domain, 'academic.oup.com');
});
