// Unit tests for the tool row text: what the wait_for and get_result texts become, what the arguments show, and what must stay
// exactly as it was. Pure (node --test); the rendered rows are checked in web/e2e_work2/look-7.spec.ts.
import test from 'node:test';
import assert from 'node:assert/strict';
import { parseWaitFor, parseGetResult, personArgs, hiddenArgs, confirmation, summaryLabel, listArg } from './toolText.ts';
import { toolTitle } from './format.ts';
import { plainTitle } from '../mdfix.ts';

const A = 'wa_0123456789abcdef0123';
const B = 'wa_fedcba9876543210fedc';
const TIMEOUT = '(The wait timed out; unfinished agents keep running. Call wait_for again or continue without them.)';
const cut = (a: string) => `[... cut; the full result: get_result(agent_id='${a}') ...]`;

test('wait_for: each part gives its title, key-free status, partial flag and body', () => {
  const text = [
    `### Market size (task market, agent ${A}, succeeded)`, 'The market is **large**.', '', '- one', '- two', '',
    `### Draft (task draft, agent ${B}, running, partial)`, 'Still running.'
  ].join('\n');
  const v = parseWaitFor(text)!;
  assert.ok(v);
  assert.equal(v.parts.length, 2);
  assert.deepEqual({ t: v.parts[0].title, s: v.parts[0].status, p: v.parts[0].partial, k: v.parts[0].key, a: v.parts[0].agent }, { t: 'Market size', s: 'succeeded', p: false, k: 'market', a: A });
  assert.equal(v.parts[0].body, 'The market is **large**.\n\n- one\n- two');
  assert.equal(v.parts[1].partial, true);
  assert.equal(v.parts[1].body, '', 'the "Still {status}." sentence is shown by the status, not as text');
  assert.equal(v.timedOut, false);
});

test('wait_for: a part with an agent of - and an empty title parses', () => {
  const v = parseWaitFor('###  (task t1, agent -, failed)\nNo result.')!;
  assert.equal(v.parts[0].title, '');
  assert.equal(v.parts[0].agent, '-');
  assert.equal(v.parts[0].body, 'No result.');
});

test('wait_for: the server cut note is taken out of the body and flagged, and nothing before it changes', () => {
  const kept = 'x'.repeat(50) + ' **keep** __init__.py';
  const v = parseWaitFor(`### Long (task long, agent ${A}, succeeded)\n${kept}\n${cut(A)}`)!;
  assert.equal(v.parts[0].body, kept);
  assert.equal(v.parts[0].cut, true);
  assert.ok(!v.parts[0].body.includes('get_result('));
});

test('wait_for: the timed-out note becomes a sentence without an instruction to the agent', () => {
  const v = parseWaitFor(`### A (task a, agent ${A}, running)\nStill running.\n\n${TIMEOUT}`)!;
  assert.equal(v.timedOut, true);
  assert.equal(v.parts.length, 1);
  assert.equal(v.parts[0].body, '');
  assert.deepEqual(parseWaitFor(TIMEOUT), { parts: [], timedOut: true, note: '' });
});

test('wait_for: "Waiting." and both nothing-to-wait texts get their own sentence', () => {
  assert.equal(parseWaitFor('Waiting.')!.note, 'Waiting for the agents to finish.');
  assert.equal(parseWaitFor('There was nothing to wait for.')!.note, 'Nothing to wait for.');
  assert.equal(parseWaitFor('There is nothing to wait for: you have no started agents with unreported results.')!.note, 'Nothing to wait for.');
});

test('wait_for: a header inside a code fence is body, not a new part', () => {
  const text = `### Code (task c, agent ${A}, succeeded)\n\`\`\`md\n### Fake (task f, agent -, succeeded)\n**bold**\n\`\`\`\nafter`;
  const v = parseWaitFor(text)!;
  assert.equal(v.parts.length, 1);
  assert.equal(v.parts[0].body, '```md\n### Fake (task f, agent -, succeeded)\n**bold**\n```\nafter');
});

test('wait_for: a header line that is not after a blank line is body text, and tilde fences are respected', () => {
  const text = `### Real (task r, agent ${A}, succeeded)\nintro\n### Lookalike (task x, agent -, succeeded)\n~~~\n\n### Inside (task y, agent -, succeeded)\n~~~`;
  const v = parseWaitFor(text)!;
  assert.equal(v.parts.length, 1);
  assert.ok(v.parts[0].body.includes('### Lookalike (task x'));
  assert.ok(v.parts[0].body.includes('### Inside (task y'));
});

