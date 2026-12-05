// The pure reducer that turns a run's event stream (PLAN.md 5.1 event types) into what the screen shows: an agent tree keyed by
// agent id, every tool call and approval, the lead's timeline, sources, artifacts, browser sessions and the final answer.
//
// Rules that make it safe to replay: durable events are applied once, in id order (a repeated or older id is ignored, so a
// reconnect or a full replay from since=0 never duplicates anything); ephemeral `delta` frames only ever touch the live buffers
// that the next complete `step` / `tool_result` replaces. Updates are immutable (the store keeps the fold in $state.raw), and a
// batch that changes nothing returns the very same object.
import type { AgentRec, ArtifactRec, BrowserSession, CancelMode, Message, RunRec, SourceRec, TaskRec, UncancellableOp, WorkEvent } from './types';
import { doingText } from './doing.ts';
import { plainWords, toolTitle } from './format.ts';

export const OUTPUT_CAP = 64 * 1024;

/** Strip any inline <think>...</think> or <thinking>...</thinking> tags from text as a client-side privacy safeguard. */
export function stripThink(raw: string): string {
  if (!raw || !raw.includes('<')) return raw;
  let s = raw;
  for (const [op, cl] of [['<think>', '</think>'], ['<thinking>', '</thinking>'], ['<seed:think>', '</seed:think>'], ['<|thought|>', '</|thought|>']]) {
    const pairRe = new RegExp(op.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '[\\s\\S]*?' + cl.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi');
    s = s.replace(pairRe, '');
    const low = s.toLowerCase();
    const clPos = low.indexOf(cl), opPos = low.indexOf(op);
    if (clPos >= 0 && (opPos < 0 || clPos < opPos)) s = s.slice(clPos + cl.length);
    const remOp = s.toLowerCase().indexOf(op);
    if (remOp >= 0) s = s.slice(0, remOp);
  }
  return s;
}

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
  | { k: 'step'; key: string; agent_id: string; n?: number; text: string; reasoning?: string; reasoningSummary?: string; has_reasoning?: boolean; hasReasoning?: boolean; seconds?: number;
      /** the thought kept from the stream is not known to be whole: the saved one replaces it */ partial?: boolean; final?: boolean; ts?: number;
      /** the model's real speed for this reply, when its step event carried one (older steps have none) */ tps?: number; tps_source?: string }
  | { k: 'tool'; key: string; id: string; agent_id: string }
  | { k: 'approval'; key: string; id: string; agent_id: string }
  | { k: 'activity'; key: string; phase: string; label: string; detail?: string; agent_id?: string | null; ts?: number }
  | { k: 'section'; key: string; id: string; heading: string; markdown: string; agent_id?: string | null; ts?: number }
  | { k: 'notice'; key: string; text: string; level: string; agent_id?: string | null; ts?: number }
  | { k: 'inbox'; key: string; kind: string; text?: string; agent_id?: string | null; ts?: number }
  | { k: 'agent_event'; key: string; phase: 'started' | 'finished'; agentId: string; name: string; role: string; iconKey: number | null; status: string; ts?: number; agent_id?: string }
  | { k: 'artifact'; key: string; artifact: ArtifactRec; ts?: number; agent_id?: string };

export type SectionView = { id: string; heading: string; markdown: string; agent_id?: string | null; ts?: number };
export type ActivityEventView = { key: string; phase: string; label: string; detail?: string; agent_id?: string | null; ts?: number };
/** The model call in progress (`on`; `call` counts the attempts at this step) and what it has produced so far; `draft` is a tool call the model is still writing.
 *  `gap`: a piece was missed, so the saved step's own text is read instead of keeping this one. */
export type Live = { text: string; reasoning: string; stdout: string; on: boolean; call: number; status: string; draft: { tool: string; index: number; args: string } | null; gap: boolean };
export const emptyLive = (): Live => ({ text: '', reasoning: '', stdout: '', on: false, call: 0, status: '', draft: null, gap: false });
/** stepTs: when the agent's last complete step was recorded (server clock). */
export type AgentView = AgentRec & { live: Live; items: Item[]; stepTs?: number };
export type BrowserView = BrowserSession & { actions: { text: string; ts?: number; url?: string }[]; shot?: number };

export type RunFold = {
  run: Partial<RunRec> & { id: string };
  lastId: number;
  agents: Record<string, AgentView>;
  order: string[];
  tools: Record<string, ToolView>;
  /** Every tool call ID across orchestrator and subagents in arrival order, for accurate run-level activity grouping. */
  allToolOrder: string[];
  approvals: Record<string, ApprovalView>;
  /** the lead's steps and tool calls, every agent's approvals and run notices, in arrival order */
  timeline: Item[];
  tasks: TaskRec[];
  sources: SourceRec[];
  artifacts: ArtifactRec[];
  sections: SectionView[];
  activities: ActivityEventView[];
  uncancellable: UncancellableOp[];
  wsRev: number;
  browser: Record<string, BrowserView>;
  final: Message | null;
  delivered: string[];
  /** messages the person queued while this run worked (they start the next run; until then they belong to this one) */
  queued: string[];
};

export const DONE = new Set(['succeeded', 'partial_success', 'failed', 'cancelled']);
export const isDone = (f: RunFold) => DONE.has(String(f.run.status ?? ''));
const WAITING = new Set(['waiting_approval', 'waiting_children', 'waiting_input', 'paused', 'queued']);
export const agentActive = (a: { status: string }) => a.status === 'running' || a.status === 'cancelling' || WAITING.has(a.status);

export function emptyRun(id: string): RunFold {
  return {
    run: { id }, lastId: 0, agents: {}, order: [], tools: {}, allToolOrder: [], approvals: {}, timeline: [], tasks: [],
    sources: [], artifacts: [], sections: [], activities: [], uncancellable: [], wsRev: 0, browser: {}, final: null, delivered: [], queued: []
  };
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
const DECIDED = new Set(['approved', 'denied', 'running', 'succeeded', 'failed', 'cancelled', 'interrupted']);
function counters(src: Record<string, any>): Record<string, number> {
  const o: Record<string, number> = {};
  for (const k of COUNTERS) { const v = num(src[k]); if (v !== undefined) o[k] = v; }
  return o;
}

/** Seed (or refresh) the fold from GET /runs/{rid}: run fields, counters, tasks and the agent tree. Events still apply on top. */
/** The measured speed of a run's answer, for the message that is that answer. The server measures the reply that wrote the run's
 *  result, and the one assistant message a run saves is that result: a finished run's snapshot is enough, because older runs in a
 *  chat are never replayed. Once the run's own final message has arrived, it must be this one, by its id (the event cuts a very
 *  long answer, so its text can differ) or by its text. */
export function answerSpeed(f: RunFold | undefined, m: { id: string; role: string; run_id?: string | null; content: string }): number | null {
  if (!f || m.role !== 'assistant' || m.run_id !== f.run.id) return null;
  if (f.final && f.final.id !== m.id && f.final.content.trim() !== m.content.trim()) return null;
  const n = f.run.answer_speed?.tokens_per_s;
  return typeof n === 'number' && Number.isFinite(n) && n > 0 ? n : null;
}

/** How many artifacts a run has saved, as far as the chat knows: the snapshot's count (when it sent one) or the artifacts already
 *  loaded (from the snapshot's records or the live events), whichever is more. A missing count is 0, never a hidden artifact. */
export function savedArtifacts(f: RunFold | undefined): number {
  if (!f) return 0;
  const sent = typeof f.run.artifact_count === 'number' && Number.isFinite(f.run.artifact_count) ? f.run.artifact_count : 0;
  return Math.max(sent, f.artifacts.length);
}

/** One saved artifact of the run (an artifact_added event, or a record of the run's snapshot). Each id is kept once and updated on revision. */
function addArtifact(d: RunFold, raw: unknown, ts: number): { artifact: ArtifactRec; added: boolean } | null {
  const a = { ...((raw ?? {}) as object) } as ArtifactRec & Record<string, any>;
  const id = str(a.artifact_id ?? a.id);
  if (!id) return null;
  const idx = d.artifacts.findIndex((x) => x.id === id);
  const existing = idx >= 0 ? d.artifacts[idx] : null;
  const rec: ArtifactRec = {
    id,
    title: str(a.title) || existing?.title || id,
    kind: str(a.kind) || existing?.kind || 'other',
    mime: a.mime ?? existing?.mime,
    size: num(a.size) ?? existing?.size,
    run_id: a.run_id ?? existing?.run_id ?? d.run.id,
    workspace_path: a.workspace_path !== undefined ? a.workspace_path : (existing?.workspace_path ?? null),
    agent_id: a.agent_id ?? existing?.agent_id ?? null,
    tool_call_id: a.tool_call_id ?? existing?.tool_call_id ?? null,
    step_n: num(a.step_n) ?? existing?.step_n ?? null,
    version_n: num(a.version_n) ?? existing?.version_n,
    interactive: a.interactive !== undefined ? !!a.interactive : !!existing?.interactive,
    created_at: num(a.created_at) ?? existing?.created_at ?? ts
  };
  if (idx >= 0) {
    d.artifacts[idx] = rec;
    return { artifact: rec, added: false };
  }
  d.artifacts.push(rec);
  return { artifact: rec, added: true };
}

export function seed(f: RunFold, r: RunRec): RunFold {
  const d: RunFold = {
    ...f, run: { ...f.run, ...stripRun(r) }, agents: { ...f.agents }, order: f.order.slice(), approvals: { ...f.approvals },
    artifacts: f.artifacts.slice(), uncancellable: Array.isArray(r.uncancellable_ops) ? r.uncancellable_ops.slice() : f.uncancellable.slice()
  };
  // the run's saved artifacts from its snapshot: listed without replaying its events
  for (const x of r.artifacts ?? []) addArtifact(d, x, num(r.finished_at) ?? 0);
  if (num(r.used_tokens_in) !== undefined || num(r.used_tokens_out) !== undefined) d.run.used_tokens = (r.used_tokens_in ?? 0) + (r.used_tokens_out ?? 0);
  for (const a of r.agents ?? []) upsertAgent(d, a.id, flatAgent(a));
  const tasks = r.tasks ?? r.plan?.tasks;
  if (tasks?.length) d.tasks = tasks.map((t) => ({ ...t }));
  // approvals that wait now (the snapshot lists them: a page opened mid-run shows them before the events replay)
  for (const c of r.approvals ?? []) {
    if (!c?.id || d.approvals[c.id]?.decision || DECIDED.has(String(c.status ?? ''))) continue;
    d.approvals[c.id] = { ...(d.approvals[c.id] ?? {}), ...approvalOf(c, c.agent_id ?? ''), ts: num(c.created_at) };
  }
  return d;
}
function stripRun(r: RunRec): Partial<RunRec> {
  const { agents: _a, tasks: _t, plan: _p, approvals: _x, artifacts: _f, ...rest } = r;
  return rest;
}
/** An agent record's counters come nested (used.tokens_in) and flat (used_tokens_in); the flat ones are what the screen reads. */
function flatAgent(a: AgentRec & Record<string, any>): Partial<AgentRec> {
  const u = a.used && typeof a.used === 'object' ? a.used : {};
  const o: Record<string, unknown> = { ...a };
  for (const k of ['tokens_in', 'tokens_out', 'tool_calls', 'model_calls', 'wall_ms'] as const) if (o[`used_${k}`] === undefined && num(u[k]) !== undefined) o[`used_${k}`] = u[k];
  return o as Partial<AgentRec>;
}
function approvalOf(ev: Record<string, any>, agent: string): ApprovalView {
  const tool = str(ev.tool), args = (ev.args && typeof ev.args === 'object' ? ev.args : null) as Record<string, unknown> | null;
  return { id: str(ev.tool_call_id ?? ev.id), agent_id: agent, tool, title: str(ev.title) || toolTitle(tool, args), reason: str(ev.reason ?? ev.approval_reason) || undefined,
    effect: ev.effect, args, risk: ev.risk || undefined, elevated: !!(ev.elevated ?? ev.risk) };
}

function upsertAgent(d: RunFold, id: string, patch: Partial<AgentRec>) {
  const cur = d.agents[id];
  if (!cur) {
    d.agents[id] = { role: 'agent', status: 'queued', ...patch, id, live: emptyLive(), items: [] } as AgentView;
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
/** live frames that say something without any text */
const BARE = new Set(['begin', 'status', 'args']);
const isLead = (d: RunFold, agent: string | null | undefined) => !agent || !d.agents[agent]?.parent_agent_id;

/** Apply a batch of events. Returns `f` itself when nothing in the batch was new. */
export function apply(f: RunFold, events: WorkEvent[]): RunFold {
  let d: RunFold | null = null;
  const draft = () => (d ??= {
    ...f, run: { ...f.run }, agents: { ...f.agents }, order: f.order.slice(), tools: { ...f.tools }, allToolOrder: f.allToolOrder.slice(),
    approvals: { ...f.approvals }, timeline: f.timeline.slice(), tasks: f.tasks.slice(), sources: f.sources.slice(), artifacts: f.artifacts.slice(),
    sections: f.sections.slice(), activities: f.activities.slice(), uncancellable: f.uncancellable.slice(), wsRev: f.wsRev,
    browser: { ...f.browser }, delivered: f.delivered.slice(), queued: f.queued.slice()
  });
  let last = f.lastId;
  for (const ev of events) {
    if (!ev || !ev.type) continue;
    if (ev.type === 'delta') { if (str(ev.text) || BARE.has(str(ev.kind))) delta(draft(), ev); continue; }
    if (typeof ev.id === 'number') { if (ev.id <= last) continue; last = ev.id; }
    durable(draft(), ev);
  }
  if (!d) return f;
  (d as RunFold).lastId = last;
  return d;
}

function delta(d: RunFold, ev: WorkEvent): boolean {
  const kind = str(ev.kind), text = str(ev.text);
  const off = num(ev.offset);
  const mergeText = (cur: string) => (off !== undefined && off <= cur.length ? cur.slice(0, off) + text : cur + text);
  if (kind === 'stdout') {
    let updated = false;
    if (ev.tool_call_id && d.tools[ev.tool_call_id]) {
      const t = { ...d.tools[ev.tool_call_id] };
      t.output = capTail(mergeText(t.output));
      d.tools[t.id] = t;
      updated = true;
    }
    const a = touchAgent(d, ev.agent_id);
    if (a) {
      a.live = { ...a.live, on: true, stdout: capTail(mergeText(a.live.stdout)) };
      updated = true;
    }
    return updated;
  }
  const a = touchAgent(d, ev.agent_id);
  if (!a) return false;
  if (kind !== 'reasoning' && kind !== 'text' && !BARE.has(kind)) return false;
  // The stream sends saved events before buffered deltas, so the last words of a step can arrive after the step itself. The
  // step has them already: shown live, they stayed on screen as a stray fragment until the agent's next step.
  const ts = num(ev.ts);
  if (ts !== undefined && a.stepTs !== undefined && ts <= a.stepTs) return false;
  // a new model call starts from nothing, also when it repeats one that failed
  if (kind === 'begin') { a.live = { ...emptyLive(), on: true, call: a.live.call + 1, status: text }; return true; }
  if (kind === 'status') { a.live = { ...a.live, on: true, status: text }; return true; }
  const live: Live = { ...a.live, on: true, status: '' };
  // an offset makes a replayed delta idempotent: text before it is kept, the rest is rewritten
  const add = (cur: string) => {
    if (off !== undefined && off > cur.length) live.gap = true;
    return mergeText(cur);
  };
  if (kind === 'args') {
    const tool = str(ev.tool), index = num(ev.index) ?? 0, cur = live.draft;
    live.draft = { tool, index, args: add(cur && cur.tool === tool && cur.index === index ? cur.args : '') };
  } else if (kind === 'reasoning') live.reasoning = add(live.reasoning);
  else live.text = stripThink(add(live.text));
  a.live = live;
  return true;
}

function durable(d: RunFold, ev: WorkEvent) {
  const t = ev.type, ts = num(ev.ts), agent = ev.agent_id ?? null;
  switch (t) {
    case 'run_status': {
      const s = str(ev.status);
      // A finished run's replay starts with its old statuses. Applied, they made the run look running again for a moment
      // (and the conversation opened the panel on it), so a status older than the snapshot never undoes a final one.
      const snap = num((d.run as Record<string, unknown>).last_event_id), eid = num(ev.id);
      const stale = DONE.has(str(d.run.status)) && !DONE.has(s) && snap !== undefined && eid !== undefined && eid <= snap;
      if (s && !stale) d.run.status = s;
      for (const k of ['error', 'title', 'cancel_mode', 'graceful_stop'] as const) if (ev[k] !== undefined) (d.run as any)[k] = ev[k];
      if (Array.isArray(ev.uncancellable_ops)) {
        d.run.uncancellable_ops = ev.uncancellable_ops as UncancellableOp[];
        d.uncancellable = ev.uncancellable_ops as UncancellableOp[];
      }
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
      for (const k of ['role', 'title', 'name', 'ui_status', 'model_id', 'model_label', 'task_id', 'result_summary', 'error'] as const) if (src[k] !== undefined && src[k] !== null) (patch as any)[k] = src[k];
      if (typeof src.icon_key === 'number' && Number.isFinite(src.icon_key)) patch.icon_key = src.icon_key;
      if (src.parent_agent_id !== undefined) patch.parent_agent_id = src.parent_agent_id;
      if (num(src.depth) !== undefined) patch.depth = src.depth;
      if (src.waiting_on !== undefined) patch.waiting_on = src.waiting_on;
      if (src.status) patch.status = src.status;
      else if (t === 'agent_started') patch.status = 'running';
      if (t === 'agent_started' && !d.agents[id]?.started_at) patch.started_at = num(src.started_at) ?? ts ?? null;
      if (t === 'agent_finished') patch.finished_at = num(src.finished_at) ?? ts ?? null;
      upsertAgent(d, id, patch);
      if (t === 'agent_finished') { const a = touchAgent(d, id)!; a.live = emptyLive(); }
      if ((t === 'agent_started' || t === 'agent_finished') && d.agents[id]?.parent_agent_id) {
        const ag = d.agents[id];
        const phase = t === 'agent_started' ? 'started' : 'finished';
        const key = `ag:${phase === 'started' ? 's' : 'f'}:${id}`;
        if (!d.timeline.some((x) => x.key === key)) {
          d.timeline.push({
            k: 'agent_event',
            key,
            phase,
            agentId: id,
            name: agentName(ag),
            role: ag.role,
            iconKey: typeof ag.icon_key === 'number' && Number.isFinite(ag.icon_key) ? ag.icon_key : null,
            status: str(ag.ui_status ?? ag.status),
            ts,
            agent_id: id
          });
        }
      }
      return;
    }
    case 'reasoning_summary': {
      if (ev.has_reasoning === false) return;
      const summary = str(ev.reasoning_summary ?? ev.summary ?? ev.text).trim();
      if (!summary) return;
      const n = num(ev.n);
      const seconds = num(ev.seconds);
      const a = touchAgent(d, agent);
      const lead = isLead(d, agent);
      if (n !== undefined && a) {
        const idx = a.items.findLastIndex((it) => it.k === 'step' && it.n === n);
        if (idx >= 0) {
          const prev = a.items[idx] as Extract<Item, { k: 'step' }>;
          a.items = a.items.map((x, j) => (j === idx ? { ...prev, reasoningSummary: summary, has_reasoning: true, hasReasoning: true, seconds: seconds ?? prev.seconds } : x));
          if (lead) {
            const tIdx = d.timeline.findLastIndex((it) => it.k === 'step' && it.agent_id === (agent ?? '') && it.n === n);
            if (tIdx >= 0) {
              const tPrev = d.timeline[tIdx] as Extract<Item, { k: 'step' }>;
              d.timeline[tIdx] = { ...tPrev, reasoningSummary: summary, has_reasoning: true, hasReasoning: true, seconds: seconds ?? tPrev.seconds };
            }
          }
          return;
        }
      }
      pushItem(d, {
        k: 'step',
        key: `s${ev.id ?? `${agent}:${n ?? d.timeline.length}`}`,
        agent_id: agent ?? '',
        n,
        text: '',
        reasoningSummary: summary,
        has_reasoning: true,
        hasReasoning: true,
        seconds,
        ts
      }, lead);
      return;
    }
    case 'step': {
      const a = touchAgent(d, agent);
      const n = num(ev.n);
      const text = stripThink(str(ev.text ?? ev.content));
      const reasoning = str(ev.reasoning) || (a && !a.live.gap ? a.live.reasoning : '');
      const has = !!ev.has_reasoning || !!reasoning;
      const reasoningSummary = has && typeof ev.reasoning_summary === 'string' && ev.reasoning_summary.trim() ? ev.reasoning_summary.trim() : undefined;
      const seconds = num(ev.seconds);
      const partial = !!reasoning && !ev.reasoning && num(ev.reasoning_units) !== reasoning.length;
      if (a) { a.live = emptyLive(); a.stepTs = ts ?? a.stepTs; }
      const lead = isLead(d, agent);
      // If an earlier reasoning_summary event placed a placeholder step for this exact (agent, n), update it in-place chronologically.
      if (n !== undefined && a) {
        const idx = a.items.findLastIndex((it) => it.k === 'step' && it.n === n && !it.text.trim() && !!it.reasoningSummary);
        if (idx >= 0) {
          const prev = a.items[idx] as Extract<Item, { k: 'step' }>;
          const tps = num(ev.tokens_per_s), tps_source = typeof ev.tps_source === 'string' ? ev.tps_source : undefined;
          const merged: Extract<Item, { k: 'step' }> = {
            ...prev,
            text,
            reasoning: reasoning || prev.reasoning,
            reasoningSummary: reasoningSummary ?? prev.reasoningSummary,
            has_reasoning: has || prev.has_reasoning,
            hasReasoning: has || prev.hasReasoning,
            seconds: seconds ?? prev.seconds,
            partial: partial || undefined,
            final: !!ev.final,
            ts: ts ?? prev.ts,
            ...(tps !== undefined && tps > 0 ? { tps, tps_source } : {})
          };
          a.items = a.items.map((x, j) => (j === idx ? merged : x));
          if (lead) {
            const tIdx = d.timeline.findLastIndex((it) => it.k === 'step' && it.key === prev.key);
            if (tIdx >= 0) d.timeline[tIdx] = merged;
          }
          return;
        }
      }
      if (!text.trim() && !has) return;   // a step that only called tools, without a thought: its calls say it all
      const tps = num(ev.tokens_per_s), tps_source = typeof ev.tps_source === 'string' ? ev.tps_source : undefined;
      pushItem(d, {
        k: 'step',
        key: `s${ev.id ?? `${agent}:${n}`}`,
        agent_id: agent ?? '',
        n,
        text,
        reasoning: reasoning || undefined,
        reasoningSummary,
        has_reasoning: has,
        hasReasoning: has,
        seconds,
        partial: partial || undefined,
        final: !!ev.final,
        ts,
        ...(tps !== undefined && tps > 0 ? { tps, tps_source } : {})
      }, lead);
      return;
    }
    case 'tool_call': {
      const id = str(ev.tool_call_id ?? ev.call?.id);
      if (!id) return;
      const known = !!d.tools[id];
      const cur = d.tools[id] ?? { id, agent_id: agent ?? '', tool: '', title: '', status: 'requested', output: '' };
      const tool = str(ev.tool ?? ev.call?.tool) || cur.tool, args = ev.args ?? ev.call?.args ?? cur.args ?? null;
      d.tools[id] = { ...cur, tool, title: str(ev.title) || cur.title || toolTitle(tool, args), effect: ev.effect ?? ev.call?.effect ?? cur.effect,
        args, status: str(ev.status) || (cur.status === 'requested' ? 'running' : cur.status), risk: ev.risk || cur.risk || undefined, ts: cur.ts ?? ts };
      if (!d.allToolOrder.includes(id)) d.allToolOrder.push(id);
      if (!known) pushItem(d, { k: 'tool', key: `t${id}`, id, agent_id: agent ?? '' }, isLead(d, agent));
      return;
    }
    case 'tool_result': {
      const id = str(ev.tool_call_id ?? ev.call?.id);
      if (!id) return;
      const known = !!d.tools[id];
      const cur = d.tools[id] ?? { id, agent_id: agent ?? '', tool: str(ev.tool), title: str(ev.title) || toolTitle(str(ev.tool), null), status: 'running', output: '' };
      const out = ev.output ?? ev.output_tail;
      d.tools[id] = { ...cur, status: str(ev.status) || (ev.error ? 'failed' : 'succeeded'), summary: ev.summary ?? cur.summary, error: ev.error ?? cur.error,
        seconds: num(ev.seconds) ?? cur.seconds, exit_code: ev.exit_code ?? cur.exit_code, output: typeof out === 'string' ? capTail(out) : cur.output, diff: ev.diff ?? cur.diff };
      if (!d.allToolOrder.includes(id)) d.allToolOrder.push(id);
      if (/^(write_file|edit_file|delete_file|create_document|create_spreadsheet|create_presentation|compile_report)$/.test(d.tools[id].tool)) d.wsRev += 1;
      if (!known) pushItem(d, { k: 'tool', key: `t${id}`, id, agent_id: agent ?? '' }, isLead(d, agent));
      return;
    }
    case 'approval_request': {
      const id = str(ev.tool_call_id ?? ev.call?.id);
      if (!id) return;
      const prev = d.approvals[id];
      d.approvals[id] = { ...(prev ?? {}), ...approvalOf(ev, agent ?? prev?.agent_id ?? ''), id, ts, ...(prev?.decision ? { decision: prev.decision } : {}) };
      if (d.tools[id] && !prev?.decision) d.tools[id] = { ...d.tools[id], status: 'awaiting_approval' };
      // approvals are always in the main timeline, whichever agent asked: the person must see them (a snapshot may have
      // listed this one already, without its place in the timeline)
      const key = `a${id}`;
      if (!d.timeline.some((x) => x.key === key)) { const it: Item = { k: 'approval', key, id, agent_id: agent ?? '' }; pushItem(d, it, false); d.timeline.push(it); }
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
      // The flat counters are the agent's; the run's totals are under `run` ({tokens, tool_calls, agents, budget}). Those
      // totals jump while several agents work (measured on one run: 27, 8246, 4204, 216, 8543 ... ending at the true 729),
      // so the screen sums the agents' own counters, which only grow; the finished record equals that sum.
      if (agent) upsertAgent(d, agent, counters(ev));
      const r = ev.run && typeof ev.run === 'object' ? ev.run : null;
      const all = Object.values(d.agents);
      if (all.length) {
        d.run.used_tokens = Math.max(d.run.used_tokens ?? 0, all.reduce((n, a) => n + tokens(a), 0));
        d.run.used_tool_calls = Math.max(d.run.used_tool_calls ?? 0, all.reduce((n, a) => n + (a.used_tool_calls ?? 0), 0));
        d.run.used_agents = Math.max(d.run.used_agents ?? 0, all.length);
      } else if (r) {
        if (num(r.tokens) !== undefined) d.run.used_tokens = r.tokens;
        if (num(r.tool_calls) !== undefined) d.run.used_tool_calls = r.tool_calls;
        if (num(r.agents) !== undefined) d.run.used_agents = r.agents;
      }
      if (r?.budget && typeof r.budget === 'object') d.run.budget = r.budget;
      return;
    }
    case 'source_added': {
      const s = { ...(ev.source ?? ev) } as SourceRec & Record<string, any>;
      const id = str(s.source_id ?? s.id);
      if (!id || d.sources.some((x) => x.id === id)) return;
      const n = num(s.n) ?? d.sources.length + 1;
      d.sources.push({
        id, n, run_id: s.run_id ?? d.run.id, agent_id: s.agent_id ?? agent, url: str(s.url), final_url: s.final_url,
        title: s.title, site: s.site, domain: s.domain, query: s.query, tool_call_id: s.tool_call_id, favicon_url: s.favicon_url,
        kind: s.kind, retrieved_at: num(s.retrieved_at) ?? ts, status_code: s.status_code ?? null, content_sha256: s.content_sha256,
        snippet: s.snippet, meta: s.meta
      });
      return;
    }
    case 'artifact_added':
    case 'artifact_created':
    case 'artifact_updated': {
      const res = addArtifact(d, ev.artifact ?? ev, ts ?? 0);
      d.wsRev += 1;
      if (res) {
        const key = `art:${res.artifact.id}`;
        const idx = d.timeline.findIndex((x) => x.key === key);
        if (idx >= 0) {
          d.timeline[idx] = { k: 'artifact', key, artifact: res.artifact, ts: ts ?? res.artifact.created_at, agent_id: res.artifact.agent_id ?? agent ?? undefined };
        } else if (t !== 'artifact_updated' || res.added) {
          d.timeline.push({ k: 'artifact', key, artifact: res.artifact, ts: ts ?? res.artifact.created_at, agent_id: res.artifact.agent_id ?? agent ?? undefined });
        }
      }
      return;
    }
    case 'workspace_changed': {
      d.wsRev += 1;
      return;
    }
    case 'activity': {
      const label = str(ev.label ?? ev.text);
      if (!label) return;
      const key = `act${ev.id ?? d.activities.length}`;
      const rec: ActivityEventView = { key, phase: str(ev.phase) || 'work', label, detail: str(ev.detail) || undefined, agent_id: agent, ts };
      d.activities.push(rec);
      pushItem(d, { k: 'activity', ...rec }, isLead(d, agent));
      return;
    }
    case 'answer_section': {
      const id = str(ev.section_id ?? ev.id ?? `sec-${d.sections.length + 1}`);
      const heading = str(ev.heading);
      const markdown = stripThink(str(ev.markdown ?? ev.content));
      if (!markdown.trim() && !heading.trim()) return;
      const sec: SectionView = { id, heading, markdown, agent_id: agent, ts };
      const idx = d.sections.findIndex((x) => x.id === id);
      if (idx >= 0) d.sections[idx] = sec; else d.sections.push(sec);
      const key = `sec:${id}`;
      if (!d.timeline.some((x) => x.key === key)) pushItem(d, { k: 'section', key, ...sec }, isLead(d, agent));
      return;
    }
    case 'browser_update': {
      const s = { ...(ev.session ?? {}) } as BrowserSession & Record<string, any>;
      const id = str(s.id ?? ev.browser_id ?? ev.session_id);
      if (!id) return;
      const cur: BrowserView = d.browser[id] ?? { id, url: '', actions: [] };
      const act = ev.action;
      const actions = act ? [...cur.actions, { text: typeof act === 'string' ? act : describeAction(act), ts, url: act?.url }] : cur.actions;
      d.browser[id] = { ...cur, ...s, id, agent_id: s.agent_id ?? cur.agent_id ?? agent, url: str(s.url ?? ev.url) || cur.url, title: s.title ?? ev.title ?? cur.title,
        state: str(s.state ?? ev.state) || cur.state, updated_at: num(s.updated_at) ?? ts ?? cur.updated_at, actions: actions.slice(-200), shot: ev.screenshot ? (cur.shot ?? 0) + 1 : cur.shot ?? 0 };
      return;
    }
    case 'notice': {
      // the server confirms each message sent while the run works; a queued one waits for the next run
      if (ev.kind === 'message_received' && ev.delivery === 'queue' && ev.message_id && !d.queued.includes(str(ev.message_id))) d.queued.push(str(ev.message_id));
      if (ev.kind === 'uncancellable_op') {
        const detail = str(ev.detail ?? ev.text ?? ev.message);
        if (detail && !d.uncancellable.some((u) => u.detail === detail)) d.uncancellable.push({ agent_id: agent, kind: str(ev.tool ?? ev.op_kind) || undefined, detail, ts });
      }
      const text = str(ev.text ?? ev.message);
      if (text) pushItem(d, { k: 'notice', key: `n${ev.id ?? d.timeline.length}`, text, level: str(ev.level) || 'info', agent_id: agent, ts }, isLead(d, agent));
      return;
    }
    case 'message': {
      const m = (ev.message ?? ev) as Message & Record<string, any>;
      const content = stripThink(str(m.content ?? m.text));
      d.final = { id: str(m.message_id ?? m.id) || `final-${d.run.id}`, role: 'assistant', content, run_id: d.run.id, citations: m.citations ?? [], attachments: m.attachments ?? [], created_at: num(m.created_at) ?? ts };
      const norm = (s: string) => s.replace(/\s+/g, ' ').trim();
      const nc = norm(content);
      // the lead's last complete step is the same text: it is the answer now, not a step
      for (let i = d.timeline.length - 1; i >= 0; i--) {
        const it = d.timeline[i];
        if (it.k === 'step' && it.text.trim() && (it.text.trim() === content.trim() || (nc.length > 0 && nc.startsWith(norm(it.text))))) { d.timeline[i] = { ...it, final: true }; break; }
      }
      // the speed of the reply that wrote this answer (backend/semechka/work/runs.py answer_speed); absent when none was measured
      const sp = ev.answer_speed as { tokens_per_s?: unknown; tps_source?: unknown } | undefined;
      if (sp && num(sp.tokens_per_s) !== undefined && (sp.tokens_per_s as number) > 0) d.run.answer_speed = { tokens_per_s: sp.tokens_per_s as number, tps_source: typeof sp.tps_source === 'string' ? sp.tps_source : undefined };
      const lead = leadId(d);
      if (lead) {
        // the agent's own steps mark the answer too (the agent chat shows it as the answer, with its speed)
        const a = touchAgent(d, lead)!; a.live = emptyLive();
        const i = a.items.findLastIndex((it) => it.k === 'step' && it.text.trim() !== '' && (it.text.trim() === content.trim() || (nc.length > 0 && nc.startsWith(norm(it.text)))));
        if (i >= 0) { const it = a.items[i]; a.items = a.items.map((x, j) => (j === i ? { ...it, final: true } : x)); }
      }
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
  lead: ['Orchestrator', 'orchestrators'], orchestrator: ['Orchestrator', 'orchestrators'], research: ['Researcher', 'researchers'], researcher: ['Researcher', 'researchers'],
  coding: ['Coder', 'coders'], coder: ['Coder', 'coders'], review: ['Reviewer', 'reviewers'], reviewer: ['Reviewer', 'reviewers'],
  subagent: ['Agent', 'agents'], analyst: ['Analyst', 'analysts'], planner: ['Planner', 'planners'], writer: ['Writer', 'writers']
};
export function roleLabel(role: string, plural = false): string {
  const r = ROLE[role?.toLowerCase?.() ?? ''];
  if (r) return plural ? r[1] : r[0];
  const w = (role || 'agent').replace(/[_-]+/g, ' ');
  return plural ? `${w}s` : w[0].toUpperCase() + w.slice(1);
}

/** The one name an agent has everywhere: the agent the person talks to is the orchestrator, any other is its task. */
export function agentName(a: { parent_agent_id?: string | null; title?: string | null; name?: string | null; role: string } | null | undefined): string {
  if (!a || !a.parent_agent_id) return 'Orchestrator';
  // a name the model wrote with a bullet in front ('· Research X') shows without it; the saved name is unchanged
  const raw = (a.name || a.title || '').replace(/^[\s·•\u00b7]+/, '');
  return topic(plainWords(raw)) || roleLabel(a.role);
}
/** A title without a label that only numbers its agent ("Wave 1 research A: ..."). The server names new agents without one
 *  (journal.py agent_title); this is for the agents and events saved before it did. */
function topic(title: string): string {
  const cut = title.replace(/^\(?(?:wave|batch)\s*#?(?:\d+|one|two|three|four|five|six)\b\)?[\s,.:|–—-]*/i, '');
  if (cut === title) return title;
  const name = cut.replace(/^(?:research(?:er)?|sub-?agent|agent|helper|worker)\b\s*(?:#?\d+\b|[A-H]\b(?=\s*[:–—-]))?\s*[:–—-]?\s*/i, '');
  return /^[a-z]+(?:\s|$)/.test(name) ? name[0].toUpperCase() + name.slice(1) : name;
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

/** Consecutive tool calls become one entry (`tools`, at the first one), so what an agent thinks and says stays together. */
export function joinTools<T>(rows: T[], toolOf: (row: T) => string | null): { row: T; tools: string[] }[] {
  const out: { row: T; tools: string[] }[] = [];
  for (const row of rows) {
    const id = toolOf(row), prev = out[out.length - 1];
    if (id && prev?.tools.length) prev.tools.push(id);
    else out.push({ row, tools: id ? [id] : [] });
  }
  return out;
}

/** The tool call an agent runs now, if any. */
export function runningCall(f: RunFold, a: AgentView): ToolView | null {
  for (let i = a.items.length - 1; i >= 0; i--) {
    const it = a.items[i], t = it.k === 'tool' ? f.tools[it.id] : null;
    if (t && (t.status === 'running' || t.status === 'approved')) return t;
  }
  return null;
}
/** One line: what this agent says or thinks now (doing.ts). `saved`: its saved words count too (not where they are shown). */
export function doingNow(f: RunFold, a: AgentView, saved = true, thinking = true): string {
  const call = runningCall(f, a), l = a.live;
  const helpers = f.order.filter((id) => f.agents[id].parent_agent_id === a.id && agentActive(f.agents[id])).length;
  let said = '';
  for (let i = saved ? a.items.length - 1 : -1; i >= 0 && !said; i--) { const it = a.items[i]; if (it.k === 'step') said = it.text.trim() || it.reasoning || ''; }
  return doingText(a.status, { call, said, live: l.on ? { status: l.status, reasoning: l.reasoning, text: l.text, tool: l.draft?.tool, args: l.draft?.args } : null }, helpers, thinking);
}

export const pendingApprovals = (f: RunFold) => Object.values(f.approvals).filter((a) => !a.decision);
export const activeAgents = (f: RunFold) => f.order.map((id) => f.agents[id]).filter((a) => agentActive(a));
/** Tokens used: the run's own total when the server sent one (budget events), else input plus output. */
export const tokens = (x: { used_tokens?: number; used_tokens_in?: number; used_tokens_out?: number }) => x.used_tokens ?? (x.used_tokens_in ?? 0) + (x.used_tokens_out ?? 0);
