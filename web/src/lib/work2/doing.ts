// What an agent says or thinks right now, in its own words: what it is saying, what it is thinking, or the newest words it
// saved. Without any, what it waits for or the tool call it makes. Used by the live line of the conversation and of an agent's
// chat (from the event stream). The sidebars and the panel show a state only and do not use it. Nothing here makes up activity.
import { toolTitle } from './format.ts';
import { plainLine } from '../mdfix.ts';

export type Glance = {
  /** the tool call that runs now */
  call?: { tool: string; args?: Record<string, unknown> | null } | null;
  /** the newest words of its saved steps (what it said, else what it thought) */
  said?: string;
  /** the model call in progress (its newest words only, in lists) */
  live?: { status?: string; reasoning?: string; text?: string; tool?: string; args?: string } | null;
};

/** The string arguments of a tool call the model is still writing (JSON that is not closed yet), and the one being written. */
export function partialArgs(raw: string): { args: Record<string, string>; key: string } {
  const args: Record<string, string> = {};
  let key = '', i = raw.indexOf('{') + 1;
  if (!i) return { args, key };
  const ESC: Record<string, string> = { n: '\n', t: '\t', r: '\r', b: '\b', f: '\f' };
  /** reads a string from its opening quote; `end` is false when the text stops inside it */
  const read = (): { v: string; end: boolean } => {
    let v = '';
    for (i++; i < raw.length; i++) {
      const c = raw[i];
      if (c === '"') { i++; return { v, end: true }; }
      if (c !== '\\') { v += c; continue; }
      const e = raw[++i];
      if (e === undefined) break;
      if (e !== 'u') { v += ESC[e] ?? e; continue; }
      const hex = raw.slice(i + 1, i + 5);
      if (!/^[0-9a-f]{4}$/i.test(hex)) break;
      v += String.fromCharCode(parseInt(hex, 16)); i += 4;
    }
    i = raw.length;
    return { v, end: false };
  };
  while (i < raw.length) {
    while (i < raw.length && /[\s,]/.test(raw[i])) i++;
    if (raw[i] !== '"') break;
    const k = read();
    if (!k.end) break;
    while (i < raw.length && /[\s:]/.test(raw[i])) i++;
    if (i >= raw.length) break;
    if (raw[i] === '"') { const v = read(); args[k.v] = v.v; key = k.v; continue; }
    // a number, true/false, a list or an object: step over it
    for (let depth = 0; i < raw.length; ) {
      const c = raw[i];
      if (c === '"') { read(); continue; }
      if (c === '{' || c === '[') depth++;
      else if (c === '}' || c === ']') { if (!depth) break; depth--; }
      else if (c === ',' && !depth) break;
      i++;
    }
    if (raw[i] === '}') break;
  }
  return { args, key };
}

/** The end of a text that is still growing: its last line, cut at a word. */
export function lastWords(s: string | undefined | null, max = 110): string {
  const line = plainLine((s ?? '').trimEnd().split('\n').pop()?.trim() ?? '');
  if (line.length <= max) return line;
  const cut = line.slice(line.length - max + 1), sp = cut.indexOf(' ');
  return `…${sp >= 0 && sp < 30 ? cut.slice(sp + 1) : cut}`;
}

/** One line for one agent. `helpers`: how many of the agents it started are still working. Without `thinking` it says what
 *  the agent does, never what it thinks (its saved words can be a thought, so they are left out too). */
export function doingText(status: string, g: Glance, helpers = 0, thinking = true): string {
  switch (status) {
    case 'queued': return 'Waiting to start';
    case 'waiting_approval': return 'Needs your approval';
    case 'waiting_children': return helpers ? `Overseeing ${helpers} agent${helpers === 1 ? '' : 's'}` : 'Overseeing its agents';
    case 'waiting_input': return 'Waiting for an answer';
    case 'paused': return 'Paused';
    case 'cancelling': return 'Stopping';
  }
  const l = g.live;
  if (!thinking) {
    if (g.call) return toolTitle(g.call.tool, g.call.args);
    if (l?.tool) return toolTitle(l.tool, partialArgs(l.args ?? '').args);
    return lastWords(l?.text) || l?.status || (!l ? 'Working' : l.reasoning ? 'Thinking' : 'Waiting for the model');
  }
  const words = lastWords(l?.text) || lastWords(l?.reasoning) || l?.status || lastWords(g.said);
  if (words) return words;
  if (g.call) return toolTitle(g.call.tool, g.call.args);
  if (!l) return 'Working';
  return l.tool ? toolTitle(l.tool, partialArgs(l.args ?? '').args) : 'Waiting for the model';
}

/** The orchestrator's line while it waits for the agents it started: named by their topics (the first two of more than
 *  three, then how many more), and "its agents" when none is still active. `names` are the active agents' names. */
export function overseeText(names: string[]): string {
  const n = names.length;
  if (!n) return 'Waiting for its agents to finish';
  const who = n === 1 ? names[0] : n <= 3 ? `${names.slice(0, -1).join(', ')} and ${names[n - 1]}` : `${names[0]} and ${names[1]} and ${n - 2} more`;
  return `Running ${who}, waiting for ${n === 1 ? 'it' : 'them'} to finish`;
}
