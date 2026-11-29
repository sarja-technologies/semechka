// Server-sent events over fetch, resumable. The same discipline as lib/workmode followEvents: resume after the last durable id
// (sent both as ?since= and as the Last-Event-ID header), exponential backoff up to 10 s, give up only on a 4xx that retrying
// cannot fix. Frames without an id (ephemeral token deltas) are passed through but never advance the resume point.
import { ApiError, qs } from '../api';
import type { WorkEvent } from './types';

export type Conn = 'off' | 'connecting' | 'live' | 'retrying';
export type FollowOpts = {
  since?: number;
  /** extra query parameters (focus=<agent ids>) */
  query?: Record<string, string | number | undefined>;
  onState?: (s: Conn) => void;
  onGiveUp?: (e: ApiError) => void;
  /** true once the stream has nothing more to say (a finished run): a closed connection is then not reopened */
  done?: () => boolean;
  /** for streams whose frames carry no type (exec output): the type to give them, and plain-text frames become {text} */
  defaultType?: string;
};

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

/** Follow an SSE URL. Returns a function that stops it for good. */
export function follow(url: string, onEvent: (e: WorkEvent) => void, o: FollowOpts = {}): () => void {
  let stopped = false, ctrl: AbortController | null = null, last = o.since ?? 0, fails = 0;
  const run = async () => {
    while (!stopped) {
      ctrl = new AbortController();
      o.onState?.(fails ? 'retrying' : 'connecting');
      try {
        const r = await fetch(`${url}${qs({ ...(o.query ?? {}), since: last })}`, {
          credentials: 'same-origin', signal: ctrl.signal, headers: { accept: 'text/event-stream', ...(last ? { 'last-event-id': String(last) } : {}) }
        });
        if (!r.ok) {
          const body = await r.json().catch(() => null);
          const err = new ApiError(r.status, body?.detail && typeof body.detail === 'object' ? body.detail : { message: typeof body?.detail === 'string' ? body.detail : r.statusText });
          if (r.status >= 400 && r.status < 500 && r.status !== 408 && r.status !== 429) { o.onState?.('off'); o.onGiveUp?.(err); return; }
          throw err;
        }
        fails = 0; o.onState?.('live');
        const reader = r.body!.getReader(), dec = new TextDecoder();
        let buf = '';
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          buf += dec.decode(value, { stream: true });
          const { out, rest } = frames(buf); buf = rest;
          for (const f of out) {
            const ev = toEvent(f, o.defaultType);
            if (!ev) continue;
            if (typeof ev.id === 'number') { if (ev.id <= last) continue; last = ev.id; }
            onEvent(ev);
          }
        }
      } catch (e: any) {
        if (stopped || e?.name === 'AbortError') return;
      }
      if (stopped) return;
      if (o.done?.()) { o.onState?.('off'); return; }
      fails++; o.onState?.('retrying');
      await new Promise((res) => setTimeout(res, backoff(fails)));
    }
  };
  void run();
  return () => { stopped = true; ctrl?.abort(); o.onState?.('off'); };
}