test('wait_for: a result cut off inside a code fence ends there, and the next part is still a part', () => {
  for (const f of ['```', '~~~~']) {
    const text = `### Long (task long, agent ${A}, succeeded)\nintro\n${f}py\n# not a heading\nx = a**b\n${cut(A)}\n\n### Next (task next, agent ${B}, failed)\nIt **broke**.`;
    const v = parseWaitFor(text)!;
    assert.equal(v.parts.length, 2, f);
    assert.deepEqual([v.parts[0].cut, v.parts[0].body], [true, `intro\n${f}py\n# not a heading\nx = a**b`]);
    assert.deepEqual([v.parts[1].title, v.parts[1].status, v.parts[1].body], ['Next', 'failed', 'It **broke**.']);
  }
  // a part without an agent names its key in the cut note
  const k = parseWaitFor(`### Long (task long, agent -, succeeded)\n\`\`\`\nx\n${cut('long')}\n\n### Next (task next, agent ${B}, succeeded)\nok`)!;
  assert.equal(k.parts.length, 2);
  // another agent's cut note inside a fence is code: the fence goes on
  const other = parseWaitFor(`### Doc (task doc, agent ${A}, succeeded)\n\`\`\`\n${cut(B)}\n\n### Fake (task fake, agent ${B}, succeeded)\nx\n\`\`\``)!;
  assert.equal(other.parts.length, 1);
  assert.ok(other.parts[0].body.includes('### Fake (task fake'));
  assert.equal(other.parts[0].cut, false);
});

test('confirmation: only the exact sentences that name an ID or key are replaced', () => {
  const rest = 'this call does not wait. Call wait_for to collect its result.';
  assert.equal(confirmation('spawn_agent', `Started task page (agent ${A}). It starts as soon as a slot is free; ${rest}`), 'It starts as soon as a slot is free.');
  assert.equal(confirmation('spawn_agent', `Started task a1 (agent not yet created). It starts when its dependencies are done; ${rest}`), 'It starts when its dependencies are done.');
  assert.equal(confirmation('message_agent', `Message delivered to ${A}; it reads it at its next step (it is waiting_children).`), 'Message delivered. The agent reads it at its next step.');
  assert.equal(confirmation('cancel_agent', `Cancelled ${A} and its helpers.`), 'The agent and its helpers were stopped.');
  for (const t of ['', 'Started task page.', `Cancelled ${A} and its helpers.\nmore`, `Error: '${A}' is not another agent of this run.`]) {
    for (const tool of ['spawn_agent', 'message_agent', 'cancel_agent']) assert.equal(confirmation(tool, t), null, `${tool}: ${t}`);
  }
  assert.equal(confirmation('run_command', `Cancelled ${A} and its helpers.`), null, 'command output is never changed');
});

test('row labels: names an agent wrote have no marks; commands, paths, searches and file names stay exact', () => {
  assert.equal(toolTitle('spawn_agent', { title: '## Market **size**' }), 'Start an agent: Market size');
  assert.equal(toolTitle('remember', { text: 'Use **euros**' }), 'Remember: Use euros');
  assert.equal(toolTitle('record_finding', { claim: '**Sales** rose' }), 'Record a finding: Sales rose');
  assert.equal(toolTitle('propose_decision', { title: '# Pick **A**' }), 'Propose a decision: Pick A');
  assert.equal(toolTitle('compile_report', { title: '**Q4** report' }), 'Compile the report "Q4 report"');
  assert.equal(toolTitle('publish_artifact', { title: '**Q4** report' }), 'Publish "Q4 report"');
  assert.equal(toolTitle('publish_artifact', { title: '**a**.py', path: 'src/**a**.py' }), 'Publish "**a**.py"');
  assert.equal(toolTitle('spawn_agent', { title: `**${'word '.repeat(30).trim()}**` }).includes('*'), false, 'cleaned before it is shortened');
  assert.equal(toolTitle('spawn_agent', { title: 'Fix __init__.py and **kwargs' }), 'Start an agent: Fix __init__.py and **kwargs');
  assert.equal(toolTitle('run_command', { command: 'ls **/*.md # all' }), '$ ls **/*.md # all');
  assert.equal(toolTitle('write_file', { path: 'a/**b**.md' }), 'Write a/**b**.md');
  assert.equal(toolTitle('web_search', { q: 'what is **kwargs**' }), 'Search the web for "what is **kwargs**"');
  assert.equal(summaryLabel('publish_artifact', 'Published ## Market **size** (already published)', plainTitle), 'Published Market size (already published)');
  assert.equal(summaryLabel('publish_artifact', 'Published __init__.py', plainTitle), 'Published __init__.py');
  assert.equal(summaryLabel('compile_report', 'Compiled report "**Q4** report" (3 sources)', plainTitle), 'Compiled report "Q4 report" (3 sources)');
  for (const [tool, sum] of [['run_command', 'Published **x**'], ['write_file', 'Wrote a/**b**.md'], ['compile_report', 'Something **else**']])
    assert.equal(summaryLabel(tool, sum, plainTitle), sum);
});

