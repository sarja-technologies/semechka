// The pure reducer that turns a run's event stream (PLAN.md 5.1 event types) into what the screen shows: an agent tree keyed by
// agent id, every tool call and approval, the lead's timeline, sources, artifacts, browser sessions and the final answer.
//
// Rules that make it safe to replay: durable events are applied once, in id order (a repeated or older id is ignored, so a
// reconnect or a full replay from since=0 never duplicates anything); ephemeral `delta` frames only ever touch the live buffers
// that the next complete `step` / `tool_result` replaces. Updates are immutable (the store keeps the fold in $state.raw), and a
// batch that changes nothing returns the very same object.
import type { AgentRec, ArtifactRec, BrowserSession, Message, RunRec, SourceRec, TaskRec, WorkEvent } from './types';

export const OUTPUT_CAP = 64 * 1024;

export type ToolView = {
  id: string; agent_id: string; tool: string; title: string; effect?: string; args?: Record<string, unknown> | null;
  status: string; summary?: string; error?: string; seconds?: number; exit_code?: number | null; output: string;
  diff?: { path?: string; unified: string } | null; risk?: string; ts?: number;
};
export type ApprovalView = {
  id: string; agent_id: string; tool: string; title: string; reason?: string; effect?: string; args?: Record<string, unknown> | null;
  risk?: string; elevated?: boolean; decision?: string; decided_by?: string | null; note?: string; ts?: number;
};
export type Item =
  | { k: 'step'; key: string; agent_id: string; n?: number; text: string; reasoning?: string; final?: boolean; ts?: number }
  | { k: 'tool'; key: string; id: string; agent_id: string }
  | { k: 'approval'; key: string; id: string; agent_id: string }
  | { k: 'notice'; key: string; text: string; level: string; agent_id?: string | null; ts?: number }
  | { k: 'inbox'; key: string; kind: string; text?: string; agent_id?: string | null; ts?: number };
export type AgentView = AgentRec & { live: { text: string; reasoning: string }; items: Item[] };
export type BrowserView = BrowserSession & { actions: { text: string; ts?: number; url?: string }[]; shot?: number };

export type RunFold = {
  run: Partial<RunRec> & { id: string };
  lastId: number;
  agents: Record<string, AgentView>;
  order: string[];
  tools: Record<string, ToolView>;
  approvals: Record<string, ApprovalView>;
  /** the lead's steps and tool calls, every agent's approvals and run notices, in arrival order */
  timeline: Item[];
  tasks: TaskRec[];
  sources: SourceRec[];
  artifacts: ArtifactRec[];
  browser: Record<string, BrowserView>;
  final: Message | null;
  delivered: string[];
};

export const DONE = new Set(['succeeded', 'partial_success', 'failed', 'cancelled']);
export const isDone = (f: RunFold) => DONE.has(String(f.run.status ?? ''));
const WAITING = new Set(['waiting_approval', 'waiting_children', 'waiting_input', 'paused', 'queued']);
export const agentActive = (a: { status: string }) => a.status === 'running' || a.status === 'cancelling' || WAITING.has(a.status);

export function emptyRun(id: string): RunFold {
  return { run: { id }, lastId: 0, agents: {}, order: [], tools: {}, approvals: {}, timeline: [], tasks: [], sources: [], artifacts: [], browser: {}, final: null, delivered: [] };
}

/** The lead is the root of the tree: no parent (depth 0). With several roots the first one started is the lead. */
export function leadId(f: RunFold): string | null {
  for (const id of f.order) { const a = f.agents[id]; if (a && !a.parent_agent_id) return id; }
  return null;
}

const str = (v: unknown) => (typeof v === 'string' ? v : v == null ? '' : String(v));
const num = (v: unknown) => (typeof v === 'number' && Number.isFinite(v) ? v : undefined);
const capTail = (s: string) => (s.length > OUTPUT_CAP ? s.slice(s.length - OUTPUT_CAP) : s);
const COUNTERS = ['used_tokens_in', 'used_tokens_out', 'used_tool_calls', 'used_model_calls', 'used_wall_ms', 'used_agents', 'step_n'] as const;
function counters(src: Record<string, any>): Record<string, number> {
  const o: Record<string, number> = {};
  for (const k of COUNTERS) { const v = num(src[k]); if (v !== undefined) o[k] = v; }
  return o;
}

