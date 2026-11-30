// Pure Markdown clean-up (no DOM, no marked, no highlighting): the text that a person means as Markdown but the renderer's own
// rules leave raw. Two levels. The chat level (`prepareMarkdown`, used by every rendered reply, including streaming text) only
// changes what cannot be a normal reading: a heading with no space after its hashes, a byte order mark, and a line that a
// preceding HTML line would otherwise swallow. A bold run the renderer refuses is handled by `lenientBold` (a marked extension).
// The document level (`documentMarkdown`) is for whole files in the file and artifact viewers and for .md content in tool rows:
// a file wrapped in one markdown code fence, a file indented by four spaces throughout, and literal "\n" text standing for
// line breaks. Code blocks, inline code, links and URLs are never changed. Raw HTML stays text (the renderer escapes it).

import type { Token } from 'marked';

const BOM = /^\uFEFF/;
const FENCE_LINE = /^ {0,3}(`{3,}|~{3,})(.*)$/;
// a line that opens with one HTML tag (not an autolink such as <https://...>)
const HTML_LINE = /^ {0,3}<\/?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]*)?\/?>/;

/** Calls `fn` on every line outside a fenced code block; `fn` may return one line or several. */
export function mapOutsideFences(src: string, fn: (line: string) => string | string[]): string {
  let fence: { ch: string; n: number } | null = null;
  const out: string[] = [];
  for (const line of src.split('\n')) {
    const m = FENCE_LINE.exec(line);
    if (fence) {
      if (m && m[1][0] === fence.ch && m[1].length >= fence.n && m[2].trim() === '') fence = null;
      out.push(line);
    } else if (m && !(m[1][0] === '`' && m[2].includes('`'))) {
      fence = { ch: m[1][0], n: m[1].length };
      out.push(line);
    } else {
      const r = fn(line);
      if (Array.isArray(r)) out.push(...r); else out.push(r);
    }
  }
  return out.join('\n');
}

/** True when every fenced block in `lines` is closed (so the lines can stand on their own as Markdown). */
function fencesClosed(lines: string[]): boolean {
  let fence: { ch: string; n: number } | null = null;
  for (const line of lines) {
    const m = FENCE_LINE.exec(line);
    if (fence) { if (m && m[1][0] === fence.ch && m[1].length >= fence.n && m[2].trim() === '') fence = null; }
    else if (m && !(m[1][0] === '`' && m[2].includes('`'))) fence = { ch: m[1][0], n: m[1].length };
  }
  return fence === null;
}

/** Chat level: a heading whose hashes touch its text ("##Heading"), a byte order mark, and a blank line between an HTML line
 *  and the text after it, so that text is Markdown and not part of the HTML block. "#hashtag", "#123" and "#!/bin/sh" stay. */
export function prepareMarkdown(src: string): string {
  const s = (src ?? '').replace(BOM, '');
  let prevHtml = false;
  return mapOutsideFences(s, (line) => {
    const isHtml = HTML_LINE.test(line);
    const blank = line.trim() === '';
    const fixed = line.replace(/^( {0,3})(#{2,6})(?=\p{L})/u, '$1$2 ');
    const out: string[] = [];
    // an HTML line opens an HTML block that runs until a blank line: text right after it would be raw, so a blank line separates them
    if (prevHtml && !blank && !isHtml) out.push('');
    out.push(fixed);
    prevHtml = isHtml;
    return out;
  });
}

/** A bold run the renderer's own rule refuses: opening ** not followed by a space or digit, text that does not end in a space
 *  or a star, and a closing ** that is followed by a letter or digit only when the text ends in punctuation
 *  (**Price:**12 EUR, **"Quoted"**text). `** bold **` is left alone. */
export function matchLenientBold(src: string): { raw: string; text: string } | undefined {
  const m = /^\*\*(?=[^\s*\d])([^\n]*?[^\s*])\*\*/.exec(src);
  if (!m) return undefined;
  const text = m[1];
  if (text.includes('**')) return undefined;
  const after = src.charAt(m[0].length);
  if (after && /[\p{L}\p{N}]/u.test(after) && !/\p{P}/u.test(text.slice(-1))) return undefined;
  return { raw: m[0], text };
}

/** A marked inline extension: a bold run that `matchLenientBold` accepts is strong text, read as its built-in rule would read it. */
export const lenientBold = {
  name: 'strong', level: 'inline' as const,
  start(src: string) { const i = src.indexOf('**'); return i < 0 ? undefined : i; },
  tokenizer(this: { lexer: { inlineTokens(t: string): Token[] } }, src: string) {
    const m = matchLenientBold(src);
    return m ? { type: 'strong', raw: m.raw, text: m.text, tokens: this.lexer.inlineTokens(m.text) } : undefined;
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

/** Streaming: the offset after the last blank line outside a fenced code block, searching from `from`. Text before it is made
 *  of complete Markdown blocks that the rest of the reply cannot change (block structure only looks forward). */
export function stableBoundary(text: string, from = 0): number {
  let fence: string | null = null, last = from, pos = 0;
  for (const line of text.split('\n')) {
    const end = pos + line.length + 1;
    if (end > text.length) break; // the final line is still being written
    const m = line.match(/^\s{0,3}(`{3,}|~{3,})/);
    if (m) { if (!fence) fence = m[1][0]; else if (m[1][0] === fence) fence = null; }
    else if (!fence && line.trim() === '' && end > from) {
      // a blank line inside a list or before an indented continuation could still join blocks; require the next
      // line to start a new top-level block before freezing
      const next = text.slice(end).split('\n', 1)[0];
      if (next !== undefined && end < text.length && !/^(\s{2,}|\t|[-*+] |\d+[.)] )/.test(next)) last = end;
    }
    pos = end;
  }
  return last;
}

/** One line of activity text: its Markdown marks removed (bold, italic, headings), so a person reads the words. Names with
 *  underscores, sums such as 2 * 3 and #hashtags are left as they are. */
export function plainLine(s: string): string {
  return (s ?? '')
    .replace(/^#{1,6}\s+/gm, '')
    .replace(/\*\*(?=\S)([^\n]*?\S)\*\*/g, '$1')
    .replace(/(^|[\s(["'])\*(?=\S)([^*\n]*?\S)\*(?=$|[\s).,;:!?\]"'])/g, '$1$2')
    .replace(/(^|[\s(["'])__(?=\S)([^_\n]*?\S)__(?=$|[\s).,;:!?\]"'])/g, '$1$2');
}
