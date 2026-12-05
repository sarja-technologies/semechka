// Unit tests of the pure Work modules (node --test, no browser): the run fold, the stream frame parsers and the formatters.
import test from 'node:test';
import assert from 'node:assert/strict';
import { answerSpeed, agentName, apply, doingNow, joinTools, emptyRun, isDone, leadId, pendingApprovals, savedArtifacts, seed, tree, OUTPUT_CAP } from './fold.ts';
import { doingText, lastWords, partialArgs } from './doing.ts';
import { backoff, frames, readExecFrame, toEvent } from './frames.ts';
import { duration, execOutput, look, parseCsv, titleFrom, tokensText, toolTitle, viewKind } from './format.ts';

let n = 0;
const ev = (type: string, f: Record<string, unknown> = {}) => ({ id: ++n, type, run_id: 'r1', ts: 1000 + n, ...f });
const start = () => {
  n = 0;
  return apply(emptyRun('r1'), [
    ev('run_status', { status: 'running' }),
    ev('agent_started', { agent_id: 'L', role: 'orchestrator', title: 'Compare', model_label: 'gpt-oss-120b' }),
    ev('agent_started', { agent_id: 'A', parent_agent_id: 'L', role: 'research', title: 'Finland' }),
    ev('agent_started', { agent_id: 'B', parent_agent_id: 'L', role: 'research', title: 'Sweden' })
  ]);
};

test('the tree is keyed by agent, the lead is the root, every agent has one name', () => {
  const f = start();
  assert.equal(leadId(f), 'L');
  assert.deepEqual(f.order, ['L', 'A', 'B']);
  const t = tree(f);
  assert.equal(t.length, 1); assert.equal(t[0].kids.length, 2);
  assert.equal(agentName(f.agents[leadId(f)!]), 'Orchestrator');
  const kid = f.order.map((id) => f.agents[id]).find((x) => x.parent_agent_id)!;
  assert.equal(agentName(kid), kid.title || 'Researcher');
});

test('a repeated or older event id is ignored, and a batch with nothing new returns the same object', () => {
  const f = start();
  const again = apply(f, [{ id: 2, type: 'agent_started', agent_id: 'L', role: 'x' }, { id: 4, type: 'agent_started', agent_id: 'B' }]);
  assert.equal(again, f);
  assert.equal(apply(f, [{ type: 'delta', agent_id: 'L', kind: 'text', text: '' }]), f);
  assert.equal(f.lastId, 4);
});

test('deltas stream into the live buffer; the complete step replaces it; an offset makes a replayed delta idempotent', () => {
  let f = start();
  f = apply(f, [{ type: 'delta', agent_id: 'L', kind: 'text', text: 'Hel' }, { type: 'delta', agent_id: 'L', kind: 'text', text: 'lo' }]);
  assert.equal(f.agents.L.live.text, 'Hello');
  f = apply(f, [{ type: 'delta', agent_id: 'L', kind: 'text', text: 'lo', offset: 3 }]);
  assert.equal(f.agents.L.live.text, 'Hello');
  f = apply(f, [{ type: 'delta', agent_id: 'L', kind: 'reasoning', text: 'think' }]);
  assert.equal(f.agents.L.live.reasoning, 'think');
  f = apply(f, [ev('step', { agent_id: 'L', n: 1, text: 'Hello there.' })]);
  assert.equal(f.agents.L.live.text, '');
  assert.equal(f.timeline.at(-1)?.k, 'step');
  assert.equal(f.lastId, 5, 'deltas never move the resume point');
});

test('the last words of a step that arrive after it are not shown as live; the next step streams again', () => {
  let f = start();
  f = apply(f, [{ type: 'delta', agent_id: 'L', kind: 'reasoning', text: 'Let me ', ts: 1004.2 }]);
  assert.equal(f.agents.L.live.reasoning, 'Let me ');
  const step = ev('step', { agent_id: 'L', n: 1, text: '', has_reasoning: true });
  f = apply(f, [step, { type: 'delta', agent_id: 'L', kind: 'reasoning', text: 'work it out.', ts: step.ts - 0.1 }]);
  assert.equal(f.agents.L.live.reasoning, '');
  f = apply(f, [{ type: 'delta', agent_id: 'A', kind: 'text', text: 'Finland', ts: step.ts - 0.1 }]);
  assert.equal(f.agents.A.live.text, 'Finland', "another agent's words are its own");
  f = apply(f, [{ type: 'delta', agent_id: 'L', kind: 'text', text: 'Next', ts: step.ts + 0.1 }]);
  assert.equal(f.agents.L.live.text, 'Next');
});

test('a subagent step stays in its agent, not in the lead timeline; tool output is capped from the start', () => {
  let f = start();
  f = apply(f, [ev('step', { agent_id: 'A', text: 'Found the rules.' }), ev('tool_call', { agent_id: 'A', tool_call_id: 't1', tool: 'exec', title: 'Run ls' })]);
  assert.equal(f.timeline.filter((i) => i.k !== 'agent_event').length, 0);
  assert.equal(f.agents.A.items.length, 2);
  f = apply(f, [{ type: 'delta', agent_id: 'A', kind: 'stdout', tool_call_id: 't1', text: 'x'.repeat(OUTPUT_CAP + 10) }]);
  assert.equal(f.tools.t1.output.length, OUTPUT_CAP);
  f = apply(f, [ev('tool_result', { agent_id: 'A', tool_call_id: 't1', status: 'succeeded', exit_code: 0, output: 'done\n' })]);
  assert.equal(f.tools.t1.status, 'succeeded'); assert.equal(f.tools.t1.output, 'done\n'); assert.equal(f.tools.t1.exit_code, 0);
});