/** Seed (or refresh) the fold from GET /runs/{rid}: run fields, counters, tasks and the agent tree. Events still apply on top. */
export function seed(f: RunFold, r: RunRec): RunFold {
  const d: RunFold = { ...f, run: { ...f.run, ...stripRun(r) }, agents: { ...f.agents }, order: f.order.slice() };
  for (const a of r.agents ?? []) upsertAgent(d, a.id, a);
  const tasks = r.tasks ?? r.plan?.tasks;
  if (tasks?.length) d.tasks = tasks.map((t) => ({ ...t }));
  return d;
}
function stripRun(r: RunRec): Partial<RunRec> {
  const { agents: _a, tasks: _t, plan: _p, ...rest } = r;
  return rest;
}

function upsertAgent(d: RunFold, id: string, patch: Partial<AgentRec>) {
  const cur = d.agents[id];
  if (!cur) {
    d.agents[id] = { role: 'agent', status: 'queued', ...patch, id, live: { text: '', reasoning: '' }, items: [] } as AgentView;
    d.order.push(id);
  } else d.agents[id] = { ...cur, ...patch, id, live: cur.live, items: cur.items };
}
function touchAgent(d: RunFold, id: string | null | undefined): AgentView | null {
  if (!id) return null;
  if (!d.agents[id]) upsertAgent(d, id, {});
  const a = { ...d.agents[id] }; d.agents[id] = a; return a;
}
function pushItem(d: RunFold, it: Item, lead: boolean) {
  if (it.agent_id && d.agents[it.agent_id]) { const a = touchAgent(d, it.agent_id)!; a.items = [...a.items, it]; }
  if (lead) d.timeline.push(it);
}
const isLead = (d: RunFold, agent: string | null | undefined) => !agent || !d.agents[agent]?.parent_agent_id;

/** Apply a batch of events. Returns `f` itself when nothing in the batch was new. */
export function apply(f: RunFold, events: WorkEvent[]): RunFold {
  let d: RunFold | null = null;
  const draft = () => (d ??= { ...f, run: { ...f.run }, agents: { ...f.agents }, order: f.order.slice(), tools: { ...f.tools }, approvals: { ...f.approvals },
    timeline: f.timeline.slice(), tasks: f.tasks.slice(), sources: f.sources.slice(), artifacts: f.artifacts.slice(), browser: { ...f.browser }, delivered: f.delivered.slice() });
  let last = f.lastId;
  for (const ev of events) {
    if (!ev || !ev.type) continue;
    if (ev.type === 'delta') { if (str(ev.text)) delta(draft(), ev); continue; }
    if (typeof ev.id === 'number') { if (ev.id <= last) continue; last = ev.id; }
    durable(draft(), ev);
  }
  if (!d) return f;
  (d as RunFold).lastId = last;
  return d;
}

function delta(d: RunFold, ev: WorkEvent): boolean {
  const kind = str(ev.kind), text = str(ev.text);
  if (!text) return false;
  if (kind === 'stdout' && ev.tool_call_id && d.tools[ev.tool_call_id]) {
    const t = { ...d.tools[ev.tool_call_id] }; t.output = capTail(t.output + text); d.tools[t.id] = t; return true;
  }
  const a = touchAgent(d, ev.agent_id);
  if (!a) return false;
  const live = { ...a.live };
  const key = kind === 'reasoning' ? 'reasoning' : 'text';
  if (kind !== 'reasoning' && kind !== 'text') return false;
  const off = num(ev.offset);
  // an offset makes a replayed delta idempotent: text before it is kept, the rest is rewritten
  live[key] = off !== undefined && off <= live[key].length ? live[key].slice(0, off) + text : live[key] + text;
  a.live = live;
  return true;
}

