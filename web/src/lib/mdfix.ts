// Markdown helpers (no DOM, no highlighting). marked itself is set up in markdown-setup.ts; this file holds the pieces both the
// answers and the typed text use: one shared way to find code (`scanCode`), the marks marked must not pair up (`maskWordMarks`),
// the loose bold rule (`lenientBold`), escaping of typed text (`protectUserText`), and the streaming helpers.
// Rule for answers and files: the text is not rewritten before marked reads it, so marked decides what is code.

import type { Token } from 'marked';

const BOM = /^\uFEFF/;
const LOOSE_MAX = 200;
const LOOSE_WINDOW = 64;
const START_WINDOW = 512;

/** The marked options of the two renderers in markdown-setup.ts (answers and typed messages). */
export const MD_OPTIONS = { gfm: true, breaks: false } as const;
export const USER_MD_OPTIONS = { gfm: true, breaks: true } as const;

/** Nesting of marked's emphasis, strong and link parsing: loose bold is only a top-level rule. Set by markdown-setup.ts. */
export const nesting = { depth: 0 };

// ---- the one way to find code -------------------------------------------------------------------------------------------------

/** A line without its container marks: indentation, quote markers and list markers (with their spaces) removed. */
function contentOf(line: string): string {
  let s = line.replace(/^[ \t]+/, '');
  for (;;) {
    const m = /^(?:>[ \t]?|[-*+][ \t]+|\d{1,9}[.)][ \t]+)/.exec(s);
    if (!m) return s;
    s = s.slice(m[0].length).replace(/^[ \t]+/, '');
  }
}

/** Width of the indentation (a tab counts to the next multiple of four). */
function indentOf(line: string): number {
  let w = 0;
  for (const ch of line) {
    if (ch === ' ') w++;
    else if (ch === '\t') w += 4 - (w % 4);
    else break;
  }
  return w;
}

const FENCE_OPEN = /^(`{3,}|~{3,})(.*)$/;
const FENCE_CLOSE = /^(`{3,}|~{3,})[ \t]*$/;
const LIST_START = /^(?:[-*+]|\d{1,9}[.)])[ \t]/;

export interface CodeScan {
  /** For each line: the whole line is code (fenced block lines, indented code). */
  inCode: boolean[];
  /** The text ends inside a fenced block that is not closed yet. */
  openFence: boolean;
}

/** Finds the lines of fenced and indented code, the way marked reads a block: a fence may be indented by any amount inside a list
 *  item or quote (where its indentation is relative to the item), and may follow a list marker or a quote marker. Indented code
 *  (four spaces or a tab after a blank line, outside a list) counts too. Used by every part of the clean-up, so they agree. */
export function scanCode(lines: string[]): CodeScan {
  const inCode: boolean[] = [];
  let fence: { ch: string; n: number } | null = null;
  let prevBlank = true, indented = false, inList = false;
  for (const line of lines) {
    if (fence) {
      const m = FENCE_CLOSE.exec(contentOf(line));
      inCode.push(true);
      if (m && m[1][0] === fence.ch && m[1].length >= fence.n) fence = null;
      prevBlank = false;
      continue;
    }
    const w = indentOf(line);
    const c = contentOf(line);
    // four spaces open a fence only inside a list item; elsewhere they are indented code
    const f = (w < 4 || inList) ? FENCE_OPEN.exec(c) : null;
    if (f && !(f[1][0] === '`' && f[2].includes('`'))) {
      if (w === 0) inList = false;   // a fence at column 0 ends the list, as in marked
      fence = { ch: f[1][0], n: f[1].length };
      inCode.push(true); prevBlank = false; indented = false;
      continue;
    }
    if (line.trim() === '') { inCode.push(false); prevBlank = true; continue; }
    if (w >= 4 && !inList && (prevBlank || indented)) { inCode.push(true); indented = true; prevBlank = false; continue; }
    indented = false;
    inCode.push(false);
    prevBlank = false;
    if (w <= 3 && LIST_START.test(line.replace(/^[ \t]+/, ''))) inList = true;
    else if (w === 0) inList = false;
  }
  return { inCode, openFence: fence !== null };
}

/** The code spans of one line: a run of backticks closed by a run of the same length on the same line. Returns [start, end). */
export function lineCodeSpans(line: string): [number, number][] {
  const out: [number, number][] = [];
  let i = 0;
  while (i < line.length) {
    if (line[i] !== '`') { i++; continue; }
    const end = codeSpanEnd(line, i);
    if (end > 0) { out.push([i, end]); i = end; }
    else { while (line[i] === '`') i++; }
  }
  return out;
}

/** End of the code span that starts at `i` (a run of backticks closed by a run of the same length), or -1 when it is not closed. */
function codeSpanEnd(s: string, i: number): number {
  let n = 0;
  while (s[i + n] === '`') n++;
  for (let j = i + n; j < s.length;) {
    if (s[j] !== '`') { j++; continue; }
    let m = 0;
    while (s[j + m] === '`') m++;
    if (m === n) return j + m;
    j += m;
  }
  return -1;
}

/** The text with every character of code replaced by a neutral mark of the same length (line breaks kept). */
export function codeMask(text: string): { masked: string; openFence: boolean } {
  const lines = text.split('\n');
  const scan = scanCode(lines);
  const out = lines.map((line, i) => {
    if (scan.inCode[i]) return '\u0001'.repeat(line.length);
    let r = line;
    for (const [a, b] of lineCodeSpans(line).reverse()) r = r.slice(0, a) + '\u0001'.repeat(b - a) + r.slice(b);
    return r;
  });
  return { masked: out.join('\n'), openFence: scan.openFence };
}

/** True when every fenced block in `lines` is closed (so the lines can stand on their own as Markdown). */
function fencesClosed(lines: string[]): boolean {
  return !scanCode(lines).openFence;
}

