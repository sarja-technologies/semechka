// Mathematical expression extraction and KaTeX rendering for Markdown replies and files.
// Code spans and fenced/indented code blocks (via scanCode / lineCodeSpans) are never touched, and strict Pandoc-style
// currency guards keep prices like "$100 to $200", "$10-$20" and "($5 off)" as ordinary text.
import katex from 'katex';
import { lineCodeSpans, scanCode } from './mdfix.ts';

export type MathEntry = { tex: string; display: boolean };

const BLOCK_TOKEN = (i: number) => `SEMMATHBLOCK${i}END`;
const INLINE_TOKEN = (i: number) => `SEMMATHINLINE${i}END`;
const TOKEN_RE = /<p>\s*SEMMATHBLOCK(\d+)END\s*<\/p>|SEMMATHBLOCK(\d+)END|SEMMATHINLINE(\d+)END/g;

const escHtml = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

export function renderMathTex(tex: string, displayMode: boolean): string {
  try {
    return katex.renderToString(tex.trim(), {
      displayMode,
      throwOnError: false,
      strict: 'ignore',
      trust: false,
      output: 'htmlAndMathml'
    });
  } catch {
    return `<code class="math-fallback">${escHtml(tex)}</code>`;
  }
}

/** True when index `pos` falls inside any `[start, end)` span. */
function inSpans(pos: number, spans: [number, number][]): boolean {
  for (const [a, b] of spans) if (pos >= a && pos < b) return true;
  return false;
}

/** Mask inline math on a single non-code line while leaving inline backtick code spans and currency untouched. */
function extractInlineLine(line: string, entries: MathEntry[]): string {
  const code = lineCodeSpans(line);
  let out = '';
  let i = 0;
  const n = line.length;
  while (i < n) {
    if (inSpans(i, code)) {
      const span = code.find(([a, b]) => i >= a && i < b)!;
      out += line.slice(i, span[1]);
      i = span[1];
      continue;
    }
    // Escaped dollar \$ stays literal dollar in Markdown
    if (line[i] === '\\' && i + 1 < n && line[i + 1] === '$') {
      out += '\\$';
      i += 2;
      continue;
    }
    // \[ ... \] single-line display math
    if (line[i] === '\\' && line[i + 1] === '[') {
      const close = findClosePair(line, i + 2, '\\]', code);
      if (close >= 0) {
        const tex = line.slice(i + 2, close);
        if (tex.trim()) {
          const id = entries.push({ tex, display: true }) - 1;
          const solo = line.slice(0, i).trim() === '' && line.slice(close + 2).trim() === '';
          out += solo ? `\n\n${BLOCK_TOKEN(id)}\n\n` : INLINE_TOKEN(id);
          i = close + 2;
          continue;
        }
      }
    }
    // \( ... \) inline math
    if (line[i] === '\\' && line[i + 1] === '(') {
      const close = findClosePair(line, i + 2, '\\)', code);
      if (close >= 0) {
        const tex = line.slice(i + 2, close);
        if (tex.trim()) {
          const id = entries.push({ tex, display: false }) - 1;
          out += INLINE_TOKEN(id);
          i = close + 2;
          continue;
        }
      }
    }
    // $$ ... $$ single-line display math
    if (line[i] === '$' && line[i + 1] === '$' && line[i + 2] !== '$') {
      const close = findCloseDoubleDollar(line, i + 2, code);
      if (close >= 0) {
        const tex = line.slice(i + 2, close);
        if (tex.trim()) {
          const id = entries.push({ tex, display: true }) - 1;
          const solo = line.slice(0, i).trim() === '' && line.slice(close + 2).trim() === '';
          out += solo ? `\n\n${BLOCK_TOKEN(id)}\n\n` : INLINE_TOKEN(id);
          i = close + 2;
          continue;
        }
      }
    }
    // $ ... $ inline math (Pandoc / GitHub rules + currency guard)
    if (line[i] === '$' && line[i + 1] !== '$') {
      const prev = i > 0 ? line[i - 1] : '';
      const next = line[i + 1] ?? '';
      const prevOk = prev === '' || !/[0-9A-Za-z\\$]/.test(prev);
      const nextOk = next !== '' && !/\s/.test(next);
      if (prevOk && nextOk) {
        const close = findCloseSingleDollar(line, i + 1, code);
        if (close >= 0) {
          const tex = line.slice(i + 1, close);
          // Reject plain multi-digit currency amounts like "$1,200.50$" unless math operators or letters appear
          const looksCurrencyOnly = /^[0-9][0-9,.]*$/.test(tex) && tex.length > 1;
          if (tex.trim() && !looksCurrencyOnly) {
            const id = entries.push({ tex, display: false }) - 1;
            out += INLINE_TOKEN(id);
            i = close + 1;
            continue;
          }
        }
      }
    }
    out += line[i];
    i++;
  }
  return out;
}

function findClosePair(line: string, from: number, closer: string, code: [number, number][]): number {
  for (let j = from; j <= line.length - closer.length; j++) {
    if (inSpans(j, code)) continue;
    if (line.startsWith(closer, j)) return j;
  }
  return -1;
}