test('approvals from any agent reach the main timeline; resolving and cancelling fold them', () => {
  let f = start();
  f = apply(f, [ev('tool_call', { agent_id: 'B', tool_call_id: 'w1', tool: 'write_file', title: 'Write notes.md' }), ev('approval_request', { agent_id: 'B', tool_call_id: 'w1', tool: 'write_file', title: 'Write notes.md', effect: 'write' })]);
  assert.equal(pendingApprovals(f).length, 1);
  assert.equal(f.timeline.filter((i) => i.k === 'approval').length, 1);
  assert.equal(f.tools.w1.status, 'awaiting_approval');
  f = apply(f, [ev('approval_resolved', { tool_call_id: 'w1', decision: 'deny', note: 'not now' })]);
  assert.equal(pendingApprovals(f).length, 0); assert.equal(f.approvals.w1.decision, 'deny'); assert.equal(f.tools.w1.status, 'denied');
  f = apply(f, [ev('approval_request', { agent_id: 'L', tool_call_id: 'e1', tool: 'exec', title: 'Run' }), ev('run_status', { status: 'cancelling' })]);
  assert.equal(f.approvals.e1.decision, 'cancelled');
  assert.equal(isDone(f), false);
  f = apply(f, [ev('run_status', { status: 'cancelled' })]);
  assert.equal(isDone(f), true);
});

test('sources, artifacts and the final answer; the matching lead step becomes the answer', () => {
  let f = start();
  f = apply(f, [
    ev('source_added', { agent_id: 'A', source: { id: 's1', url: 'https://vero.fi/', title: 'Vero' } }),
    ev('source_added', { agent_id: 'A', source: { id: 's1', url: 'https://vero.fi/' } }),
    ev('source_added', { agent_id: 'B', source: { id: 's2', n: 2, url: 'https://skatteverket.se/' } }),
    ev('artifact_added', { artifact: { id: 'a1', title: 'Report', kind: 'report' } }),
    ev('step', { agent_id: 'L', text: 'Sweden [2].', final: true }),
    ev('message', { message_id: 'm1', content: 'Sweden [2].', citations: [{ n: 2, url: 'https://skatteverket.se/' }] })
  ]);
  assert.deepEqual(f.sources.map((s) => [s.id, s.n]), [['s1', 1], ['s2', 2]]);
  assert.equal(f.artifacts.length, 1);
  assert.equal(f.final?.content, 'Sweden [2].'); assert.equal(f.final?.citations?.[0].n, 2);
  const step = f.timeline.find((i) => i.k === 'step');
  assert.ok(step && step.k === 'step' && step.final);
});

test('seed takes the snapshot: counters, tasks and agents; events still apply on top', () => {
  let f = seed(emptyRun('r1'), { id: 'r1', conversation_id: 'c', status: 'running', used_tokens_in: 10, agents: [{ id: 'L', role: 'orchestrator', status: 'running' }], tasks: [{ id: 't', title: 'T', status: 'running' }] });
  assert.equal(f.run.used_tokens_in, 10); assert.equal(f.order[0], 'L'); assert.equal(f.tasks[0].title, 'T');
  f = apply(f, [{ id: 9, type: 'task_status', task_id: 't', status: 'succeeded' }, { id: 10, type: 'budget', agent_id: 'L', used_tokens_out: 5 }]);
  assert.equal(f.tasks[0].status, 'succeeded'); assert.equal(f.agents.L.used_tokens_out, 5);
});

// ---- the real backend's shapes (backend/semechka/work/runner.py and runs.py, as tests/work2_devserver.py serves them) ------
test('real shapes: a step names its reasoning and its calls; live reasoning is kept; calls get a title from their arguments', () => {
  let f = start();
  f = apply(f, [{ type: 'delta', agent_id: 'L', kind: 'reasoning', text: 'Three parts.' }]);
  f = apply(f, [
    ev('step', { agent_id: 'L', n: 2, text: 'I will split this.', has_reasoning: true, tool_calls: [{ id: 'c1', tool: 'plan_revise', status: 'approved' }] }),
    ev('tool_call', { agent_id: 'L', tool_call_id: 'c1', tool: 'plan_revise', args: { tasks: [{}, {}, {}] }, call: { id: 'c1', tool: 'plan_revise' } }),
    ev('step', { agent_id: 'L', n: 3, text: '', has_reasoning: true, tool_calls: [{ id: 'c2', tool: 'fetch_url' }] }),
    ev('tool_call', { agent_id: 'L', call: { id: 'c2', tool: 'fetch_url', args: { url: 'https://www.beta-insights.net/reports/x' } } }),
    ev('tool_result', { agent_id: 'L', tool_call_id: 'c2', tool: 'fetch_url', status: 'succeeded', summary: 'Read Beta Insights [1]', exit_code: null })
  ]);
  const step = f.timeline.find((i) => i.k === 'step');
  assert.ok(step && step.k === 'step' && step.has_reasoning && step.reasoning === 'Three parts.' && step.n === 2);
  assert.deepEqual(f.timeline.filter((i) => i.k !== 'agent_event').map((i) => (i.k === 'step' ? `step ${i.n}` : i.k)), ['step 2', 'tool', 'step 3', 'tool'], 'the thought behind a step that only called a tool comes before that call');
  assert.equal(f.tools.c1.title, 'Plan 3 tasks');
  assert.equal(f.tools.c2.title, 'Read beta-insights.net/reports/x');
  assert.equal(f.tools.c2.summary, 'Read Beta Insights [1]');
});