// ---- marks marked must not pair up -----------------------------------------------------------------------------------------

/** Scripts written without spaces between words: a letter there is a word boundary, so a star next to it is not inside a word. Same
 *  code point ranges in mdtext.py (BOUNDARY_RANGES). */
const BOUNDARY_RANGES: [number, number][] = [
  [0x1000, 0x109f], [0x0e00, 0x0eff], [0x1780, 0x17ff], [0x3040, 0x30ff], [0x31f0, 0x31ff], [0xff66, 0xff9d],
  [0x3400, 0x4dbf], [0x4e00, 0x9fff], [0xf900, 0xfaff], [0x20000, 0x2ffff],
];
export const isBoundaryChar = (c: string): boolean => {
  const cp = c.codePointAt(0) ?? 0;
  return BOUNDARY_RANGES.some(([a, b]) => cp >= a && cp <= b);
};
/** The whole character (one or two UTF-16 units) that ends just before index i / starts at index j. */
const charBeforeCp = (s: string, i: number): string => {
  if (i <= 0) return '';
  const lo = s.charCodeAt(i - 1);
  if (lo >= 0xdc00 && lo <= 0xdfff && i >= 2) {
    const hi = s.charCodeAt(i - 2);
    if (hi >= 0xd800 && hi <= 0xdbff) return s.slice(i - 2, i);
  }
  return s.charAt(i - 1);
};
const charAtCp = (s: string, j: number): string => (j < s.length ? String.fromCodePoint(s.codePointAt(j) ?? 0) : '');
const wordy = (c: string) => c !== '' && /[\p{L}\p{N}]/u.test(c) && !isBoundaryChar(c);
const letterish = (c: string) => c !== '' && /[\p{L}\p{N}]/u.test(c);
const isDigit = (c: string) => c !== '' && /[0-9]/.test(c);
const ATOM_NUMBER = /^[0-9]+(\.[0-9]+)?$/;
const ATOM_LETTER = /^[A-Za-z\u0370-\u03ff]$/;
/** An atom: a whole neighbouring word that is only a number (decimals count) or a single ASCII or Greek letter. */
export const isAtom = (w: string): boolean => ATOM_NUMBER.test(w) || ATOM_LETTER.test(w);

/** The whole word that ends just before index `s` (a decimal point between digits belongs to the word). */
function wordBefore(n: string, s: number): string {
  let k = s;
  while (k > 0) {
    const c = charBeforeCp(n, k);
    if (wordy(c)) { k -= c.length; continue; }
    if (c === '.' && k >= 2 && isDigit(n[k - 2]) && isDigit(n[k] ?? '')) { k--; continue; }
    break;
  }
  return n.slice(k, s);
}
/** The whole word that starts at index `e`. */
function wordAfter(n: string, e: number): string {
  let k = e;
  while (k < n.length) {
    const c = charAtCp(n, k);
    if (wordy(c)) { k += c.length; continue; }
    if (c === '.' && k > e && isDigit(n[k - 1]) && isDigit(n[k + 1] ?? '')) { k++; continue; }
    break;
  }
  return n.slice(e, k);
}

/** THE rule for every run of stars (answers, files, live text, typed text and titles all use it). A run with a word character on both
 *  sides is "inside". A single star never opens an inside run (it is usually multiplication). Two stars open an inside run only when
 *  neither neighbouring word is an atom. An inside run closes the nearest open run of the same length when the text between them is a
 *  single word without spaces, or when its neighbouring words are not both atoms. Inside runs that do not pair are hidden (shown as
 *  typed). Other runs are left to marked (`pairs` says which runs pair up, for titles). A backslash-escaped star is not a run; a run
 *  followed by a slash and preceded by one is a path (src/**\/x), so it is not counted. */
