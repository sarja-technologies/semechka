// Commands a person runs in the workspace from the Terminal panel (POST workspace/exec, output over GET /exec/{id}/stream).
// Each command is one process in the workspace's sandbox, not an interactive terminal: there is no prompt to answer and no
// full-screen program. The list lives in this tab only (the server keeps no history of a person's own commands for the
// browser to list); what the agents ran comes from the run's own tool calls.
import * as W from './client';
import { follow } from './sse';
import { OUTPUT_CAP } from './fold';

export type Exec = {
  id: string; owner: string; command: string; state: 'starting' | 'running' | 'done' | 'failed' | 'cancelled';
  exit_code?: number | null; output: string; error?: string; started: number; ended?: number;
};

export const term = $state({ execs: [] as Exec[] });
const stops = new Map<string, () => void>();
const keyOf = (o: W.WsOwner) => ('project' in o ? `p:${o.project}` : `c:${o.conversation}`);
export const execsFor = (o: W.WsOwner) => term.execs.filter((x) => x.owner === keyOf(o));

function patch(id: string, p: Partial<Exec>) {
  const i = term.execs.findIndex((x) => x.id === id);
  if (i >= 0) term.execs[i] = { ...term.execs[i], ...p };
}

/** Read one exec-stream frame. The stream sends output chunks and, at the end, the exit code; field names vary between the
 *  exec backends ({text} / {data} / {chunk} / {stdout} / {stderr}), so each is accepted, and nothing else is invented. */
export function readExecFrame(ev: Record<string, any>): { text: string; exit?: number | null; end: boolean; error?: string; lost?: boolean } {
  const text = ['text', 'chunk', 'stdout', 'stderr', 'output'].map((k) => ev[k]).find((v) => typeof v === 'string')
    ?? (typeof ev.data === 'string' ? ev.data : '');
  const exit = typeof ev.exit_code === 'number' ? ev.exit_code : undefined;
  const lost = ev.state === 'lost' || ev.type === 'lost';
  const end = exit !== undefined || lost || ['exit', 'done', 'end', 'finished', 'cancelled'].includes(String(ev.type)) || ev.state === 'done';
  const error = ev.type === 'error' ? String(ev.message ?? ev.error ?? 'The command failed to run.') : lost ? 'The workspace lost this process.' : undefined;
  return { text, exit, end: end || !!error, error };
}

export async function runCommand(o: W.WsOwner, command: string, cwd?: string): Promise<boolean> {
  const tmp = `tmp-${Date.now().toString(36)}`;
  term.execs = [...term.execs, { id: tmp, owner: keyOf(o), command, state: 'starting', output: '', started: Date.now() / 1000 }];
  let id: string;
  try { id = (await W.wsExec(o, command, cwd)).exec_id; }
  catch (e) { patch(tmp, { state: 'failed', error: W.errMsg(e), ended: Date.now() / 1000 }); return false; }
  patch(tmp, { id, state: 'running' });
  let finished = false;
  const stop = follow(W.execStreamUrl(id), (ev) => {
    const f = readExecFrame(ev);
    const cur = term.execs.find((x) => x.id === id);
    if (!cur) return;
    const out = f.text ? (cur.output + f.text).slice(-OUTPUT_CAP) : cur.output;
    if (f.end) {
      finished = true;
      patch(id, { output: out, exit_code: f.exit ?? cur.exit_code ?? null, state: f.error ? 'failed' : cur.state === 'cancelled' ? 'cancelled' : 'done', error: f.error, ended: Date.now() / 1000 });
      queueMicrotask(() => { stops.get(id)?.(); stops.delete(id); });
    } else if (f.text) patch(id, { output: out });
  }, { defaultType: 'output', done: () => finished, onGiveUp: (e) => { finished = true; patch(id, { state: 'failed', error: e.message, ended: Date.now() / 1000 }); } });
  stops.set(id, stop);
  return true;
}

export async function cancelCommand(id: string) {
  try { await W.cancelExec(id); patch(id, { state: 'cancelled' }); return true; }
  catch (e) { patch(id, { error: W.errMsg(e) }); return false; }
}

export function forget(o: W.WsOwner) {
  const k = keyOf(o);
  for (const x of term.execs) if (x.owner === k && x.state !== 'running' && x.state !== 'starting') { stops.get(x.id)?.(); stops.delete(x.id); }
  term.execs = term.execs.filter((x) => x.owner !== k || x.state === 'running' || x.state === 'starting');
}