test('real shapes: budget totals are under run; the flat counters are the agent own', () => {
  let f = start();
  f = apply(f, [ev('budget', { agent_id: 'A', run: { tokens: 540, tool_calls: 25, agents: 4, budget: { tokens: 2000000 } }, used_tokens_in: 20, used_tokens_out: 7, used_tool_calls: 2 })]);
  assert.equal(f.agents.A.used_tokens_in, 20); assert.equal(f.agents.A.used_tool_calls, 2);
  assert.equal(f.run.used_tokens_in, undefined, 'an agent counter never lands on the run');
  assert.equal(f.run.budget?.tokens, 2000000);
});

test('real shapes: the run total is the sum of the agents, not the jumping run.tokens of the event', () => {
  let f = start();
  // measured on a real run: the events' run.tokens went 27, 8246, 4204 while the agents had 27, 54 and 27
  f = apply(f, [ev('budget', { agent_id: 'L', run: { tokens: 27 }, used_tokens_in: 20, used_tokens_out: 7, used_tool_calls: 0 }),
    ev('budget', { agent_id: 'L', run: { tokens: 8246 }, used_tokens_in: 40, used_tokens_out: 14, used_tool_calls: 1 }),
    ev('budget', { agent_id: 'R', run: { tokens: 4204 }, used_tokens_in: 20, used_tokens_out: 7, used_tool_calls: 0 })]);
  assert.equal(f.run.used_tokens, 81); assert.equal(f.run.used_tool_calls, 1);
  assert.equal(f.run.used_agents, 4, 'the lead and two researchers of start(), and R');
  // a seeded total from the record is never lowered by a partial view of the agents
  f = seed(f, { id: 'r1', conversation_id: 'c', status: 'running', used_tokens_in: 300, used_tokens_out: 100 } as any);
  f = apply(f, [ev('budget', { agent_id: 'R', run: { tokens: 216 }, used_tokens_in: 40, used_tokens_out: 14 })]);
  assert.equal(f.run.used_tokens, 400);
});

test('real shapes: a snapshot lists waiting approvals (approval_reason); the replayed request places it in the timeline once', () => {
  let f = seed(emptyRun('r1'), { id: 'r1', conversation_id: 'c', status: 'running', used_tokens_in: 3, used_tokens_out: 4,
    agents: [{ id: 'L', role: 'lead', status: 'waiting_approval', used: { tokens_in: 3, tokens_out: 4 } } as any],
    approvals: [{ id: 'x1', agent_id: 'L', tool: 'run_command', args: { command: 'python3 chart.py' }, effect: 'exec', risk: '', status: 'awaiting_approval', approval_reason: 'Runs a command in the project container (no network)' }] });
  assert.equal(f.run.used_tokens, 7); assert.equal(f.agents.L.used_tokens_in, 3);
  assert.equal(pendingApprovals(f).length, 1);
  assert.equal(f.approvals.x1.reason, 'Runs a command in the project container (no network)');
  assert.equal(f.approvals.x1.title, '$ python3 chart.py');
  f = apply(f, [ev('approval_request', { agent_id: 'L', tool_call_id: 'x1', tool: 'run_command', effect: 'exec', risk: '', reason: 'Runs a command in the project container (no network)', args: { command: 'python3 chart.py' } })]);
  f = apply(f, [ev('approval_request', { agent_id: 'L', tool_call_id: 'x1', tool: 'run_command', args: { command: 'python3 chart.py' } })]);
  assert.equal(f.timeline.filter((i) => i.k === 'approval').length, 1);
  f = apply(f, [ev('approval_resolved', { tool_call_id: 'x1', decision: 'approve' })]);
  assert.equal(pendingApprovals(f).length, 0);
});

test('real shapes: browser updates name the session by browser_id and session; the listed state is kept', () => {
  let f = start();
  f = apply(f, [ev('browser_update', { agent_id: 'B', browser_id: 'b1', url: 'https://g.eu/', title: 'G', session: { id: 'b1', agent_id: 'B', url: 'https://g.eu/', title: 'G', updated_at: 5 }, action: { action: 'goto', url: 'https://g.eu/' }, screenshot: false }),
    ev('browser_update', { agent_id: 'B', browser_id: 'b1', session: { id: 'b1', url: 'https://g.eu/', state: 'closed' }, action: { action: 'screenshot' }, screenshot: true })]);
  assert.equal(f.browser.b1.actions[0].text, 'Opened https://g.eu/'); assert.equal(f.browser.b1.shot, 1); assert.equal(f.browser.b1.state, 'closed');
});

