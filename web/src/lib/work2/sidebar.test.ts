// Unit tests of the right panel's list helpers (node --test, no browser).
import test from 'node:test';
import assert from 'node:assert/strict';
import { look } from './format.ts';
import { emptyRun } from './fold.ts';
import { FIRST_ROWS, artifactName, cmdLabel, cmdStatus, commandRows, firstRows, isFileName, kindLabel, openedAgent, pageTitle, readSaved, snippetText, sectionsFor, sourceTitle, type Section } from './sidebar.ts';

const none: Record<Section, boolean> = { agents: false, artifacts: false, files: false, terminal: false, browser: false, sources: false };

test('files and terminal are always listed; the others only when they have something', () => {
  assert.deepEqual(sectionsFor(none), ['files', 'terminal']);
  assert.deepEqual(sectionsFor({ ...none, sources: true, agents: true }), ['agents', 'files', 'terminal', 'sources']);
  assert.deepEqual(sectionsFor({ agents: true, artifacts: true, files: true, terminal: true, browser: true, sources: true }),
    ['agents', 'artifacts', 'files', 'terminal', 'browser', 'sources']);
});

test('Show all is offered only when rows are beyond the ones on screen', () => {
  const at = (n: number) => firstRows(Array.from({ length: n }, (_, i) => i));
  assert.equal(at(FIRST_ROWS).more, false);    // everything is on screen: no Show all
  assert.equal(at(FIRST_ROWS + 1).more, true); // one row is off screen: Show all
  assert.equal(at(0).more, false);
});

test('a section shows its first rows and says whether there are more', () => {
  const rows = Array.from({ length: FIRST_ROWS + 2 }, (_, i) => i);
  assert.deepEqual(firstRows(rows), { shown: [0, 1, 2, 3, 4], more: true });
  assert.deepEqual(firstRows(rows.slice(0, FIRST_ROWS)), { shown: [0, 1, 2, 3, 4], more: false });
  assert.deepEqual(firstRows([]), { shown: [], more: false });
});

test('commands list the latest first, with whether each one worked', () => {
  const tools = [
    { id: 't1', tool: 'exec', title: 'ls', args: { command: 'ls' }, status: 'succeeded', exit_code: 0, ts: 10 },
    { id: 't2', tool: 'web_search', title: 'search', args: {}, status: 'succeeded', ts: 99 },
    { id: 't3', tool: 'run_command', title: 'make', args: { cmd: 'make' }, status: 'failed', exit_code: 2, ts: 30 }
  ];
  const execs = [{ id: 'e1', command: 'pwd', state: 'done', exit_code: 0, started: 20 }, { id: 'e2', command: 'sleep 9', state: 'running', started: 40 }];
  assert.deepEqual(commandRows(tools, execs).map((c) => [c.command, c.status]),
    [['sleep 9', 'running'], ['make', 'failed'], ['pwd', 'succeeded'], ['ls', 'succeeded']]);
});

test('an unfinished command is not called failed, and a non-zero exit is', () => {
  const rows = commandRows([{ id: 'a', tool: 'bash', title: 'x', status: 'running', ts: 1 }], [{ id: 'b', command: 'y', state: 'done', exit_code: 127, started: 2 }]);
  assert.deepEqual(rows.map((r) => r.status), ['failed', 'running']);
});

test('a refused, waiting, stopped or interrupted command keeps its own status: it is neither failed nor running', () => {
  for (const [status, word] of [['denied', 'Denied'], ['awaiting_approval', 'Needs approval'], ['cancelled', 'Stopped'], ['interrupted', 'Interrupted, resuming'], ['approved', 'Approved']]) {
    const [row] = commandRows([{ id: 'a', tool: 'run_command', title: 'x', status, ts: 1 }], []);
    assert.equal(row.status, status);
    assert.equal(cmdLabel(row.status), word);
  }
  assert.equal(cmdStatus('succeeded', 2), 'failed');
  assert.equal(cmdStatus('succeeded', 0), 'succeeded');
  assert.equal(cmdStatus('cancelled', 137), 'cancelled');
  assert.equal(cmdStatus('starting'), 'running');
});

test('old saved panel values: the tab is ignored, width and open still read', () => {
  assert.deepEqual(readSaved({ tab: 'files', open: true, width: 500, showThoughts: false }), { width: 500, open: true });
  assert.deepEqual(readSaved({ tab: 'nonsense', width: '600' }), {});
  assert.deepEqual(readSaved(null), {});
  assert.deepEqual(readSaved('files'), {});
});

test('a command shows the shared status words', () => {
  for (const s of ['succeeded', 'failed', 'cancelled', 'denied', 'running']) assert.equal(cmdLabel(s), look(s).label);
});

test('unknown artifact kinds and nameless sources still get a name', () => {
  assert.equal(kindLabel('chart'), 'Chart');
  assert.equal(kindLabel('something-new'), 'File');
  assert.equal(sourceTitle({ title: '', url: 'https://www.example.org/a' }), 'example.org');
  assert.equal(sourceTitle({ title: 'Brief', url: 'https://x.y/z' }), 'Brief');
});

