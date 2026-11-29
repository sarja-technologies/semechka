// Pure parts of the Work streams (no browser APIs, no imports at run time), so they are unit-tested under plain node:
// SSE frame splitting, frame-to-event, the reconnect backoff, and reading an exec-stream frame.
import type { WorkEvent } from './types';

/** Backoff after `fails` consecutive failures, in ms: 0.5, 1, 2, 4, 8, then 10 s. */
export const backoff = (fails: number) => Math.min(10_000, 500 * 2 ** Math.min(Math.max(fails - 1, 0), 5));

/** Split a buffer into complete SSE frames; returns the frames and the unfinished rest. */
export function frames(buf: string): { out: { id?: string; event?: string; data: string }[]; rest: string } {
  const out: { id?: string; event?: string; data: string }[] = [];
  buf = buf.replace(/\r\n/g, '\n');
  let i: number;
  while ((i = buf.indexOf('\n\n')) >= 0) {
    const raw = buf.slice(0, i); buf = buf.slice(i + 2);
    let id: string | undefined, event: string | undefined; const data: string[] = [];
    for (const line of raw.split('\n')) {
      if (!line || line.startsWith(':')) continue;               // comment / keep-alive ping
      const c = line.indexOf(':'); const k = c < 0 ? line : line.slice(0, c); const v = c < 0 ? '' : line.slice(c + 1).replace(/^ /, '');
      if (k === 'id') id = v; else if (k === 'event') event = v; else if (k === 'data') data.push(v);
    }
    if (data.length) out.push({ id, event, data: data.join('\n') });
  }
  return { out, rest: buf };
}

/** Turn one frame into an event: the JSON body, with `type` from `event:` and `id` from `id:` when the body omits them. A
 *  nested payload ({data: {...}} or {payload: {...}}) is merged in so readers see one flat object. */
export function toEvent(f: { id?: string; event?: string; data: string }, fallback?: string): WorkEvent | null {
  let body: any;
  try { body = JSON.parse(f.data); } catch { body = fallback ? { text: f.data } : null; }   // a malformed run frame is skipped, never guessed at
  if (fallback && typeof body === 'string') body = { text: body };
  if (!body || typeof body !== 'object') return null;
  for (const k of ['payload', 'data']) if (body[k] && typeof body[k] === 'object' && !Array.isArray(body[k])) body = { ...body[k], ...body, [k]: undefined };
  if (!body.type && f.event) body.type = f.event;
  if (!body.type && fallback) body.type = fallback;
  if (body.id === undefined && f.id && /^\d+$/.test(f.id)) body.id = Number(f.id);
  if (typeof body.id === 'string' && /^\d+$/.test(body.id)) body.id = Number(body.id);
  return body.type ? (body as WorkEvent) : null;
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