test('tool titles and saved command output', () => {
  assert.equal(toolTitle('web_search', { q: 'heat pumps' }), 'Search the web for "heat pumps"');
  assert.equal(toolTitle('write_file', { path: 'notes/a.md', content: 'x' }), 'Write notes/a.md');
  assert.equal(toolTitle('run_command', { command: 'python3 chart.py' }), '$ python3 chart.py');
  assert.equal(toolTitle('some_new_tool', {}), 'Some new tool');
  assert.deepEqual(execOutput('exit code: 0\n--- stdout ---\npython ran chart.py\n\n--- stderr ---\n'), { output: 'python ran chart.py', exit: 0 });
  assert.deepEqual(execOutput('exit code: 127\n--- stdout ---\n\n--- stderr ---\nsh: 1: nope: not found\n'), { output: 'sh: 1: nope: not found', exit: 127 });
  assert.deepEqual(execOutput('a\nb'), { output: 'a\nb', exit: null });
});

test('unknown event types are skipped (forward compatible)', () => {
  const f = start();
  const g = apply(f, [{ id: 50, type: 'something_new', x: 1 }]);
  assert.equal(g.lastId, 50); assert.deepEqual(g.agents, f.agents);
});

// ---- frames ------------------------------------------------------------------------------------------------------------

test('SSE frames: split on blank lines, keep the unfinished rest, skip comments and pings', () => {
  const { out, rest } = frames(': ping\n\nid: 3\nevent: step\ndata: {"text":"a"}\n\nid: 4\ndata: {"type":"x"');
  assert.equal(out.length, 1); assert.equal(out[0].id, '3'); assert.equal(out[0].event, 'step');
  assert.equal(rest, 'id: 4\ndata: {"type":"x"');
  const two = frames('data: line1\r\ndata: line2\r\n\r\n');
  assert.equal(two.out[0].data, 'line1\nline2');
});

test('toEvent: type from event:, numeric id, nested payload merged; malformed run frames are dropped', () => {
  const e = toEvent({ id: '7', event: 'tool_call', data: JSON.stringify({ payload: { tool_call_id: 't', tool: 'exec' }, agent_id: 'L' }) })!;
  assert.equal(e.type, 'tool_call'); assert.equal(e.id, 7); assert.equal(e.tool_call_id, 't'); assert.equal(e.agent_id, 'L');
  assert.equal(toEvent({ data: 'not json' }), null);
  assert.equal(toEvent({ data: '{"no":"type"}' }), null);
  assert.deepEqual(toEvent({ data: 'plain output' }, 'output'), { text: 'plain output', type: 'output' });
});

test('backoff doubles from half a second up to ten seconds', () => {
  assert.deepEqual([1, 2, 3, 4, 5, 6, 7, 20].map(backoff), [500, 1000, 2000, 4000, 8000, 10000, 10000, 10000]);
});

test('exec frames: output chunks under any of the backend field names, exit code, a lost process', () => {
  assert.deepEqual(readExecFrame({ type: 'output', text: 'a\n' }), { text: 'a\n', exit: undefined, end: false, error: undefined });
  assert.equal(readExecFrame({ type: 'output', stdout: 'b' }).text, 'b');
  const end = readExecFrame({ type: 'exit', exit_code: 2 });
  assert.equal(end.end, true); assert.equal(end.exit, 2);
  const lost = readExecFrame({ state: 'lost' });
  assert.equal(lost.end, true); assert.match(lost.error ?? '', /lost/);
});

// ---- formatting ---------------------------------------------------------------------------------------------------------

test('formatters: tokens, durations, status words with a shape, csv, file kinds', () => {
  assert.equal(tokensText(950), '950'); assert.equal(tokensText(12_400), '12.4k'); assert.equal(tokensText(2_000_000), '2M');
  assert.equal(duration(42_000), '42 s'); assert.equal(duration(185_000), '3 min 5 s'); assert.equal(duration(3_840_000), '1 h 4 min');
  assert.notEqual(look('failed').icon, look('waiting_approval').icon, 'failed and needs approval differ by shape, not only colour');
  assert.equal(look('cancelled').label, 'Stopped');
  assert.deepEqual(parseCsv('a,b\n"x, y",2\n').rows, [['a', 'b'], ['x, y', '2']]);
  assert.equal(viewKind('notes.md'), 'markdown'); assert.equal(viewKind('chart.png'), 'image'); assert.equal(viewKind('run.py'), 'text'); assert.equal(viewKind('model.bin'), 'binary');
});

test('a title is cut at a word with an ellipsis, never mid-word', () => {
  assert.equal(titleFrom('Short request\nmore'), 'Short request');
  const t = titleFrom('What are the 2026 heat pump subsidies in Finland, Sweden and Norway, and which market is easiest to sell into?');
  assert.ok(t.length <= 80); assert.ok(t.endsWith('…')); assert.equal(t, 'What are the 2026 heat pump subsidies in Finland, Sweden and Norway, and which…');
});

test('real shapes: replaying a finished run never makes it look running again', () => {
  let f = seed(emptyRun('r1'), { id: 'r1', conversation_id: 'c', status: 'succeeded', last_event_id: 50 } as any);
  f = apply(f, [{ id: 2, type: 'run_status', run_id: 'r1', status: 'running' }, { id: 3, type: 'agent_started', run_id: 'r1', agent_id: 'L' },
    { id: 4, type: 'agent_started', run_id: 'r1', agent_id: 'A', parent_agent_id: 'L' }]);
  assert.equal(f.run.status, 'succeeded');
  assert.ok(isDone(f));
  // a newer event than the snapshot still applies (a run can only end once, but the rule is about order, not values)
  f = apply(f, [{ id: 60, type: 'run_status', run_id: 'r1', status: 'running' }]);
  assert.equal(f.run.status, 'running');
});

