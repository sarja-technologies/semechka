// What a tool row shows as people's text instead of raw output. Pure functions (no DOM), so `node --test` loads them.
// The formats are the server's: fan_in() in backend/semechka/work/runs.py (wait_for), get_result() in tools/core.py.
// Any text that does not match a known format returns null, and the row keeps it exactly as it was (in the <pre>).

const HEAD = /^### (.*) \(task ([a-z0-9][a-z0-9_-]{0,39}), agent (wa_[0-9a-f]{20}|-), ([a-z_]+)(, partial)?\)$/;
const TIMEOUT = '(The wait timed out; unfinished agents keep running. Call wait_for again or continue without them.)';
const CUT = /^\[\.\.\. cut; the full result: get_result\(agent_id='([^'\n]*)'\) \.\.\.\]$/;
export const CUT_TEXT = "Shortened here. The full result is in that agent's chat.";
const NOTHING = ['There was nothing to wait for.', 'There is nothing to wait for: you have no started agents with unreported results.'];
const GET_RESULT = /^([a-z0-9][a-z0-9_-]{0,39}) \(([a-z_]+)\):\n([\s\S]*)$/;
const REF = '(?:wa_[0-9a-f]{20}|[a-z0-9][a-z0-9_-]{0,39})';
const SPAWNED = /^Started task [a-z0-9][a-z0-9_-]{0,39} \(agent (?:wa_[0-9a-f]{20}|not yet created)\)\. (It starts as soon as a slot is free|It starts when its dependencies are done); this call does not wait\. Call wait_for to collect its result\.$/;
const MESSAGED = new RegExp(`^Message delivered to ${REF}; it reads it at its next step \\(it is [a-z_]+\\)\\.$`);
const CANCELLED = new RegExp(`^Cancelled ${REF} and its helpers\\.$`);
const GET_RESULT_STILL = /^([a-z0-9][a-z0-9_-]{0,39}) is still ([a-z_]+); call wait_for to wait for it\.$/;

export interface Part { title: string; key: string; agent: string; status: string; partial: boolean; body: string; cut: boolean }
export interface WaitView { parts: Part[]; timedOut: boolean; note: string }

// A code fence opened by ``` or ~~~ (up to three spaces of indent) and closed by the same character, at least as long.
type Fence = { c: string; n: number } | null;
const OPEN = /^ {0,3}(`{3,}|~{3,})/;
const CLOSE = /^ {0,3}(`{3,}|~{3,})\s*$/;
function fenceAfter(fence: Fence, line: string): Fence {
  if (!fence) {
    const m = OPEN.exec(line);
    return m ? { c: m[1][0], n: m[1].length } : null;
  }
  const m = CLOSE.exec(line);
  return m && m[1][0] === fence.c && m[1].length >= fence.n ? null : fence;
}

/** wait_for's text: parts joined by a blank line, each `### title (task key, agent id, status[, partial])` then its body.
 *  A part starts only at a line that follows a blank line (or the first line) and is not inside a code fence. The server can
 *  cut a long result in the middle of a fence: its own cut note, with this part's agent or key, ends that fence. Returns null
 *  for any text this does not account for, so the caller shows it unchanged. Every line goes into exactly one part (checked). */
export function parseWaitFor(text: string): WaitView | null {
  if (text === 'Waiting.') return { parts: [], timedOut: false, note: 'Waiting for the agents to finish.' };
  if (NOTHING.includes(text)) return { parts: [], timedOut: false, note: 'Nothing to wait for.' };
  if (text === TIMEOUT) return { parts: [], timedOut: true, note: '' };
  const lines = text.split('\n');
  const starts: { m: RegExpMatchArray; raw: string[] }[] = [];
  let fence: Fence = null;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const cur = starts[starts.length - 1];
    if (!cur) {
      const m = i === 0 ? HEAD.exec(line) : null;
      if (!m) return null;
      starts.push({ m, raw: [line] });
      fence = null;
      continue;
    }
    const cutOff = fence && i > 1 ? CUT.exec(lines[i - 2]) : null;
    const ended = !fence || (!!cutOff && cutOff[1] === (cur.m[3] === '-' ? cur.m[2] : cur.m[3]));
    const m = ended && lines[i - 1] === '' ? HEAD.exec(line) : null;
    if (m) { starts.push({ m, raw: [line] }); fence = null; continue; }
    cur.raw.push(line);
    fence = fenceAfter(fence, line);
  }
  // every line went into exactly one part: the parts give back the whole text
  if (starts.flatMap((s) => s.raw).join('\n') !== text) return null;

  let timedOut = false;
  const parts: Part[] = starts.map((s, idx) => {
    let body = s.raw.slice(1);
    // the blank line before the next part is the separator, not part of this body
    if (idx < starts.length - 1) body = body.slice(0, -1);
    else if (body.length >= 2 && body[body.length - 1] === TIMEOUT && body[body.length - 2] === '') {
      body = body.slice(0, -2);
      timedOut = true;
    }
    let cut = false;
    if (body.length && CUT.test(body[body.length - 1])) { body = body.slice(0, -1); cut = true; }   // the row says so below the body, never inside it
    const [, title, key, agent, status, partial] = s.m;
    let text2 = body.join('\n');
    if (text2 === `Still ${status}.`) text2 = '';
    return { title, key, agent, status, partial: !!partial, body: text2, cut };
  });
  return { parts, timedOut, note: '' };
}