function durable(d: RunFold, ev: WorkEvent) {
  const t = ev.type, ts = num(ev.ts), agent = ev.agent_id ?? null;
  switch (t) {
    case 'run_status': {
      const s = str(ev.status);
      if (s) d.run.status = s;
      for (const k of ['error', 'title'] as const) if (ev[k] !== undefined) (d.run as any)[k] = ev[k];
      for (const k of ['started_at', 'finished_at'] as const) if (num(ev[k]) !== undefined) (d.run as any)[k] = ev[k];
      if (s === 'cancelling' || DONE.has(s)) for (const id of Object.keys(d.approvals)) if (!d.approvals[id].decision) d.approvals[id] = { ...d.approvals[id], decision: 'cancelled' };
      if (s === 'cancelling') return;
      if (s === 'failed' && ev.error) d.timeline.push({ k: 'notice', key: `e${ev.id ?? d.timeline.length}`, text: str(ev.error), level: 'bad', ts });
      return;
    }
    case 'plan_updated': {
      const tasks = (ev.tasks ?? ev.plan?.tasks) as TaskRec[] | undefined;
      if (Array.isArray(tasks)) d.tasks = tasks.map((x) => ({ ...x }));
      if (num(ev.version) !== undefined) d.run.plan_version = ev.version;
      return;
    }
    case 'task_status': {
      const id = str(ev.task_id ?? ev.task?.id);
      if (!id) return;
      const patch = { ...(ev.task ?? {}), ...(ev.status ? { status: ev.status } : {}), ...(ev.title ? { title: ev.title } : {}), ...(ev.result_summary ? { result_summary: ev.result_summary } : {}) };
      const i = d.tasks.findIndex((x) => x.id === id);
      if (i >= 0) d.tasks[i] = { ...d.tasks[i], ...patch, id }; else d.tasks.push({ title: id, status: 'pending', ...patch, id });
      return;
    }
    case 'agent_started': case 'agent_status': case 'agent_finished': {
      const src = { ...(ev.agent ?? {}), ...ev };
      const id = str(src.agent_id ?? ev.agent?.id);
      if (!id) return;
      const patch: Partial<AgentRec> = { ...counters(src) };
      for (const k of ['role', 'title', 'model_id', 'model_label', 'task_id', 'result_summary', 'error'] as const) if (src[k] !== undefined && src[k] !== null) (patch as any)[k] = src[k];
      if (src.parent_agent_id !== undefined) patch.parent_agent_id = src.parent_agent_id;
      if (num(src.depth) !== undefined) patch.depth = src.depth;
      if (src.waiting_on !== undefined) patch.waiting_on = src.waiting_on;
      if (src.status) patch.status = src.status;
      else if (t === 'agent_started') patch.status = 'running';
      if (t === 'agent_started' && !d.agents[id]?.started_at) patch.started_at = num(src.started_at) ?? ts ?? null;
      if (t === 'agent_finished') patch.finished_at = num(src.finished_at) ?? ts ?? null;
      upsertAgent(d, id, patch);
      if (t === 'agent_finished') { const a = touchAgent(d, id)!; a.live = { text: '', reasoning: '' }; }
      return;
    }
    case 'step': {
      const a = touchAgent(d, agent);
      const text = str(ev.text ?? ev.content);
      if (a) a.live = { text: '', reasoning: '' };
      if (!text.trim() && !ev.reasoning) return;
      pushItem(d, { k: 'step', key: `s${ev.id ?? `${agent}:${ev.n}`}`, agent_id: agent ?? '', n: num(ev.n), text, reasoning: str(ev.reasoning) || undefined, final: !!ev.final, ts }, isLead(d, agent));
      return;
    }
    case 'tool_call': {
      const id = str(ev.tool_call_id ?? ev.call?.id);
      if (!id) return;
      const known = !!d.tools[id];
      const cur = d.tools[id] ?? { id, agent_id: agent ?? '', tool: '', title: '', status: 'requested', output: '' };
      d.tools[id] = { ...cur, tool: str(ev.tool) || cur.tool, title: str(ev.title ?? ev.summary) || cur.title || str(ev.tool), effect: ev.effect ?? cur.effect,
        args: ev.args ?? cur.args ?? null, status: str(ev.status) || (cur.status === 'requested' ? 'running' : cur.status), risk: ev.risk ?? cur.risk, ts: cur.ts ?? ts };
      if (!known) pushItem(d, { k: 'tool', key: `t${id}`, id, agent_id: agent ?? '' }, isLead(d, agent));
      return;
    }
    case 'tool_result': {
      const id = str(ev.tool_call_id ?? ev.call?.id);
      if (!id) return;
      const known = !!d.tools[id];
      const cur = d.tools[id] ?? { id, agent_id: agent ?? '', tool: str(ev.tool), title: str(ev.title ?? ev.tool), status: 'running', output: '' };
      const out = ev.output ?? ev.output_tail;
      d.tools[id] = { ...cur, status: str(ev.status) || (ev.error ? 'failed' : 'succeeded'), summary: ev.summary ?? cur.summary, error: ev.error ?? cur.error,
        seconds: num(ev.seconds) ?? cur.seconds, exit_code: ev.exit_code ?? cur.exit_code, output: typeof out === 'string' ? capTail(out) : cur.output, diff: ev.diff ?? cur.diff };
      if (!known) pushItem(d, { k: 'tool', key: `t${id}`, id, agent_id: agent ?? '' }, isLead(d, agent));
      return;
    }
    case 'approval_request': {
      const id = str(ev.tool_call_id ?? ev.call?.id);
      if (!id) return;
      const known = !!d.approvals[id];
      d.approvals[id] = { ...(d.approvals[id] ?? {}), id, agent_id: agent ?? '', tool: str(ev.tool), title: str(ev.title ?? ev.summary ?? ev.tool), reason: ev.reason,
        effect: ev.effect, args: ev.args ?? null, risk: ev.risk, elevated: !!(ev.elevated ?? ev.risk), ts };
      if (d.tools[id]) d.tools[id] = { ...d.tools[id], status: 'awaiting_approval' };
      // approvals are always in the main timeline, whichever agent asked: the person must see them
      if (!known) { const it: Item = { k: 'approval', key: `a${id}`, id, agent_id: agent ?? '' }; pushItem(d, it, false); d.timeline.push(it); }
      return;
    }
    case 'approval_resolved': {
      const id = str(ev.tool_call_id ?? ev.call?.id);
      if (!id || !d.approvals[id]) return;
      const dec = str(ev.decision) || 'resolved';
      d.approvals[id] = { ...d.approvals[id], decision: dec, decided_by: ev.decided_by ?? null, note: ev.note };
      if (d.tools[id]) d.tools[id] = { ...d.tools[id], status: dec === 'approve' ? 'approved' : 'denied' };
      return;
    }
    case 'inbox_delivered': {
      const cm = str(ev.client_msg_id);
      if (cm) d.delivered.push(cm);
      pushItem(d, { k: 'inbox', key: `i${ev.id ?? d.timeline.length}`, kind: str(ev.kind) || 'message', text: ev.text, agent_id: agent, ts }, isLead(d, agent));
      return;
    }
    case 'budget': {
      const c = counters(ev);
      if (agent && d.agents[agent]) upsertAgent(d, agent, c); else Object.assign(d.run, c, ev.budget ? { budget: ev.budget } : {});
      return;
    }
    case 'source_added': {
      const s = { ...(ev.source ?? ev) } as SourceRec & Record<string, any>;
      const id = str(s.source_id ?? s.id);
      if (!id || d.sources.some((x) => x.id === id)) return;
      const n = num(s.n) ?? d.sources.length + 1;
      d.sources.push({ id, n, run_id: s.run_id ?? d.run.id, agent_id: s.agent_id ?? agent, url: str(s.url), final_url: s.final_url, title: s.title, site: s.site, kind: s.kind,
        retrieved_at: num(s.retrieved_at) ?? ts, status_code: s.status_code ?? null, content_sha256: s.content_sha256, snippet: s.snippet, meta: s.meta });
      return;
    }
    case 'artifact_added': {
      const a = { ...(ev.artifact ?? ev) } as ArtifactRec & Record<string, any>;
      const id = str(a.artifact_id ?? a.id);
      if (!id || d.artifacts.some((x) => x.id === id)) return;
      d.artifacts.push({ id, title: str(a.title) || id, kind: str(a.kind) || 'other', mime: a.mime, size: num(a.size), run_id: a.run_id ?? d.run.id, workspace_path: a.workspace_path ?? null,
        interactive: !!a.interactive, created_at: num(a.created_at) ?? ts });
      return;
    }
    case 'browser_update': {
      const s = { ...(ev.session ?? {}) } as BrowserSession & Record<string, any>;
      const id = str(s.id ?? ev.browser_id ?? ev.session_id);
      if (!id) return;
      const cur = d.browser[id] ?? { id, url: '', actions: [] };
      const act = ev.action;
      const actions = act ? [...cur.actions, { text: typeof act === 'string' ? act : describeAction(act), ts, url: act?.url }] : cur.actions;
      d.browser[id] = { ...cur, ...s, id, agent_id: s.agent_id ?? cur.agent_id ?? agent, url: str(s.url ?? ev.url) || cur.url, title: s.title ?? ev.title ?? cur.title,
        updated_at: num(s.updated_at) ?? ts ?? cur.updated_at, actions: actions.slice(-200), shot: ev.screenshot ? (cur.shot ?? 0) + 1 : cur.shot ?? 0 };
      return;
    }
    case 'notice': {
      const text = str(ev.text ?? ev.message);
      if (text) pushItem(d, { k: 'notice', key: `n${ev.id ?? d.timeline.length}`, text, level: str(ev.level) || 'info', agent_id: agent, ts }, isLead(d, agent));
      return;
    }
    case 'message': {
      const m = (ev.message ?? ev) as Message & Record<string, any>;
      const content = str(m.content ?? m.text);
      d.final = { id: str(m.message_id ?? m.id) || `final-${d.run.id}`, role: 'assistant', content, run_id: d.run.id, citations: m.citations ?? [], attachments: m.attachments ?? [], created_at: num(m.created_at) ?? ts };
      // the lead's last complete step is the same text: it is the answer now, not a step
      for (let i = d.timeline.length - 1; i >= 0; i--) {
        const it = d.timeline[i];
        if (it.k === 'step' && it.text.trim() === content.trim()) { d.timeline[i] = { ...it, final: true }; break; }
      }
      const lead = leadId(d);
      if (lead) { const a = touchAgent(d, lead)!; a.live = { text: '', reasoning: '' }; }
      return;
    }
    default:
      return; // unknown types are skipped (forward compatible)
  }
}