// ---- what an agent does now -------------------------------------------------------------------------------------------------
test('a page opened in the middle of a turn gets it whole; buffered pieces are not repeated; a missed piece is not kept', () => {
  let f = start();
  f = apply(f, [
    { type: 'delta', agent_id: 'A', kind: 'begin', text: '' },
    { type: 'delta', agent_id: 'A', kind: 'reasoning', text: 'First the 🇫🇮 data', offset: 0 },
    { type: 'delta', agent_id: 'A', kind: 'reasoning', text: 'data, then prices', offset: 15 }
  ]);
  assert.equal(f.agents.A.live.reasoning, 'First the 🇫🇮 data, then prices');
  assert.equal(f.agents.A.live.gap, false);
  f = apply(f, [ev('step', { agent_id: 'A', n: 1, text: '', has_reasoning: true })]);
  const kept = f.agents.A.items.at(-1);
  assert.ok(kept?.k === 'step' && kept.reasoning === 'First the 🇫🇮 data, then prices' && kept.text === '');
  f = apply(f, [{ type: 'delta', agent_id: 'A', kind: 'begin', text: '' }, { type: 'delta', agent_id: 'A', kind: 'reasoning', text: 'late', offset: 90 }]);
  assert.equal(f.agents.A.live.gap, true);
  f = apply(f, [ev('step', { agent_id: 'A', n: 2, text: '', has_reasoning: true })]);
  const missed = f.agents.A.items.at(-1);
  assert.ok(missed?.k === 'step' && missed.has_reasoning && missed.reasoning === undefined, 'read from the transcript instead');
});

test('a repeated model call starts over; loading is said until the first word; a call shows while it is written', () => {
  let f = start();
  const A = () => f.agents.A;
  f = apply(f, [{ type: 'delta', agent_id: 'A', kind: 'begin', text: '' }]);
  assert.equal(doingNow(f, A()), 'Waiting for the model');
  f = apply(f, [{ type: 'delta', agent_id: 'A', kind: 'status', text: 'Loading gpt-oss (4 s)' }, { type: 'delta', agent_id: 'A', kind: 'status', text: 'Loading gpt-oss (30 s)' }]);
  assert.equal(doingNow(f, A()), 'Loading gpt-oss (30 s)');
  f = apply(f, [{ type: 'delta', agent_id: 'A', kind: 'reasoning', text: 'Half a tho', offset: 0 }, { type: 'delta', agent_id: 'A', kind: 'begin', text: '' },
    { type: 'delta', agent_id: 'A', kind: 'reasoning', text: 'A whole thought', offset: 0 }]);
  assert.equal(A().live.reasoning, 'A whole thought');
  assert.equal(doingNow(f, A()), 'A whole thought');
  f = apply(f, [{ type: 'delta', agent_id: 'A', kind: 'args', text: '', offset: 0, tool: 'write_file', index: 0 },
    { type: 'delta', agent_id: 'A', kind: 'args', text: '{"path": "site/index.html", "content": "<h1>He', offset: 0, tool: 'write_file', index: 0 }]);
  assert.equal(doingNow(f, A()), 'A whole thought', 'its words stay while it writes a call');
  f = apply(f, [{ type: 'delta', agent_id: 'A', kind: 'args', text: '{"path": "b', offset: 0, tool: 'write_file', index: 1 }]);
  assert.equal(A().live.draft?.args, '{"path": "b', 'the next call replaces the one before it');
  f = apply(f, [ev('step', { agent_id: 'A', n: 1, text: '', has_reasoning: true }), ev('tool_call', { agent_id: 'A', tool_call_id: 'w1', tool: 'web_search', args: { q: 'heat pumps' }, status: 'running' })]);
  assert.equal(A().live.draft, null);
  assert.equal(doingNow(f, A()), 'A whole thought', 'and while the call runs');
  assert.equal(doingText('running', { call: { tool: 'web_search', args: { q: 'heat pumps' } } }), 'Search the web for "heat pumps"', 'nothing said: what it does');
  assert.deepEqual(joinTools(['a', 't1', 't2', 'b', 't3'], (x) => (x[0] === 't' ? x : null)).map((x) => x.tools), [[], ['t1', 't2'], [], ['t3']]);
  f = apply(f, [ev('agent_status', { agent_id: 'L', status: 'waiting_children' })]);
  assert.equal(doingNow(f, f.agents.L), 'Overseeing 2 agents');
});

test('arguments are read while they are written; the last words of a long line start at a word', () => {
  assert.deepEqual(partialArgs(''), { args: {}, key: '' });
  assert.deepEqual(partialArgs('{"pa'), { args: {}, key: '' });
  assert.deepEqual(partialArgs('{"path": "a\\'), { args: { path: 'a' }, key: 'path' });
  assert.deepEqual(partialArgs('{"n": 3, "tags": ["x, y", {"a": "}"}], "ok": true, "content": "line\\n\\"q\\" \\u00e4\\u0'),
    { args: { content: 'line\n"q" ä' }, key: 'content' });
  assert.deepEqual(partialArgs('{"path": "a.md", "content": "hi"}'), { args: { path: 'a.md', content: 'hi' }, key: 'content' });
  assert.equal(lastWords('one\ntwo \n'), 'two');
  assert.equal(lastWords('alpha beta gamma delta', 12), '…delta');
  assert.equal(doingText('running', {}), 'Working');
  assert.equal(doingText('queued', { live: { text: 'x' } }), 'Waiting to start');
});