function findCloseDoubleDollar(line: string, from: number, code: [number, number][]): number {
  for (let j = from; j < line.length - 1; j++) {
    if (inSpans(j, code)) continue;
    if (line[j] === '\\') { j++; continue; }
    if (line[j] === '$' && line[j + 1] === '$') return j;
  }
  return -1;
}

function findCloseSingleDollar(line: string, from: number, code: [number, number][]): number {
  for (let j = from; j < line.length; j++) {
    if (inSpans(j, code)) return -1;
    if (line[j] === '\\') { j++; continue; }
    if (line[j] === '$') {
      if (line[j + 1] === '$') return -1;
      const before = line[j - 1] ?? '';
      const after = line[j + 1] ?? '';
      if (/\s/.test(before)) continue;
      // Closing $ followed immediately by a digit or letter (e.g. "$10-$20", "$50/mo$10") is currency, not math
      if (/[0-9A-Za-z$]/.test(after)) return -1;
      return j;
    }
  }
  return -1;
}

/** Extract display and inline LaTeX math outside code blocks/spans, returning masked Markdown and captured math entries. */
export function extractMath(src: string): { text: string; math: MathEntry[] } {
  if (!src || (!src.includes('$') && !src.includes('\\(') && !src.includes('\\['))) {
    return { text: src, math: [] };
  }
  const lines = src.split('\n');
  const { inCode } = scanCode(lines);
  const math: MathEntry[] = [];
  const out: string[] = [];

  for (let i = 0; i < lines.length; i++) {
    if (inCode[i]) {
      out.push(lines[i]);
      continue;
    }
    const trimmed = lines[i].trim();
    // Multi-line $$ ... $$ block starting on this line
    if ((trimmed === '$$' || (trimmed.startsWith('$$') && !trimmed.slice(2).includes('$$')))) {
      const openRest = trimmed === '$$' ? '' : lines[i].slice(lines[i].indexOf('$$') + 2);
      let closeIdx = -1;
      let closeTail = '';
      for (let j = i + 1; j < lines.length && j - i <= 80; j++) {
        if (inCode[j]) break;
        const pos = lines[j].indexOf('$$');
        if (pos >= 0 && (pos === 0 || lines[j][pos - 1] !== '\\')) {
          closeIdx = j;
          closeTail = lines[j].slice(pos + 2);
          break;
        }
      }
      if (closeIdx > i) {
        const bodyLines = [
          ...(openRest.trim() ? [openRest] : []),
          ...lines.slice(i + 1, closeIdx),
          ...(lines[closeIdx].slice(0, lines[closeIdx].indexOf('$$')).trim() ? [lines[closeIdx].slice(0, lines[closeIdx].indexOf('$$'))] : [])
        ];
        const tex = bodyLines.join('\n');
        if (tex.trim()) {
          const id = math.push({ tex, display: true }) - 1;
          out.push('', BLOCK_TOKEN(id), ...(closeTail.trim() ? [extractInlineLine(closeTail, math)] : ['']));
          i = closeIdx;
          continue;
        }
      }
    }
    // Multi-line \[ ... \] block starting on this line
    if (trimmed === '\\[' || (trimmed.startsWith('\\[') && !trimmed.includes('\\]'))) {
      const openRest = trimmed === '\\[' ? '' : lines[i].slice(lines[i].indexOf('\\[') + 2);
      let closeIdx = -1;
      let closeTail = '';
      for (let j = i + 1; j < lines.length && j - i <= 80; j++) {
        if (inCode[j]) break;
        const pos = lines[j].indexOf('\\]');
        if (pos >= 0) {
          closeIdx = j;
          closeTail = lines[j].slice(pos + 2);
          break;
        }
      }
      if (closeIdx > i) {
        const bodyLines = [
          ...(openRest.trim() ? [openRest] : []),
          ...lines.slice(i + 1, closeIdx),
          ...(lines[closeIdx].slice(0, lines[closeIdx].indexOf('\\]')).trim() ? [lines[closeIdx].slice(0, lines[closeIdx].indexOf('\\]'))] : [])
        ];
        const tex = bodyLines.join('\n');
        if (tex.trim()) {
          const id = math.push({ tex, display: true }) - 1;
          out.push('', BLOCK_TOKEN(id), ...(closeTail.trim() ? [extractInlineLine(closeTail, math)] : ['']));
          i = closeIdx;
          continue;
        }
      }
    }
    out.push(extractInlineLine(lines[i], math));
  }
  return { text: out.join('\n'), math };
}

/** Replace math placeholders in sanitized HTML with rendered KaTeX markup. */
export function injectMathHtml(html: string, math: MathEntry[]): string {
  if (!math.length) return html;
  return html.replace(TOKEN_RE, (_m, b1, b2, inl) => {
    const idx = Number(b1 ?? b2 ?? inl);
    const entry = math[idx];
    if (!entry) return _m;
    const rendered = renderMathTex(entry.tex, entry.display);
    return entry.display ? `<div class="math-block">${rendered}</div>` : `<span class="math-inline">${rendered}</span>`;
  });
}