/** get_result's text: `key (status):` then the result, or the still-running sentence. Null for anything else. */
export function parseGetResult(text: string): { status: string; body: string } | null {
  const m = GET_RESULT.exec(text);
  if (m) return { status: m[2], body: m[3] };
  const s = GET_RESULT_STILL.exec(text);
  if (s) return { status: s[2], body: '' };
  return null;
}

/** The confirmation of a call that only names an internal ID or key, as a sentence without it. Null for anything else. */
export function confirmation(tool: string, text: string): string | null {
  if (tool === 'spawn_agent') { const m = SPAWNED.exec(text); return m ? `${m[1]}.` : null; }
  if (tool === 'message_agent') return MESSAGED.test(text) ? 'Message delivered. The agent reads it at its next step.' : null;
  if (tool === 'cancel_agent') return CANCELLED.test(text) ? 'The agent and its helpers were stopped.' : null;
  return null;
}

/** A finished call's label, from the server's summary: the title an agent gave something reads as its name. */
export function summaryLabel(tool: string, summary: string, title: (t: string) => string): string {
  const m = tool === 'publish_artifact' ? /^(Published )([\s\S]*?)( \(already published\))?$/.exec(summary)
    : tool === 'compile_report' ? /^(Compiled report ")([\s\S]*)(" \(\d+ sources\))$/.exec(summary) : null;
  return m ? `${m[1]}${title(m[2])}${m[3] ?? ''}` : summary;
}

// Arguments that people write for people or for each other: shown as Markdown.
export function personArgs(tool: string, args: Record<string, unknown>): string[] {
  switch (tool) {
    case 'spawn_agent': return ['brief'];        // the helper's brief
    case 'message_agent': return ['text'];
    case 'finish': return ['result'];
    case 'remember': return ['text'];
    case 'propose_decision': return ['decision', 'rationale'];
    case 'plan_revise': return ['notes'];
    case 'compile_report': return ['markdown'];  // the whole body; `sections` stays as JSON
    case 'publish_artifact': {
      if (args.kind !== 'report' && args.kind !== 'document') return [];
      const mime = args.mime;
      const missing = mime === undefined || mime === null || mime === '';
      const plain = typeof mime === 'string' ? mime.split(';')[0].trim().toLowerCase() : '';
      return missing || plain === 'text/markdown' ? ['content'] : [];
    }
    default: return [];
  }
}

export interface ListItem { title: string; after: string[]; body: string }
/** A plan's tasks and a report's sections as titles and text. A task's `depends_on` keys become those tasks' titles. Null when
 *  anything is in another shape, so the caller shows the list exactly as it is and nothing is lost. */
export function listArg(tool: string, key: string, v: unknown): ListItem[] | null {
  if (!Array.isArray(v) || !v.length) return null;
  const plan = tool === 'plan_revise' && key === 'tasks', report = tool === 'compile_report' && key === 'sections';
  if (!plan && !report) return null;
  const known = plan ? ['key', 'title', 'brief', 'role', 'depends_on'] : ['heading', 'markdown'];
  const rows = v as Record<string, unknown>[];
  if (!rows.every((r) => r && typeof r === 'object' && !Array.isArray(r) && Object.keys(r).every((k) => known.includes(k)))) return null;
  if (report) {
    if (!rows.every((r) => typeof r.markdown === 'string' && (r.heading === undefined || typeof r.heading === 'string'))) return null;
    return rows.map((r) => ({ title: (r.heading as string) ?? '', after: [], body: r.markdown as string }));
  }
  const str = (x: unknown) => x === undefined || typeof x === 'string';
  if (!rows.every((r) => typeof r.title === 'string' && typeof r.brief === 'string' && str(r.key) && str(r.role)
    && (r.depends_on === undefined || (Array.isArray(r.depends_on) && r.depends_on.every((d) => typeof d === 'string'))))) return null;
  const norm = (k: string) => k.trim().toLowerCase();
  const titles = new Map(rows.map((r, i) => [norm((r.key as string) || `t${i + 1}`), r.title as string]));
  const out: ListItem[] = [];
  for (const r of rows) {
    const after = ((r.depends_on as string[]) ?? []).map((d) => titles.get(norm(d)));
    if (after.includes(undefined)) return null;   // it waits for a task that is not in this list
    out.push({ title: r.title as string, after: after as string[], body: r.brief as string });
  }
  return out;
}

// Arguments that only hold internal IDs or task keys, for the orchestration tools only.
const ORCH_HIDDEN: Record<string, string[]> = {
  spawn_agent: ['key', 'depends_on'],
  wait_for: ['ids', 'agents'],
  get_result: ['id', 'agent_id'],
  message_agent: ['agent_id'],
  cancel_agent: ['agent_id'],
};
export function hiddenArgs(tool: string): string[] {
  return ORCH_HIDDEN[tool] ?? [];
}