function describeAction(a: Record<string, any>): string {
  const kind = str(a.action ?? a.kind);
  const target = str(a.selector ?? a.target ?? a.url ?? a.text ?? '');
  const label: Record<string, string> = { goto: 'Opened', click: 'Clicked', type: 'Typed into', press: 'Pressed', scroll: 'Scrolled', back: 'Went back', screenshot: 'Took a screenshot', extract: 'Read the page', wait: 'Waited' };
  return `${label[kind] ?? (kind || 'Action')}${target && kind !== 'screenshot' && kind !== 'back' ? ` ${target}` : ''}`;
}

// ---- reading helpers ----------------------------------------------------------------------------------------------------

const ROLE: Record<string, [string, string]> = {
  lead: ['Lead', 'Lead'], orchestrator: ['Lead', 'Lead'], research: ['Researcher', 'researchers'], researcher: ['Researcher', 'researchers'],
  coding: ['Coder', 'coders'], coder: ['Coder', 'coders'], review: ['Reviewer', 'reviewers'], reviewer: ['Reviewer', 'reviewers'],
  subagent: ['Agent', 'agents'], analyst: ['Analyst', 'analysts'], planner: ['Planner', 'planners'], writer: ['Writer', 'writers']
};
export function roleLabel(role: string, plural = false): string {
  const r = ROLE[role?.toLowerCase?.() ?? ''];
  if (r) return plural ? r[1] : r[0];
  const w = (role || 'agent').replace(/[_-]+/g, ' ');
  return plural ? `${w}s` : w[0].toUpperCase() + w.slice(1);
}