test('wait_for: unknown text is not guessed at: the whole text returns null', () => {
  assert.equal(parseWaitFor(''), null);
  assert.equal(parseWaitFor('Something new the server said.'), null);
  assert.equal(parseWaitFor('### Title only, no task part'), null);
  assert.equal(parseWaitFor(`intro first\n### A (task a, agent ${A}, succeeded)\nbody`), null);
  assert.equal(parseWaitFor(`### A (task a, agent bad-id, succeeded)\nbody`), null, 'an agent id of another shape does not match');
});

test('wait_for: text after the last part stays in its body (nothing is lost)', () => {
  const v = parseWaitFor(`### A (task a, agent ${A}, succeeded)\nbody\n\nTrailing note from the server`)!;
  assert.equal(v.parts[0].body, 'body\n\nTrailing note from the server');
});

test('wait_for: long and large results keep every character', () => {
  for (const size of [20_000, 320_000]) {
    const body = ('word **x** `y`\n\n').repeat(Math.ceil(size / 20)).slice(0, size);
    const v = parseWaitFor(`### Big (task big, agent ${A}, succeeded)\n${body}`)!;
    assert.equal(v.parts[0].body, body);
  }
});

test('get_result: the key-and-status first line splits off; the body is kept', () => {
  assert.deepEqual(parseGetResult('draft (succeeded):\n# Title\n\nText with **bold**'), { status: 'succeeded', body: '# Title\n\nText with **bold**' });
  assert.deepEqual(parseGetResult('draft (failed):\n(no result)'), { status: 'failed', body: '(no result)' });
  assert.deepEqual(parseGetResult('draft is still running; call wait_for to wait for it.'), { status: 'running', body: '' });
});

test('get_result: anything else returns null', () => {
  assert.equal(parseGetResult('Something else'), null);
  assert.equal(parseGetResult('not a key (succeeded): body'), null, 'the first line needs a key with no spaces and a newline');
});

test('personArgs: the people text of each tool, and nothing else', () => {
  assert.deepEqual(personArgs('spawn_agent', { brief: 'x' }), ['brief']);
  assert.deepEqual(personArgs('message_agent', { text: 'x' }), ['text']);
  assert.deepEqual(personArgs('finish', { result: 'x' }), ['result']);
  assert.deepEqual(personArgs('remember', { text: 'x' }), ['text']);
  assert.deepEqual(personArgs('propose_decision', { title: 't', decision: 'd', rationale: 'r' }), ['decision', 'rationale']);
  assert.deepEqual(personArgs('compile_report', { title: 't', markdown: 'm', sections: [] }), ['markdown']);
  assert.deepEqual(personArgs('plan_revise', { tasks: [{ key: 'a', brief: 'b' }], notes: 'n' }), ['notes'], 'its tasks are shown by listArg');
  assert.deepEqual(personArgs('run_command', { command: 'ls' }), []);
  assert.deepEqual(personArgs('read_file', { path: 'a.md' }), []);
  assert.deepEqual(personArgs('edit_file', { path: 'a.md', old: 'x', new: 'y' }), []);
});

test('personArgs: publish_artifact content only for a report or document, with no mime or text/markdown', () => {
  assert.deepEqual(personArgs('publish_artifact', { kind: 'report', content: 'c' }), ['content']);
  assert.deepEqual(personArgs('publish_artifact', { kind: 'document', content: 'c', mime: 'text/markdown' }), ['content']);
  assert.deepEqual(personArgs('publish_artifact', { kind: 'document', content: 'c', mime: 'text/markdown; charset=utf-8' }), ['content']);
  assert.deepEqual(personArgs('publish_artifact', { kind: 'document', content: 'c', mime: 'application/pdf' }), []);
  assert.deepEqual(personArgs('publish_artifact', { kind: 'code', content: 'c' }), []);
  assert.deepEqual(personArgs('publish_artifact', { kind: 'html', content: '<p>' }), []);
});