test('a streamed thought is final only when it is as long as the saved one; its late end is never lost', () => {
  const say = (text: string, offset: number) => ({ type: 'delta', agent_id: 'A', kind: 'reasoning', text, offset });
  const step = (n: number, more: object) => ev('step', { agent_id: 'A', n, text: '', has_reasoning: true, ...more });
  const last = (g: ReturnType<typeof emptyRun>) => { const it = g.agents.A.items.at(-1); assert.ok(it?.k === 'step'); return it; };
  let f = apply(emptyRun('r1'), [ev('agent_started', { agent_id: 'A' }), say('Let me', 0), step(1, { reasoning_units: 19 })]);
  assert.equal(last(f).reasoning, 'Let me');
  assert.equal(last(f).partial, true, 'the saved thought is longer: it is read');
  f = apply(f, [say('It is ok \u{1F600}', 0), step(2, { reasoning_units: 11 })]);
  assert.equal(last(f).partial, undefined, 'whole, counted as the browser counts');
  f = apply(f, [say('An older server', 0), step(3, {})]);
  assert.equal(last(f).partial, true, 'no length: not known to be whole');
});

test('an agent saved with a numbered label is named after its work', () => {
  const name = (title: string) => agentName({ title, role: 'research', parent_agent_id: 'L' } as never);
  assert.equal(name('Wave 1 research A: battery prices'), 'Battery prices');
  assert.equal(name('Wave 2 Grid storage'), 'Grid storage');
  assert.equal(name('Wave energy in Scotland'), 'Wave energy in Scotland');
  assert.equal(name('Phase 2 trials'), 'Phase 2 trials');
  assert.equal(name('Wave 1'), 'Researcher');
});

test('with thinking hidden, an agent shows what it does and no thought', () => {
  const live = { reasoning: 'A private thought', text: '' } as never;
  assert.equal(doingText('running', { live, said: 'A saved thought' }, 0, false), 'Thinking');
  assert.equal(doingText('running', { live, said: 'A saved thought', call: { tool: 'web_search', args: { q: 'heat pumps' } } }, 0, false), 'Search the web for "heat pumps"');
  assert.equal(doingText('running', { said: 'A saved thought' }, 0, false), 'Working');
});

// ---- the speed of a model reply: saved with its step, read back from the events, never invented -------------------------------
test('a step with a saved speed keeps it; an older step without one shows none', () => {
  n = 0;
  const f = apply(emptyRun('r1'), [
    ev('run_status', { status: 'running' }),
    ev('agent_started', { agent_id: 'L', role: 'orchestrator', title: 'Compare' }),
    ev('step', { agent_id: 'L', n: 1, text: 'Looking.', tokens_per_s: 41.2, tps_source: 'backend' }),
    ev('step', { agent_id: 'L', n: 2, text: 'Older step.' })
  ]);
  const steps = f.agents.L.items.filter((it): it is Extract<typeof it, { k: 'step' }> => it.k === 'step');
  assert.equal(steps[0].tps, 41.2);
  assert.equal(steps[0].tps_source, 'backend');
  assert.equal(steps[1].tps, undefined);
  assert.equal(steps[1].tps_source, undefined);
});

test('a step with a zero, missing or non-numeric speed shows none', () => {
  n = 0;
  const f = apply(emptyRun('r1'), [
    ev('agent_started', { agent_id: 'L', role: 'orchestrator' }),
    ev('step', { agent_id: 'L', n: 1, text: 'a', tokens_per_s: 0 }),
    ev('step', { agent_id: 'L', n: 2, text: 'b', tokens_per_s: 'fast' }),
    ev('step', { agent_id: 'L', n: 3, text: 'c', tokens_per_s: null })
  ]);
  for (const it of f.agents.L.items) if (it.k === 'step') assert.equal(it.tps, undefined);
});

test('the final answer carries the speed of its reply; a replay does not repeat it', () => {
  n = 0;
  const events = [
    ev('run_status', { status: 'running' }),
    ev('agent_started', { agent_id: 'L', role: 'orchestrator' }),
    ev('step', { agent_id: 'L', n: 1, text: 'The answer is 42.', tokens_per_s: 55.5, tps_source: 'backend' }),
    ev('message', { message_id: 'm1', role: 'assistant', text: 'The answer is 42.', content: 'The answer is 42.', answer_speed: { tokens_per_s: 55.5, tps_source: 'backend' } }),
    ev('run_status', { status: 'succeeded' })
  ];
  const f = apply(emptyRun('r1'), events);
  assert.deepEqual(f.run.answer_speed, { tokens_per_s: 55.5, tps_source: 'backend' });
  const step = f.agents.L.items.find((it) => it.k === 'step');
  assert.ok(step && step.k === 'step' && step.final === true && step.tps === 55.5, 'the answer step is the same reply');
  // replaying the same events from the start changes nothing
  assert.equal(apply(f, events), f);
});