/** "Lead, 3 researchers, 1 coder": who is in the run, from the real tree. */
export function crew(f: RunFold): string {
  const lead = leadId(f);
  const counts = new Map<string, number>();
  for (const id of f.order) { if (id === lead) continue; const r = f.agents[id].role; counts.set(r, (counts.get(r) ?? 0) + 1); }
  const parts = lead ? ['Lead'] : [];
  for (const [r, n] of counts) parts.push(n === 1 ? `1 ${roleLabel(r).toLowerCase()}` : `${n} ${roleLabel(r, true)}`);
  return parts.join(', ');
}

export type TreeNode = { a: AgentView; kids: TreeNode[] };
export type Tree = TreeNode[];
/** The agent tree in start order; children under their parent. An agent whose parent is unknown is shown at the root. */
export function tree(f: RunFold): Tree {
  const by = new Map<string | null, AgentView[]>();
  for (const id of f.order) {
    const a = f.agents[id]; const p = a.parent_agent_id && f.agents[a.parent_agent_id] ? a.parent_agent_id : null;
    by.set(p, [...(by.get(p) ?? []), a]);
  }
  const build = (p: string | null, seen: Set<string>): Tree => (by.get(p) ?? []).filter((a) => !seen.has(a.id)).map((a) => ({ a, kids: build(a.id, new Set([...seen, a.id])) }));
  return build(null, new Set());
}

export const pendingApprovals = (f: RunFold) => Object.values(f.approvals).filter((a) => !a.decision);
export const activeAgents = (f: RunFold) => f.order.map((id) => f.agents[id]).filter((a) => agentActive(a));
export const tokens = (x: { used_tokens_in?: number; used_tokens_out?: number }) => (x.used_tokens_in ?? 0) + (x.used_tokens_out ?? 0);
