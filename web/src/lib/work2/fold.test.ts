// Unit tests of the pure Work modules (node --test, no browser): the run fold, the stream frame parsers and the formatters.
import test from 'node:test';
import assert from 'node:assert/strict';
import { apply, crew, emptyRun, isDone, leadId, pendingApprovals, seed, tree, OUTPUT_CAP } from './fold.ts';
import { backoff, frames, readExecFrame, toEvent } from './frames.ts';
import { duration, look, parseCsv, titleFrom, tokensText, viewKind } from './format.ts';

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

test('the tree is keyed by agent, the lead is the root, the crew is read from the tree', () => {
  const f = start();
  assert.equal(leadId(f), 'L');
  assert.deepEqual(f.order, ['L', 'A', 'B']);
  const t = tree(f);
  assert.equal(t.length, 1); assert.equal(t[0].kids.length, 2);
  assert.equal(crew(f), 'Lead, 2 researchers');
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

test('a subagent step stays in its agent, not in the lead timeline; tool output is capped from the start', () => {
  let f = start();
  f = apply(f, [ev('step', { agent_id: 'A', text: 'Found the rules.' }), ev('tool_call', { agent_id: 'A', tool_call_id: 't1', tool: 'exec', title: 'Run ls' })]);
  assert.equal(f.timeline.length, 0);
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