test('an answer with no measured speed has none; a snapshot speed is kept when the answer is seeded from it', () => {
  n = 0;
  const f = apply(emptyRun('r1'), [ev('message', { message_id: 'm2', role: 'assistant', text: 'Done.', content: 'Done.' })]);
  assert.equal(f.run.answer_speed, undefined);
  const seeded = seed(emptyRun('r1'), { id: 'r1', conversation_id: 'c', status: 'succeeded', answer_speed: { tokens_per_s: 30, tps_source: 'backend' } } as any);
  assert.deepEqual(seeded.run.answer_speed, { tokens_per_s: 30, tps_source: 'backend' });
});

test('a leading bullet is left off an agent name on screen only', () => {
  assert.equal(agentName({ parent_agent_id: 'L', title: '· Research subsidies', role: 'research' }), 'Research subsidies');
  assert.equal(agentName({ parent_agent_id: 'L', title: '• Pricing', role: 'research' }), 'Pricing');
  assert.equal(agentName({ parent_agent_id: 'L', title: 'Pricing', role: 'research' }), 'Pricing');
});

test('the run snapshot lists its saved artifacts once, and an event does not add them twice', () => {
  const snap = { id: 'wr_1', status: 'succeeded', artifact_count: 2, artifacts: [
    { artifact_id: 'wka_1', title: 'Report', kind: 'report', run_id: 'wr_1', agent_id: 'wag_1' },
    { artifact_id: 'wka_2', title: 'Chart', kind: 'chart', run_id: 'wr_1', agent_id: 'wag_1' }] } as any;
  let f = seed(emptyRun('wr_1'), snap);
  assert.deepEqual(f.artifacts.map((a) => a.title), ['Report', 'Chart']);
  assert.equal(f.run.artifact_count, 2);
  assert.equal((f.run as any).artifacts, undefined);
  f = apply(f, [{ id: 9, type: 'artifact_added', artifact: { artifact_id: 'wka_1', title: 'Report' } }] as any);
  assert.equal(f.artifacts.length, 2);
});

test('the Artifacts link counts what the chat knows: a missing count never hides loaded artifacts', () => {
  assert.equal(savedArtifacts(undefined), 0);
  const plain = emptyRun('wr_2');                                  // no snapshot count, nothing loaded
  assert.equal(savedArtifacts(plain), 0);
  const loaded = apply(plain, [{ id: 3, type: 'artifact_added', artifact: { artifact_id: 'wka_7', title: 'Chart' } }] as any);
  assert.equal(savedArtifacts(loaded), 1);                         // the count field is missing (a run list): the loaded one counts
  const sent = { ...emptyRun('wr_3'), run: { id: 'wr_3', artifact_count: 2 } as any };
  assert.equal(savedArtifacts(sent), 2);
  assert.equal(savedArtifacts({ ...sent, run: { id: 'wr_3', artifact_count: 'two' } as any }), 0);   // not a number: not a count
});

test('the answer speed shows on every answer that has one, and never on another message', () => {
  const answer = (over: Record<string, unknown> = {}) => ({ id: 'm1', role: 'assistant', run_id: 'r1', content: 'The answer.', ...over }) as any;
  // an older run: only its snapshot is loaded, its events are never replayed
  const older = seed(emptyRun('r1'), { id: 'r1', conversation_id: 'c', status: 'succeeded', answer_speed: { tokens_per_s: 30, tps_source: 'backend' } } as any);
  assert.equal(older.final, null);
  assert.equal(answerSpeed(older, answer()), 30);
  assert.equal(answerSpeed(older, answer({ run_id: 'r2' })), null);          // another run's answer
  assert.equal(answerSpeed(older, answer({ run_id: null })), null);
  assert.equal(answerSpeed(older, answer({ role: 'user' })), null);
  assert.equal(answerSpeed(older, answer({ role: 'system' })), null);        // "The run did not finish"
  assert.equal(answerSpeed(undefined, answer()), null);
  // its final message has arrived: the same id is enough (a very long answer is cut in the event), or the same text
  const done = { ...older, final: answer({ content: 'The ans\n[... 4 characters cut ...]' }) };
  assert.equal(answerSpeed(done, answer()), 30);
  assert.equal(answerSpeed({ ...older, final: answer({ id: 'final-r1' }) }, answer()), 30);
  assert.equal(answerSpeed({ ...older, final: answer({ id: 'm2', content: 'Other words.' }) }, answer()), null);
  // nothing measured
  assert.equal(answerSpeed(seed(emptyRun('r1'), { id: 'r1', conversation_id: 'c', status: 'succeeded', answer_speed: null } as any), answer()), null);
  assert.equal(answerSpeed({ ...older, run: { ...older.run, answer_speed: { tokens_per_s: 0 } } } as any, answer()), null);
});