export function scanStars(n: string): { hide: [number, number][]; pairs: { a: number; b: number; len: number }[]; open: { s: number; len: number }[] } {
  type Run = { s: number; e: number; len: number; inside: boolean };
  const runs: Run[] = [];
  const byLen = new Map<number, number[]>();   // runs that could open and are not closed yet, one list per length (top = nearest)
  const openSet = new Set<number>();
  const pairs: { a: number; b: number; len: number }[] = [];
  const paired = new Set<number>();
  for (let i = 0; i < n.length;) {
    if (n[i] !== '*') { i++; continue; }
    let j = i;
    while (n[j] === '*') j++;
    if (i > 0 && n[i - 1] === '\\') { i = j; continue; }
    const prev = charBeforeCp(n, i), next = charAtCp(n, j), len = j - i;
    const r: Run = { s: i, e: j, len, inside: wordy(prev) && wordy(next) };
    const idx = runs.length;
    runs.push(r);
    if (!(prev === '/' && next === '/')) {
      let closed = false;
      const list = byLen.get(len);
      if (list && list.length) {   // the nearest open run of the same length only
        const k = list[list.length - 1];
        const o = runs[k];
        const between = n.slice(o.e, i);
        const canClose = r.inside
          ? (between !== '' && !/\s/.test(between) && !between.includes('*')) || !(isAtom(wordBefore(n, i)) && isAtom(wordAfter(n, j)))
          : !blankAt(prev) && (len > 1 || wordy(prev));
        if (canClose) {
          pairs.push({ a: o.s, b: i, len });
          paired.add(k);
          paired.add(idx);
          list.pop();
          openSet.delete(k);
          closed = true;
        }
      }
      if (!closed) {
        let opens = false;
        if (r.inside) opens = len === 2 && !isAtom(wordBefore(n, i)) && !isAtom(wordAfter(n, j));
        else opens = !blankAt(next) && (blankAt(prev) || punct(prev) || isBoundaryChar(prev)) && (len > 1 || wordy(next));
        if (opens) {
          openSet.add(idx);
          if (list) list.push(idx); else byLen.set(len, [idx]);
        }
      }
    }
    i = j;
  }
  const hide: [number, number][] = runs.filter((r, k) => r.inside && !paired.has(k)).map((r) => [r.s, r.e]);
  const open = [...openSet].sort((x, y) => x - y).map((k) => ({ s: runs[k].s, len: runs[k].len }));
  return { hide, pairs, open };
}
const blankAt = (c: string) => c === '' || /\s/.test(c);
const NAME = /__[^\s_`]+__/y;

/** The text marked's emphasis rules see (the emStrongMask hook): same length, with every mark that must stay as typed replaced by a
 *  letter, so it can neither open nor close emphasis. Kept: a star between two letters or digits (2*x*y, x**2), a double underscore
 *  name (__init__, obj.__class__) and a single underscore that is not emphasis (snake_case, ^_^, ;_;, T_T). Code is already masked
 *  by marked. Bold and italic at word boundaries are left to marked. */
export function maskWordMarks(n: string): string {
  const out = n.split('');
  const hide = (a: number, b: number) => { for (let k = a; k < b; k++) out[k] = 'x'; };
  for (const [a, b] of scanStars(n).hide) hide(a, b);
  let i = 0;
  while (i < n.length) {
    const c = n[i];
    if (c !== '*' && c !== '_') { i++; continue; }
    let j = i;
    while (n[j] === c) j++;
    const m = j - i;
    const prev = i > 0 ? n[i - 1] : '', next = n[j] ?? '';
    if (c === '*') {
      // outside a word: a single star that neither opens nor closes is hidden (as before); the rest is marked's
      if (m === 1 && prev !== '\\' && !(wordy(prev) && wordy(next))) {
        const opens = !blankAt(next) && (blankAt(prev) || isBoundaryChar(prev) || '([{"\''.includes(prev));
        const closes = (letterish(prev) || isBoundaryChar(prev)) && (blankAt(next) || '.,;:!?)]}"\''.includes(next) || isBoundaryChar(next));
        if (!opens && !closes) hide(i, j);
      }
    } else if (m === 2) {
      NAME.lastIndex = i;
      if (NAME.test(n)) {
        const close = NAME.lastIndex - 2;
        hide(i, i + 2); hide(close, close + 2);
        i = NAME.lastIndex; continue;
      }
    } else if (m === 1 && prev !== '\\') {
      if (wordy(prev) && wordy(next)) hide(i, j);
      else {
        const opens = !blankAt(next) && (blankAt(prev) || '([{"\''.includes(prev));
        const closes = wordy(prev) && (blankAt(next) || '.,;:!?)]}"\''.includes(next));
        if (!opens && !closes) hide(i, j);
      }
    }
    i = j;
  }
  return out.join('');
}

// ---- loose bold --------------------------------------------------------------------------------------------------------------

/** Brackets in a run must balance, so a closing mark inside a bracket pair cannot end a bold run that started outside it. */
function balanced(s: string): boolean {
  const pairs: Record<string, string> = { ')': '(', ']': '[', '}': '{' };
  const stack: string[] = [];
  for (const ch of s) {
    if ('([{'.includes(ch)) stack.push(ch);
    else if (pairs[ch]) { if (stack.pop() !== pairs[ch]) return false; }
  }
  return stack.length === 0;
}

/** Before a loose opener: the start of the paragraph, list item, heading or table cell, a new line inside the paragraph, or a space
 *  after list marks, a quote, a heading, a table bar or ":(.!?". `atStart` is true when nothing but spaces precede it. */
function looseOpenerOk(before: string, atStart: boolean): boolean {
  return atStart || /\n[ \t]*$/.test(before) || /\|\s*$/.test(before) || /[:(.!?]\s*$/.test(before);
}

/** A bold run for marked's inline rule (see lenientBold). Two shapes: normal bold, which the renderer's own rule refuses (**Price:**12),
 *  and loose bold with a space just inside the stars ("** bold **", "**bold **", "** bold**"). Loose bold needs: one line, a letter,
 *  at most 200 characters, no backtick, balanced brackets, the opening stars where looseOpenerOk allows, a closing star followed by
 *  the end, a space or punctuation, and, for a space before the closing stars, an opener at the start or after a space or opening
 *  punctuation. Nested text (inside bold, italics or a link) is never loose. `before` is the text before the stars. */
/** `before` is the text before the run, or a function that returns it: it is read only for a loose run (text with a space at an edge). */
export function matchLenientBold(src: string, before: string | (() => string) = '', nested = false, atStart?: boolean): { raw: string; text: string } | undefined {
  if (src.charAt(0) !== '*' || src.charAt(1) !== '*') return undefined;
  const q = src.indexOf('**', 2);
  if (q < 0 || src.charAt(q + 2) === '*') return undefined;   // three stars: marked's own rule reads them
  const text = src.slice(2, q);
  if (text.includes('\n')) return undefined;
  const lead = /^\s/.test(text), trail = /\s$/.test(text);
  if (lead || trail) {
    if (nested || !text.trim() || text.length > LOOSE_MAX || !/\p{L}/u.test(text)) return undefined;
    if (text.includes('`') || !balanced(text)) return undefined;
    const b = typeof before === 'function' ? before() : before;
    const start = atStart ?? b.trim() === '';
    if (lead && !looseOpenerOk(b, start)) return undefined;
    if (trail && !(start || /[\s(\[{"'“‘«]$/.test(b))) return undefined;
    const after = src.charAt(q + 2);
    if (after && !/\s/.test(after) && !/\p{P}/u.test(after)) return undefined;
    return { raw: src.slice(0, q + 2), text: text.trim() };
  }
  // normal bold that the renderer refuses
  if (/[*\d]/.test(text.charAt(0)) || text.endsWith('*')) return undefined;
  if (!balanced(text)) return undefined;   // print(**options) is not bold up to the next pair of stars
  const after = src.charAt(q + 2);
  if (after && /[\p{L}\p{N}]/u.test(after) && !/\p{P}/u.test(text.slice(-1))) return undefined;
  return { raw: src.slice(0, q + 2), text };
}

function beforeText(tokens: Token[]): string {
  let s = '';
  // only the last LOOSE_WINDOW characters of each token: a long text token (marked merges plain text) must not be copied whole
  for (let k = tokens.length - 1; k >= 0 && s.length < LOOSE_WINDOW; k--) { const r = tokens[k].raw ?? ''; s = r.slice(-LOOSE_WINDOW) + s; }
  return s.slice(-LOOSE_WINDOW);
}

/** The remaining text marked passed to lenientBold for each token list, one step earlier (see its tokenizer). */
const remainderSeen = new WeakMap<Token[], string>();

/** A marked inline extension: a bold run that `matchLenientBold` accepts is strong text. It reads the tokens before it (so it knows
 *  whether it is at the start of a paragraph, list item, heading or cell, or after a new line) and is off inside nested text. */
export const lenientBold = {
  name: 'strong', level: 'inline' as const,
  start(src: string) { const i = src.slice(0, START_WINDOW).indexOf('**'); return i < 0 ? undefined : i; },
  tokenizer(this: { lexer: { inlineTokens(t: string): Token[] } }, src: string, tokens: Token[] = []) {
    const seenBefore = remainderSeen.get(tokens);   // the text marked had before this step, for this token list
    remainderSeen.set(tokens, src);
    if (src.charCodeAt(0) !== 42 || src.charCodeAt(1) !== 42) return undefined;   // only at "**"; cheap on every token
    // the character before the run is the last one marked consumed in the previous step: read from the remaining text, not from the
    // token's raw (that string is appended to on every text step, so reading it each time copied the whole paragraph: quadratic)
    let prev = '';
    if (seenBefore !== undefined) {
      const k = seenBefore.length - src.length;
      if (k > 0) prev = charBeforeCp(seenBefore, k);
    } else if (tokens.length) {
      const raw = tokens[tokens.length - 1].raw ?? '';
      prev = charBeforeCp(raw, raw.length);
    }
    if (wordy(prev) && wordy(charAtCp(src, 2))) return undefined;   // inside a word: scanStars decides
    const m = matchLenientBold(src, () => beforeText(tokens), nesting.depth > 0);
    if (!m) return undefined;
    nesting.depth++;
    try {
      return { type: 'strong', raw: m.raw, text: m.text, tokens: this.lexer.inlineTokens(m.text) };
    } finally { nesting.depth--; }
  }
};

/** Document level, for a whole file in a viewer: a byte order mark, a file indented by four spaces throughout, a file that is
 *  one markdown fence around everything (its inner fences must be closed), and literal "\n" text standing for line breaks in a
 *  file with no real ones (text inside inline code is left as it is). */
export function documentMarkdown(src: string): string {
  let lines = (src ?? '').replace(BOM, '').split('\n');
  const body = lines.filter((l) => l.trim() !== '');
  if (body.length && body.every((l) => /^( {4}|\t)/.test(l))) lines = lines.map((l) => l.replace(/^( {4}|\t)/, ''));
  const first = lines.findIndex((l) => l.trim() !== '');
  let last = lines.length - 1;
  while (last > first && lines[last].trim() === '') last--;
  if (first >= 0 && last > first && /^```(md|markdown)\s*$/i.test(lines[first]) && /^```\s*$/.test(lines[last])) {
    const inner = lines.slice(first + 1, last);
    if (fencesClosed(inner)) lines = inner;
  }
  let s = lines.join('\n');
  const hasRealFence = lines.some((l) => /^ {0,3}`{3}/.test(l));
  if (lines.length <= 2 && !hasRealFence && (s.match(/\\n/g) ?? []).length >= 2) {
    // literal "\n" is replaced outside single-backtick spans only
    s = s.split(/(`[^`\n]*`)/).map((p, i) => (i % 2 ? p : p.replace(/\\n/g, '\n'))).join('');
  }
  return prepareMarkdown(s);
}

/** Chat level: only the byte order mark and a whole reply that is one markdown fence are changed. Everything else is left to marked,
 *  which reads code, headings, HTML blocks and bold itself (see markdown-setup.ts). */
export function prepareMarkdown(src: string): string {
  return unwrapWholeMarkdownFence((src ?? '').replace(BOM, ''));
}

/** Streaming: the offset after the last blank line outside code, searching from `from`. Text before it is made of complete Markdown
 *  blocks that the rest of the reply cannot change (block structure only looks forward). A blank line followed by a line that
 *  could still turn into a list marker ("-", "2.") is not a boundary yet. */
export function stableBoundary(text: string, from = 0): number {
  const lines = text.split('\n');
  const { inCode } = scanCode(lines);
  let last = from, pos = 0;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const end = pos + line.length + 1;
    if (end > text.length) break; // the final line is still being written
    if (!inCode[i] && line.trim() === '' && end > from) {
      const next = text.slice(end).split('\n', 1)[0] ?? '';
      const undecided = /^\s*(?:[-*+]|\d{1,9}[.)]?)?$/.test(next);
      if (!undecided && end < text.length && !/^(\s{2,}|\t|[-*+] |\d+[.)] )/.test(next)) last = end;
    }
    pos = end;
  }
  return last;
}

// ---- streaming: the block still being written, closed for display only -------------------------------------------------------

/** A backtick run still open at the end of the block (no later run of the same length, across lines of one paragraph) is closed for
 *  display: a lone run at the very end is hidden, otherwise a closing run of the same length is shown. Code and fences are skipped. */
/** True while the text ends inside a code span that is not closed yet (shown closed for display until it closes). */
/** True while the text ends inside an open bold or italic run that streaming closes for display only. */
export function hasOpenMarks(a: string): boolean {
  return completeOpenMarks(a) !== a;
}

export function hasOpenCodeRun(a: string): boolean {
  return closeBackticks(a) !== a;
}

/** Streaming only: closes the code span that is still open, in the block being written (a span never crosses a blank line or a list
 *  item). It is the first run of backticks with no closer, as Markdown reads it: shorter or longer runs after it are part of the code
 *  (``a ` b``). With no code after it yet, the run is not shown. A closing run that is still arriving is completed, and a longer run
 *  at the very end waits for the next character. An escaped backtick opens nothing (in code, a backslash escapes nothing). */
function closeBackticks(a: string): string {
  // code blocks are skipped; spans are read here from the text itself (codeMask pairs them as if the text were finished)
  const all = a.split('\n'), { inCode } = scanCode(all);
  const lines = all.map((l, j) => (inCode[j] ? l.replace(/`/g, 'x') : l));
  const masked = lines.join('\n');
  let first = lines.length - 1;
  while (first > 0 && lines[first - 1].trim() !== '') first--;
  for (let j = lines.length - 1; j > first; j--) if (/^\s*(?:>\s*)*(?:[-*+]\s|\d{1,9}[.)]\s|#{1,6}\s|\|)/.test(lines[j])) { first = j; break; }
  let from = 0;
  for (let j = 0; j < first; j++) from += lines[j].length + 1;
  const runs: { i: number; n: number; escaped: boolean }[] = [];
  for (let i = from; i < masked.length;) {
    if (masked[i] !== '`') { i++; continue; }
    let n = 0, slashes = 0;
    while (masked[i + n] === '`') n++;
    while (i - slashes > from && masked[i - slashes - 1] === '\\') slashes++;
    runs.push({ i, n, escaped: slashes % 2 === 1 });
    i += n;
  }
  const nextOf = new Map<number, number[]>();   // the runs of each length, in order (so finding a closer stays quick)
  runs.forEach((r, k) => { const l = nextOf.get(r.n); if (l) l.push(k); else nextOf.set(r.n, [k]); });
  const at = new Map<number, number>();
  let open: { i: number; n: number } | null = null;
  for (let k = 0; k < runs.length && !open;) {
    const skip = runs[k].escaped ? 1 : 0, n = runs[k].n - skip;
    if (n === 0) { k++; continue; }
    const same = nextOf.get(n) ?? [];
    let p = at.get(n) ?? 0;
    while (p < same.length && same[p] <= k) p++;
    at.set(n, p);
    if (p < same.length) k = same[p] + 1; else open = { i: runs[k].i + skip, n };
  }
  if (!open) return a;
  if (/^[ \t]*$/.test(masked.slice(open.i + open.n))) return a.slice(0, open.i).replace(/[ \t]+$/, '');
  const last = runs[runs.length - 1];
  const atEnd = last.i > open.i && last.i + last.n === masked.length ? last.n : 0;
  if (atEnd > open.n) return a.slice(0, last.i) + '`'.repeat(open.n);
  return a + '`'.repeat(open.n - atEnd);
}

/** The block still being written, closed for display only (the text is never changed). An open bold or italic run gets its closing
 *  marks; a loose opener with no closer yet ("** bold", "This is **", "| *") is hidden until its text arrives. Marks in code are not
 *  counted. */
function completeBlock(block: string, masked: string): string {
  // the shared rule (scanStars) decides which runs pair and which stay open; open ones get their closing marks for display only
  const scan = scanStars(masked);
  const paired = new Set<number>();
  for (const p of scan.pairs) { paired.add(p.a); paired.add(p.b); }
  // a loose run ("** bold" with blanks on both sides) that does not pair is hidden until its text arrives
  // a loose run with blanks on both sides opens; a later loose run of the same length closes it ("2 * 3 * 4" keeps its stars)
  const strip: { at: number; len: number }[] = [];
  for (const mm of masked.matchAll(/\*+/g)) {
    const at = mm.index ?? 0, len = mm[0].length;
    if (paired.has(at) || masked.charAt(at - 1) === '\\') continue;
    if (!(blankAt(masked.charAt(at - 1)) && blankAt(masked.charAt(at + len)))) continue;
    const top = strip[strip.length - 1];
    if (top && top.len === len) strip.pop(); else strip.push({ at, len });
  }
  let a = block;
  for (const e of strip.sort((x, y) => y.at - x.at)) a = a.slice(0, e.at) + a.slice(e.at + e.len);
  // an unpaired closing run later in the block (outside a word, after text) uses up open runs from the top, as marked does:
  // **a *b*** m needs no closers once the *** is there
  const pairedStarts = new Set<number>();
  for (const p of scan.pairs) { pairedStarts.add(p.a); pairedStarts.add(p.b); }
  const openNow = scan.open.map((e) => ({ ...e }));
  for (const mm of masked.matchAll(/\*+/g)) {
    const at = mm.index ?? 0, len = mm[0].length;
    if (pairedStarts.has(at) || masked.charAt(at - 1) === '\\') continue;
    const prev = charBeforeCp(masked, at), next = charAtCp(masked, at + len);
    if (blankAt(prev) || (wordy(prev) && wordy(next))) continue;
    let rem = len;
    while (rem > 0 && openNow.length && openNow[openNow.length - 1].s < at) {
      const top = openNow[openNow.length - 1];
      if (top.len <= rem) { rem -= top.len; openNow.pop(); } else { top.len -= rem; rem = 0; }
    }
  }
  let closers = '';
  for (let i = openNow.length - 1; i >= 0; i--) closers += '*'.repeat(openNow[i].len);
  return closers ? a.replace(/[ \t]+$/, '') + closers : a;
}

/** Streaming only (the block being written, code excluded): what to hide at the end of the text while it is still arriving.
 *  The last star run at the very end: a closing mark is kept (completeBlock closes with it); a run that cannot close and comes
 *  straight after a letter or digit is hidden until the next character arrives. A run followed by one ASCII or Greek letter that ends
 *  the text is judged as if that letter were doubled: if the run now closes, only the letter is hidden; if it now opens, the run and
 *  the letter are hidden; otherwise nothing is hidden. The first closing underscore of __init__ (or __two words__) waits for the
 *  second one: with one alone, marked shows italics. Returns the part to keep ([keep, from) is removed), or undefined. */
function streamEndCut(m: string): { keep: number; from: number } | undefined {
  const T = m.replace(/[ \t]+$/, '').length;
  if (T === 0) return undefined;
  const last = m.charAt(T - 1);
  const letter = /^[A-Za-z\u0370-\u03ff]$/.test(last) && T >= 2 && m.charAt(T - 2) === '*' && m.charAt(T - 3) !== '\\';
  if (letter) {
    let a = T - 1;
    while (a > 0 && m.charAt(a - 1) === '*') a--;
    if (a === T - 1 || (a > 0 && m.charAt(a - 1) === '\\')) return undefined;
    const scan1 = scanStars(m.slice(0, T));
    const scan2 = scanStars(m.slice(0, T - 1) + last + last);
    const closed1 = scan1.pairs.some((p) => p.b === a), closed2 = scan2.pairs.some((p) => p.b === a);
    const opened1 = scan1.open.some((e) => e.s === a), opened2 = scan2.open.some((e) => e.s === a);
    if (closed2 && !closed1) return { keep: T - 1, from: T };
    if (opened2 && !opened1) return { keep: a, from: T };
    return undefined;
  }
  if (last === '_') return /__[^\s_](?:[^_\n]*[^\s_])?_$/.test(m.slice(m.lastIndexOf('\n', T - 1) + 1, T)) ? { keep: T - 1, from: T } : undefined;
  if (last !== '*') return undefined;
  let a = T - 1;
  while (a > 0 && m.charAt(a - 1) === '*') a--;
  if (a > 0 && m.charAt(a - 1) === '\\') return undefined;
  const scan = scanStars(m.slice(0, T));
  const len = T - a;
  if (scan.pairs.some((p) => p.b === a) || scan.open.some((e) => e.len > len)) return undefined;   // it closes, or starts a longer one
  if (!letterish(charBeforeCp(m, a))) return undefined;
  return { keep: a, from: T };
}

/** Streaming only, for the unfinished tail of a reply (the text itself never changes). Only the block still being written is changed:
 *  the text from its last blank line, from its last list item, heading, quote or table row. A heading mark with no text yet ("##")
 *  is not shown. Inside a fenced block (at any indent, in a list or quote) nothing is changed. */
export function completeOpenMarks(tail: string): string {
  const src = tail ?? '';
  const scan = scanCode(src.split('\n'));
  if (scan.openFence) return src;
  let t = src;
  if (!scan.inCode[scan.inCode.length - 1]) t = t.replace(/(^|\n) {0,3}#{1,6}[ \t]*$/, '$1');
  t = closeBackticks(t);   // with the context of the whole tail (a list item's code is code)
  const lines = t.split('\n');
  let start = lines.length - 1;
  while (start > 0 && lines[start - 1].trim() !== '') start--;   // the paragraph or list being written
  const starter = /^\s*(?:[-*+]\s|\d{1,9}[.)]\s|#{1,6}\s|>|\|)/;
  for (let j = lines.length - 1; j >= start; j--) if (starter.test(lines[j])) { start = j; break; }
  const head = lines.slice(0, start).join('\n') + (start > 0 ? '\n' : '');
  let block = lines.slice(start).join('\n');
  let maskedBlock = codeMask(t).masked.split('\n').slice(start).join('\n');
  const cut = streamEndCut(maskedBlock);
  if (cut) {
    block = block.slice(0, cut.keep) + block.slice(cut.from);
    maskedBlock = maskedBlock.slice(0, cut.keep) + maskedBlock.slice(cut.from);
  }
  return head + completeBlock(block, maskedBlock);
}

// ---- typed text: escaped so it shows as typed ---------------------------------------------------------------------------------

const NBSP = '&nbsp;';
const ENTITY = /&(?:#\d{1,7}|#[xX][0-9a-fA-F]{1,6}|[A-Za-z][A-Za-z0-9]{1,31});/y;
const DUNDER_BOLD = /__(?=\S)[^_\n]*?\s[^_\n]*?\S__(?![\p{L}\p{N}_])/uy;
const AUTOLINK = /<[A-Za-z][A-Za-z0-9+.-]*:[^\s<>]*>/y;
const HEAD_LINE = /^#{1,6}[ \t]+\S|^#{2,6}(?=\p{L})/u;
const HEAD_MARK = /^#{1,6}[ \t]*/;
const ITEM_LINE = /^(?:[-*+]|\d{1,9}[.)])[ \t]+\S/;
const ITEM_MARK = /^(?:[-*+]|\d{1,9}[.)])[ \t]+/;
const punct = (c: string) => c !== '' && /[\p{P}\p{S}]/u.test(c);

/** Whether a run of `*` or `_` is kept for Markdown (emphasis or strong text at a word boundary) or shown as typed. Inside a word
 *  (snake_case, a*b, 2**3) and a double underscore (__init__) are always shown as typed. */
function keepsMark(c: string, m: number, prev: string, next: string): boolean {
  if (wordy(prev) && wordy(next)) return false;     // inside a word
  if (prev === '\\') return false;                   // a mark the typed text already escaped with a backslash
  if (c === '_' && m > 1) return false;             // __init__ and the like
  if (c === '_') {
    // an underscore is emphasis only next to a space or ordinary opening or closing punctuation: ^_^ and ;_; stay as typed
    const opens = !blankAt(next) && (blankAt(prev) || '([{"\''.includes(prev));
    const closes = !blankAt(prev) && (blankAt(next) || '.,;:!?)]}"\''.includes(next));
    return opens || closes;
  }
  // a boundary-script letter (Han, Thai, ...) is an edge like punctuation: 这是**重点**内容 is bold as marked reads it
  const edge = (c: string) => punct(c) || isBoundaryChar(c);
  const opens = !blankAt(next) && (blankAt(prev) || edge(prev));
  const closes = !blankAt(prev) && (blankAt(next) || edge(next) || edge(prev));
  return opens || closes;
}

/** One line of typed text (never a code line), with every character that Markdown would read as markup escaped, so the line shows
 *  as typed: backslashes, < and >, HTML entities, marks that are not at a word boundary, backticks with no closing run on the same
 *  line, and runs of spaces, tabs and leading indentation (kept as non-breaking spaces). Code spans, web addresses, <autolinks> and
 *  bold runs that marked reads (see matchLenientBold) are copied as they are. */
let BOLD_AT: { raw: string; text: string } | undefined;
function escapeInline(s: string): string {
  let out = '';
  let i = 0;
  const n = s.length;
  // the star runs the shared rule hides (inside a word, not pairing); code spans are masked first so they do not count
  const codeMasked = (() => { const c = s.split(''); for (const [a, b] of lineCodeSpans(s)) for (let k = a; k < b; k++) c[k] = '\u0001'; return c.join(''); })();
  const hideAt = new Set<number>();
  for (const [a] of scanStars(codeMasked).hide) hideAt.add(a);
  while (i < n && (s[i] === ' ' || s[i] === '\t')) { out += s[i] === '\t' ? NBSP.repeat(4) : NBSP; i++; }
  while (i < n) {
    const c = s[i];
    if (c === '`') {
      const end = codeSpanEnd(s, i);
      if (end > 0) { out += s.slice(i, end); i = end; }
      else { let m = 0; while (s[i + m] === '`') m++; out += '\\`'.repeat(m); i += m; }
    } else if (s.startsWith('http://', i) || s.startsWith('https://', i)) {
      let j = i;
      while (j < n && !/\s/.test(s[j])) j++;
      out += s.slice(i, j); i = j;
    } else if (c === '<' && (AUTOLINK.lastIndex = i, AUTOLINK.test(s))) {
      out += s.slice(i, AUTOLINK.lastIndex); i = AUTOLINK.lastIndex;   // <https://...> stays a link
    } else if (c === '*' && s[i + 1] === '*' && (BOLD_AT = matchLenientBold(s.slice(i), s.slice(Math.max(0, i - LOOSE_WINDOW), i), false, s.slice(0, i).trim() === ''))) {
      out += BOLD_AT.raw; i += BOLD_AT.raw.length;   // bold as marked reads it
    } else if (c === '_' && s[i + 1] === '_' && (DUNDER_BOLD.lastIndex = i, DUNDER_BOLD.test(s))) {
      out += s.slice(i, DUNDER_BOLD.lastIndex); i = DUNDER_BOLD.lastIndex;   // __two words__ is bold, as typed
    } else if (c === '\\') { out += '\\\\'; i++; }
    else if (c === '<' || c === '>') { out += '\\' + c; i++; }
    else if (c === '&') { ENTITY.lastIndex = i; out += ENTITY.test(s) ? '\\&' : '&'; i++; }
    else if (c === '*' || c === '_') {
      let m = 1;
      while (s[i + m] === c) m++;
      const run = s.slice(i, i + m);
      const prevC = i > 0 ? s[i - 1] : '', nextC = s[i + m] ?? '';
      const keep = c === '*' && wordy(prevC) && wordy(nextC) ? !hideAt.has(i) : keepsMark(c, m, prevC, nextC);
      out += keep ? run : run.split('').map((x) => '\\' + x).join('');
      i += m;
    } else if (c === ' ' && s[i + 1] === ' ') {
      let m = 0;
      while (s[m + i] === ' ') m++;
      out += ' ' + NBSP.repeat(m - 1); i += m;
    } else if (c === '\t') { out += NBSP.repeat(4); i++; }
    else { out += c; i++; }
  }
  return out;
}

function protectUserLine(line: string): string {
  if (line.trim() === '') return line;
  const lead = /^ {0,3}/.exec(line)![0];   // up to three spaces are kept: Markdown allows them before a heading, list or table
  const rest = line.slice(lead.length);
  if (HEAD_LINE.test(rest)) { const mark = HEAD_MARK.exec(rest)![0]; return lead + mark + escapeInline(rest.slice(mark.length)); }
  if (ITEM_LINE.test(rest)) { const mark = ITEM_MARK.exec(rest)![0]; return lead + mark + escapeInline(rest.slice(mark.length)); }
  if (rest.startsWith('|')) return lead + escapeInline(rest);
  const out = escapeInline(line);
  // a line of only dashes or equals signs would be a rule or a heading underline: its first mark is escaped
  return /^\s*(?:-{2,}|={2,})\s*$/.test(line) ? out.replace(/[-=]/, (x) => '\\' + x) : out;
}

/** What a person typed, as Markdown for display. Formatting they wrote shows (headings, lists, tables, bold, italics, code, links).
 *  Anything else that Markdown would change, such as a backslash, a < or >, an HTML tag, a mark inside a word, or the indent of a
 *  pasted line, is escaped so it shows exactly as typed. Lines that are code (a fence at any indent, in a list or a quote, or indented
 *  code) are not changed at all. Apply once, to the typed text: the saved text is never changed. */
export function protectUserText(src: string): string {
  const s = (src ?? '').replace(BOM, '').replace(/\r\n?/g, '\n');
  const lines = s.split('\n');
  const { inCode } = scanCode(lines);
  return lines.map((line, i) => (inCode[i] ? line : protectUserLine(line))).join('\n');
}

/** One line of activity text: its Markdown marks removed (bold, italic, headings), so a person reads the words. Names with
 *  underscores, sums such as 2 * 3 and #hashtags are left as they are. */
const OPEN_BEFORE = "([\"'";
const CLOSE_AFTER = ").,;:!?]\"'";
const isWs = (c: string) => c !== '' && /\s/.test(c);
const at = (s: string, i: number) => (i < s.length ? s[i] : '');
/** __two words__ -> two words: only when the text between the marks has a space in it (a name such as __init__ is left alone). */
function stripUnder(s: string): string {
  let out = '';
  let i = 0;
  while (i < s.length) {
    if (s.startsWith('__', i) && (i === 0 || isWs(s[i - 1]) || OPEN_BEFORE.includes(s[i - 1])) && i + 2 < s.length && !isWs(s[i + 2]) && at(s, i + 2) !== '_' && at(s, i + 2) !== '\n') {
      const j = s.indexOf('__', i + 2);
      if (j > 0 && s[j - 1] !== '_' && !isWs(s[j - 1]) && at(s, j + 2) !== '_') {
        const content = s.slice(i + 2, j), after = at(s, j + 2);
        if (!content.includes('_') && !content.includes('\n') && /\s/.test(content) && (after === '' || isWs(after) || CLOSE_AFTER.includes(after))) {
          out += content;
          i = j + 2;
          continue;
        }
      }
    }
    out += s[i];
    i++;
  }
  return out;
}

/** The text a person reads in a title: the marks of the paired star runs (scanStars) and the __two words__ pairs are removed; file
 *  patterns, maths and names stay. Mirrors plain_line in backend/semechka/mdtext.py. */
export function plainLine(s: string): string {
  const t = (s ?? '').replace(/^#{1,6}\s+/gm, '');
  const drop = new Uint8Array(t.length);
  for (const p of scanStars(t).pairs) for (let k = 0; k < p.len; k++) { drop[p.a + k] = 1; drop[p.b + k] = 1; }
  let out = '';
  for (let k = 0; k < t.length; k++) if (!drop[k]) out += t[k];
  return stripUnder(out);
}

/** A chat or Work title as a person reads it, wherever it is shown (sidebars, header, tab, menus, confirmations, labels).
 *  Markdown marks and code ticks are removed and links show their text, through `plainLine`; C#, #123, my_file_name and
 *  2 * 3 stay. A title that would be empty keeps its original text. The saved title is never changed by this. Mirrors
 *  backend/semechka/mdtext.py `plain_title`. */
export function plainTitle(s: string | null | undefined): string {
  const raw = s ?? '';
  const cleaned = plainLine(raw.replace(/`([^`\n]+)`/g, '$1').replace(/\[([^\]\n]+)\]\([^)\s]+\)/g, '$1')).trim();
  return cleaned || raw;
}

const READ_HEAD = /^([^\n]*? \(lines \d+-\d+ of \d+, \d+ bytes\))\n/;
const READ_TAIL = /\n(\[\.\.\. cut at [^\n]*\])$/;

/** The output of read_file: its header line ("path (lines a-b of n, size bytes)"), the file's own text, and the note a long
 *  read ends with. Only `body` is the file; `head` and `tail` are shown as they are, so nothing the tool wrote is lost. */
export function splitReadResult(out: string): { head: string; body: string; tail: string } {
  let body = out ?? '', head = '', tail = '';
  const h = READ_HEAD.exec(body);
  if (h) { head = h[1]; body = body.slice(h[0].length); }
  const t = READ_TAIL.exec(body);
  if (t) { tail = t[1]; body = body.slice(0, t.index); }
  return { head, body, tail };
}

/** Search matches a title by what is saved and by what is shown. */
export function titleMatches(title: string | null | undefined, q: string): boolean {
  const needle = q.trim().toLowerCase();
  if (!needle) return true;
  return (title ?? '').toLowerCase().includes(needle) || plainTitle(title).toLowerCase().includes(needle);
}

/** A source title as the Sources panel shows it. A ¶ (a page's heading permalink) is removed only when it closes the title
 *  right after a word ("Setup¶", "Setup ¶"). A ¶ anywhere else, or after a number ("Clause 4 ¶"), stays. A title that would
 *  be empty keeps its text. Display only: the saved title, links, citation numbers, search and quotes never pass through this. */
export function displayTitle(s: string | null | undefined): string {
  const raw = s ?? '';
  const m = /^(.*[^\W\d_])\s*¶\s*$/.exec(raw);
  return m && m[1].trim() ? m[1] : raw;
}

/** A source snippet as the Sources panel shows it. Snippets have their line breaks removed, so a ¶ in the middle of a snippet
 *  can be a real paragraph reference. Only a snippet that is one short heading-like text ending in a ¶ after a word is
 *  cleaned ("Introduction¶"). Anything else is kept exactly, including every ¶ in a sentence. Display only, as displayTitle. */
export function displaySnippet(s: string | null | undefined): string {
  const raw = s ?? '';
  const m = /^([^.!?;:\n]{1,80}[^\W\d_])\s*¶\s*$/.exec(raw);
  return m ? m[1] : raw;
}

/** A whole reply that is one ```markdown (or md) fence, with the fences inside it closed, is the Markdown the model meant to
 *  show, so it is unwrapped. A Markdown example inside an ordinary reply is not the whole reply, so it stays code. */
export function unwrapWholeMarkdownFence(src: string): string {
  const lines = src.split('\n');
  let first = 0, last = lines.length - 1;
  while (first < last && lines[first].trim() === '') first++;
  while (last > first && lines[last].trim() === '') last--;
  if (last <= first || !/^ {0,3}```(md|markdown)\s*$/i.test(lines[first]) || !/^ {0,3}```\s*$/.test(lines[last])) return src;
  const inner = lines.slice(first + 1, last);
  return fencesClosed(inner) ? inner.join('\n') : src;
}

