// What an agent's chat shows as its answer and its Result. The answer is the full text the agent gave: the `result` of its
// last successful `finish` call (kept in full in the call's arguments), else its last saved words. The saved Result is the
// server's copy, which journal.py `clip()` shortens for the parent agents: the first `n - 120` characters, then
// "\n[... N characters cut ...]", where N = length - kept. A Result is only treated as a cut copy of the answer when that
// rule matches exactly; any other text is a different result and is shown. Pure: no DOM, so `node --test` loads it.

/** The end of a shortened copy: the newline, then the count of characters that were left out. */
export const CUT = /\n\[\.\.\. (\d+) characters cut \.\.\.\]$/;

/** A tool call as the chat has it (live from the events, or from the transcript). */
export type CallLike = { id?: string; tool: string; status: string; agent_id?: string; step_n?: number | null; args?: Record<string, unknown> | null };
/** An assistant step of the agent, in order. `text` may be empty (a step that only made tool calls or only thought). */
export type StepLike = { n?: number | null; text: string; tps?: number | null };

export type Answer = {
  text: string;
  /** the step that wrote it (its speed is that reply's speed), or null when no step is known */
  n: number | null;
  /** the speed of that reply, only when the server measured it */
  tps: number | null;
  source: 'finish' | 'message';
  /** the saved words are a shortened copy (only for an answer taken from saved words) */
  shortened: boolean;
};

const OK = new Set(['succeeded', 'done']);
export const sameWords = (a: string, b: string) => a.replace(/\s+/g, ' ').trim() === b.replace(/\s+/g, ' ').trim();

/** The agent's answer: its last successful finish call that has a result, else its last step with words. Failed, denied and
 *  other agents' finish calls never count. */
export function findAnswer(agentId: string, calls: CallLike[], steps: StepLike[]): Answer | null {
  let fin: CallLike | null = null;
  for (const c of calls) {
    if (c.tool !== 'finish' || (c.agent_id ?? agentId) !== agentId || !OK.has(c.status)) continue;
    const r = c.args?.result;
    if (typeof r !== 'string' || !r.trim()) continue;
    if (!fin || (c.step_n ?? -1) >= (fin.step_n ?? -1)) fin = c;   // the latest one
  }
  if (fin) {
    const n = fin.step_n ?? null;
    const step = n == null ? undefined : steps.findLast((x) => x.n === n);
    return { text: fin.args!.result as string, n, tps: step?.tps ?? null, source: 'finish', shortened: false };
  }
  const last = steps.findLast((x) => x.text.trim());
  if (!last) return null;
  return { text: last.text, n: last.n ?? null, tps: last.tps ?? null, source: 'message', shortened: CUT.test(last.text) };
}

export type ResultView = {
  /** the answer, shown once in full (null while there is none) */
  answer: Answer | null;
  /** the saved Result, only when it says something the answer does not (or there is no answer) */
  summary: string | null;
  /** what to say about the Result: its text is a shortened copy */
  note: '' | 'only-shortened' | 'shortened';
};

/** `ready`: the agent's words are known (live, or its transcript has loaded); nothing is said before that. */
export function resultView(answer: Answer | null, saved: string | null | undefined, ready: boolean): ResultView {
  const s = saved ?? '';
  if (!s.trim()) return { answer, summary: null, note: '' };
  const m = CUT.exec(s);
  const cut = !!m;
  if (!answer) {
    if (!ready) return { answer: null, summary: null, note: '' };
    return { answer: null, summary: s, note: cut ? 'only-shortened' : '' };
  }
  if (sameWords(answer.text, s)) return { answer, summary: null, note: '' };
  if (m) {
    const kept = s.slice(0, m.index);
    // the rule: the kept text is the start of the answer, and the count is exactly what was left out
    if (answer.text.startsWith(kept) && answer.text.length === kept.length + Number(m[1])) return { answer, summary: null, note: '' };
  }
  return { answer, summary: s, note: cut ? 'shortened' : '' };
}
