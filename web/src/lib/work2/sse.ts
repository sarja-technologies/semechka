// Server-sent events over fetch, resumable. The same discipline as lib/workmode followEvents: resume after the last durable id
// (sent both as ?since= and as the Last-Event-ID header), exponential backoff up to 10 s, give up only on a 4xx that retrying
// cannot fix. Frames without an id (ephemeral token deltas) are passed through but never advance the resume point.
import { ApiError, qs } from '../api';
import type { WorkEvent } from './types';
import { backoff, frames, toEvent } from './frames';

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

export { backoff, frames, toEvent } from './frames';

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