// ---- 0.24.0 chronological timeline: subagent events, reasoning_summary, artifacts, stdout/status snapshots ------
test('chronological subagent events land in timeline once per phase and preserve iconKey, name and status', () => {
  n = 0;
  let f = apply(emptyRun('r1'), [
    ev('run_status', { status: 'running' }),
    ev('agent_started', { agent_id: 'L', role: 'orchestrator', name: 'Orchestrator' }),
    ev('step', { agent_id: 'L', n: 1, text: 'Spawning team.' }),
    ev('agent_started', { agent_id: 'A', parent_agent_id: 'L', role: 'research', name: 'Timeline research', icon_key: 0, ui_status: 'working' }),
    ev('agent_started', { agent_id: 'B', parent_agent_id: 'L', role: 'research', name: 'Human impact', icon_key: 1, ui_status: 'working' }),
    ev('agent_finished', { agent_id: 'A', parent_agent_id: 'L', status: 'succeeded', ui_status: 'done' }),
    ev('agent_finished', { agent_id: 'B', parent_agent_id: 'L', status: 'failed', ui_status: 'failed' })
  ]);
  const ae = f.timeline.filter((i): i is Extract<typeof i, { k: 'agent_event' }> => i.k === 'agent_event');
  assert.equal(ae.length, 4);
  assert.deepEqual(ae.map((x) => `${x.phase}:${x.name}:${x.iconKey}:${x.status}`), [
    'started:Timeline research:0:working',
    'started:Human impact:1:working',
    'finished:Timeline research:0:done',
    'finished:Human impact:1:failed'
  ]);
  // Lead agent never emits a subagent event
  assert.equal(ae.some((x) => x.agentId === 'L'), false);
  // Duplicate agent_started does not duplicate timeline item
  f = apply(f, [ev('agent_started', { agent_id: 'A', parent_agent_id: 'L', name: 'Timeline research' })]);
  assert.equal(f.timeline.filter((i) => i.k === 'agent_event').length, 4);
});

test('reasoning_summary and step never fabricate reasoning when provider emitted none', () => {
  n = 0;
  let f = apply(emptyRun('r1'), [
    ev('agent_started', { agent_id: 'L', role: 'orchestrator' }),
    ev('step', { agent_id: 'L', n: 1, text: 'No reasoning step.', has_reasoning: false, reasoning_summary: 'should be ignored' }),
    ev('reasoning_summary', { agent_id: 'L', n: 2, summary: 'Checked workspace state.', seconds: 3.2 }),
    ev('step', { agent_id: 'L', n: 2, text: 'Ready to inspect.', has_reasoning: true, seconds: 3.2 }),
    ev('reasoning_summary', { agent_id: 'L', n: 3, summary: 'Ignored', has_reasoning: false })
  ]);
  const steps = f.timeline.filter((i): i is Extract<typeof i, { k: 'step' }> => i.k === 'step');
  assert.equal(steps.length, 2);
  assert.equal(steps[0].has_reasoning, false);
  assert.equal(steps[0].hasReasoning, false);
  assert.equal(steps[0].reasoningSummary, undefined);
  assert.equal(steps[1].n, 2);
  assert.equal(steps[1].text, 'Ready to inspect.');
  assert.equal(steps[1].has_reasoning, true);
  assert.equal(steps[1].hasReasoning, true);
  assert.equal(steps[1].reasoningSummary, 'Checked workspace state.');
  assert.equal(steps[1].seconds, 3.2);
});

test('artifact_created and artifact_updated appear chronologically in timeline without duplication', () => {
  n = 0;
  let f = apply(emptyRun('r1'), [
    ev('agent_started', { agent_id: 'L', role: 'orchestrator' }),
    ev('step', { agent_id: 'L', n: 1, text: 'Creating brief.' }),
    ev('artifact_created', { agent_id: 'L', artifact: { id: 'art1', title: 'brief.md', kind: 'document', size: 120 } }),
    ev('artifact_updated', { agent_id: 'L', artifact: { id: 'art1', title: 'brief.md', kind: 'document', size: 240, version_n: 2 } })
  ]);
  const arts = f.timeline.filter((i): i is Extract<typeof i, { k: 'artifact' }> => i.k === 'artifact');
  assert.equal(arts.length, 1);
  assert.equal(arts[0].artifact.size, 240);
  assert.equal(arts[0].artifact.version_n, 2);
  assert.equal(f.artifacts.length, 1);
});

test('stdout and status snapshot deltas recover live terminal output idempotently without duplicating', () => {
  n = 0;
  let f = apply(emptyRun('r1'), [
    ev('agent_started', { agent_id: 'L', role: 'orchestrator' }),
    ev('tool_call', { agent_id: 'L', tool_call_id: 'cmd1', tool: 'run_command', args: { command: 'pytest' }, status: 'running' })
  ]);
  f = apply(f, [
    { type: 'delta', agent_id: 'L', kind: 'begin', text: 'Loading model' },
    { type: 'delta', agent_id: 'L', kind: 'status', text: 'Running command', offset: 0 },
    { type: 'delta', agent_id: 'L', kind: 'stdout', tool_call_id: 'cmd1', text: 'line 1\n', offset: 0 },
    { type: 'delta', agent_id: 'L', kind: 'stdout', tool_call_id: 'cmd1', text: 'line 2\n', offset: 7 }
  ]);
  assert.equal(f.agents.L.live.status, 'Running command');
  assert.equal(f.tools.cmd1.output, 'line 1\nline 2\n');
  assert.equal(f.agents.L.live.stdout, 'line 1\nline 2\n');

  // Reconnect snapshot sends full stdout with offset: 0 -> replaces cleanly without doubling
  f = apply(f, [
    { type: 'delta', agent_id: 'L', kind: 'stdout', tool_call_id: 'cmd1', text: 'line 1\nline 2\n', offset: 0 }
  ]);
  assert.equal(f.tools.cmd1.output, 'line 1\nline 2\n');
  assert.equal(f.agents.L.live.stdout, 'line 1\nline 2\n');
});