test('a command row names its status with the shared word, and its tone is the status tone', () => {
  assert.equal(cmdStatus('done', 0), 'succeeded');
  assert.equal(cmdStatus('done', 1), 'failed');
  assert.equal(cmdLabel('failed'), look('failed').label);
});

test('file names, paths and commands are shown exactly; ordinary titles are cleaned', () => {
  assert.equal(isFileName('__init__.py'), true);
  assert.equal(isFileName('src/app/main.ts'), true);
  assert.equal(isFileName('Quarterly *report*'), false);
  assert.equal(artifactName('__init__.py'), '__init__.py');
  assert.equal(artifactName('Report.MD'), 'Report.MD');
  assert.equal(artifactName('**Heat pump** report'), 'Heat pump report');
  // a slash in a title does not make it a path
  assert.equal(artifactName('**Costs** 2025/26'), 'Costs 2025/26');
  assert.equal(artifactName('**Pros**/**Cons**'), 'Pros/Cons');
  assert.equal(artifactName('**Report** on Node.js'), 'Report on Node.js');
  // the artifact's own file or path is exact, whatever is in its name
  assert.equal(artifactName('# *Draft* notes.md', 'out/# *Draft* notes.md'), '# *Draft* notes.md');
  assert.equal(artifactName('out/**all** files/list', 'out/**all** files/list'), 'out/**all** files/list');
  assert.equal(artifactName('src/__init__.py', null), 'src/__init__.py');
  assert.equal(artifactName('a/**/b.md'), 'a/**/b.md');
  assert.equal(artifactName('**Summary**', 'reports/summary.md'), 'Summary');
});

test('the selected agent: a nested helper in the run in view, and only the chat\'s own run', () => {
  // a real run as the chat holds it (emptyRun): its id is run.id, so a made-up shape cannot hide a wrong lookup
  const chat = { ...emptyRun('r2'), agents: { lead: {}, helper: { parent_agent_id: 'lead' }, inner: { parent_agent_id: 'helper' } } };
  assert.equal(openedAgent('r2', chat, 'helper'), 'helper');             // a nested helper
  assert.equal(openedAgent('r2', chat, 'inner'), 'inner');              // a helper nested under a helper
  assert.equal(openedAgent('r2', chat, 'lead'), null);                  // the orchestrator is not an agent chat
  assert.equal(openedAgent('r2', chat, 'missing'), null);               // an agent that is not in the run
  assert.equal(openedAgent('r2', chat, null), null);                    // no agent open
  assert.equal(openedAgent('r1', chat, 'helper'), null);                // an older run is shown
  assert.equal(openedAgent(null, chat, 'helper'), null);                // nothing shown (empty run)
  assert.equal(openedAgent('r2', null, 'helper'), null);                // the chat has no run
});

test('a page title loses its ¶ first and its Markdown marks second; names and web addresses stay exact', () => {
  assert.equal(pageTitle('**Bold** and *italic* Setup¶'), 'Bold and italic Setup');
  assert.equal(pageTitle('Setup ¶'), 'Setup');
  assert.equal(pageTitle('Notes on __init__.py and **kwargs'), 'Notes on __init__.py and **kwargs');
  assert.equal(pageTitle('Setup **two words** here'), 'Setup two words here');
  assert.equal(pageTitle('**Key findings for 2026** and more'), 'Key findings for 2026 and more');
  assert.equal(pageTitle('__init__.py'), '__init__.py');
  assert.equal(pageTitle('**kwargs'), '**kwargs');
  assert.equal(pageTitle('C# and #123'), 'C# and #123');
  assert.equal(pageTitle('https://example.test/a_b*c*'), 'https://example.test/a_b*c*');
  assert.equal(pageTitle(null), '');
  assert.equal(sourceTitle({ title: null, url: 'https://example.test/a_b*c*' }), 'example.test');
});

test('a snippet loses its Markdown marks, and keeps the names', () => {
  assert.equal(snippetText('Preview with **bold** and *italic* text.'), 'Preview with bold and italic text.');
  assert.equal(snippetText('See __init__.py and **kwargs.'), 'See __init__.py and **kwargs.');
  assert.equal(snippetText('The **total market size** grew.'), 'The total market size grew.');
});

test('a heading mark (¶) after a formatted word goes too, and every other ¶ stays', () => {
  assert.equal(pageTitle('Setup **bold** and *italic*¶'), 'Setup bold and italic');
  assert.equal(pageTitle('**Setup** ¶'), 'Setup');
  assert.equal(pageTitle('Setup¶'), 'Setup');
  assert.equal(snippetText('*Introduction*¶'), 'Introduction');
  // kept: in the middle, after a number, in a sentence, after a name in underscores; a link shown as its own title
  assert.equal(pageTitle('A ¶ in the middle'), 'A ¶ in the middle');
  assert.equal(pageTitle('**Clause 4** ¶'), 'Clause 4 ¶');
  assert.equal(pageTitle('__init__¶'), '__init__¶');
  assert.equal(pageTitle('https://example.com/*a*¶'), 'https://example.com/*a*¶');
  assert.equal(snippetText('See **this** part. Then stop.¶'), 'See this part. Then stop.¶');
  assert.equal(pageTitle('¶'), '¶');
  assert.equal(snippetText(null), '');
});