test('listArg: a plan and a report read as titles and text; anything unexpected stays exactly as it is', () => {
  const tasks = [{ key: 'alpha', title: '**Market**', brief: '## Do\n\n**this**', role: 'research' }, { title: 'Write', brief: 'b', depends_on: ['Alpha '] }, { title: 'Check', brief: 'c', depends_on: ['t2', 'alpha'] }];
  assert.deepEqual(listArg('plan_revise', 'tasks', tasks), [
    { title: '**Market**', after: [], body: '## Do\n\n**this**' }, { title: 'Write', after: ['**Market**'], body: 'b' }, { title: 'Check', after: ['Write', '**Market**'], body: 'c' }]);
  assert.deepEqual(listArg('compile_report', 'sections', [{ heading: '## H', markdown: '**m**' }, { markdown: 'x' }]),
    [{ title: '## H', after: [], body: '**m**' }, { title: '', after: [], body: 'x' }]);
  for (const bad of [[], 'x', null, [null], ['x'], [[1]], [{ title: 'T' }], [{ title: 'T', brief: 1 }], [{ title: 'T', brief: 'b', model: 'm' }],
    [{ title: 'T', brief: 'b', depends_on: ['missing'] }], [{ title: 'T', brief: 'b', depends_on: 'alpha' }], [...tasks, { title: 'T' }]])
    assert.equal(listArg('plan_revise', 'tasks', bad), null, JSON.stringify(bad));
  for (const bad of [[{ heading: 'H' }], [{ heading: 1, markdown: 'm' }], [{ markdown: 'm', extra: 1 }]]) assert.equal(listArg('compile_report', 'sections', bad), null);
  assert.equal(listArg('run_command', 'tasks', tasks), null);
  assert.equal(listArg('plan_revise', 'other', tasks), null);
});

test('hiddenArgs: only the orchestration tools hide their ID and key arguments', () => {
  assert.deepEqual(hiddenArgs('spawn_agent'), ['key', 'depends_on']);
  assert.deepEqual(hiddenArgs('wait_for'), ['ids', 'agents']);
  assert.deepEqual(hiddenArgs('get_result'), ['id', 'agent_id']);
  assert.deepEqual(hiddenArgs('message_agent'), ['agent_id']);
  assert.deepEqual(hiddenArgs('cancel_agent'), ['agent_id']);
  assert.deepEqual(hiddenArgs('run_command'), []);
  assert.deepEqual(hiddenArgs('plan_revise'), [], 'the plan keeps its keys: they are what the person reads');
  assert.deepEqual(hiddenArgs('spawn_agent').includes('brief'), false, 'the brief is never hidden');
});

// A linear parser grows about 16 times when the input grows 16 times (20k to 320k). A quadratic one grows about 256 times.
// The limit of 64 sits between them; the same check must fail on a quadratic control.
function fastest(f: () => unknown): number {
  let best = Infinity;
  for (let r = 0; r < 3; r++) { const t = performance.now(); f(); best = Math.min(best, performance.now() - t); }
  return best;
}
const waitText = (size: number) => {
  const parts: string[] = [];
  let n = 0, i = 0;
  while (n < size) { const p = `### T${i} (task k${i}, agent ${A}, succeeded)\n${'para with **bold** and __x__\n'.repeat(3)}`; parts.push(p); n += p.length + 2; i++; }
  return parts.join('\n\n');
};
test('performance: parseWaitFor grows in step with its input', () => {
  const growth = (f: (n: number) => unknown) => fastest(() => f(320000)) / fastest(() => f(20000));
  const linear = growth((n) => parseWaitFor(waitText(n)));
  assert.ok(linear < 64, `growth ${linear.toFixed(1)}`);
});
test('performance: the growth check itself fails on quadratic work', () => {
  const quadratic = (n: number) => {
    const lines = waitText(n).split('\n');
    let c = 0;
    for (let i = 0; i < lines.length; i++) c += lines.slice(i).length;   // copies the rest for every line: n squared
    return c;
  };
  const growth = fastest(() => quadratic(320000)) / fastest(() => quadratic(20000));
  assert.ok(growth >= 64, `the control should grow quadratically, got ${growth.toFixed(1)}`);
});
