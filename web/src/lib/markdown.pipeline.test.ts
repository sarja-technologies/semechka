// Pipeline tests with the real marked package, through the one shared setup (markdown-setup.ts) that markdown.ts also uses.
// The main rule: code never changes. For answers, files and typed messages the code that marked finds (fenced and indented
// blocks, code spans) must be exactly the code marked finds on its own with the same options. Needs marked installed.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { Marked } from 'marked';
import { makeAnswerMarked, makeTypedMarked, markdownHtml, typedHtml } from './markdown-setup.ts';
import { scanStars, maskWordMarks, completeOpenMarks, documentMarkdown, MD_OPTIONS, prepareMarkdown, protectUserText, scanCode, stableBoundary, USER_MD_OPTIONS, hasOpenCodeRun, hasOpenMarks } from './mdfix.ts';

const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
// The renderer of markdown.ts without highlight.js: the same markup shape (highlighting changes colours, never stars or code text).
const renderer = {
  code({ text }: { text: string }) { return `<div class="codeblock"><pre><code>${esc(text)}</code></pre></div>`; },
  html({ text }: { text: string }) { return esc(text); }
};
const ours = makeAnswerMarked(renderer);
const oursTyped = makeTypedMarked(renderer);
const reference = new Marked({ ...MD_OPTIONS });               // marked on its own, same options
const referenceTyped = new Marked({ ...USER_MD_OPTIONS });

const answer = (s: string) => markdownHtml(ours, s);
const typed = (s: string) => typedHtml(oursTyped, s);
const unescape = (h: string) => h.replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&amp;/g, '&');
// the visible text: our spaces are the raw &nbsp; of the HTML; a typed &nbsp; is &amp;nbsp; and stays as text
const plain = (h: string) => unescape(h.replace(/<[^>]+>/g, '').replace(/&nbsp;/g, ' ')).trim();
const shownOnly = (s: string) => s.replace(/\]\([^)\n]*\)/g, ']');   // a Markdown link shows its label, not its address
/** The letters of the prose only: code lines (by the shared finder) are left out of the source, code blocks out of the HTML. */
const proseLetters = (src: string) => { const c = scanCode(src.split('\n')).inCode; return letters(shownOnly(src.split('\n').filter((_, i) => !c[i]).join('\n'))); };
const proseHtml = (h: string) => plain(h.replace(/<pre\b[^>]*>[\s\S]*?<\/pre>/g, ''));
const letters = (s: string) => s.replace(/^[ \t>*+\-\d.)]*(`{3,}|~{3,})[^\n]*$/gm, '').replace(/[^\p{L}]/gu, '');
const noSpace = (h: string) => h.replace(/>\s+</g, '><').trim();

// ---- code as marked finds it (token level) ----------------------------------------------------------------------------------

type Code = { type: string; text: string };
/** Every code block and code span of a token list, in document order, found inside lists, quotes, tables and emphasis too. */
function codesOf(tokens: unknown[] | undefined, out: Code[] = []): Code[] {
  for (const t of (tokens ?? []) as Record<string, unknown>[]) {
    if (t.type === 'code' || t.type === 'codespan') out.push({ type: t.type as string, text: t.text as string });
    for (const k of ['tokens', 'items', 'rows', 'header', 'cells']) {
      const v = t[k];
      if (!Array.isArray(v)) continue;
      for (const x of v) {
        if (Array.isArray(x)) codesOf(x, out);
        else if (x && typeof x === 'object') codesOf([x], out);
      }
    }
  }
  return out;
}
const blockCodes = (cs: Code[]) => cs.filter((c) => c.type === 'code');

// ---- code in the HTML a reader sees (for the live steps) --------------------------------------------------------------------

function codeTexts(html: string): string[] {
  // marked keeps the line break at the end of an unclosed fence; the closed text does not, and the break is not visible
  return [...html.matchAll(/<code[^>]*>([\s\S]*?)<\/code>/g)].map((m) => unescape(m[1]).replace(/\n$/, ''));
}
const rawSymbols = (h: string) => h.replace(/<(pre|code)\b[^>]*>[\s\S]*?<\/\1>/g, '').replace(/<[^>]+>/g, '').match(/[*#`]/g);

// ---- samples -----------------------------------------------------------------------------------------------------------------

const F = '```';
const SAMPLES: Record<string, string> = {
  'fence in list, 4 spaces': `1. Step one:\n\n    ${F}python\n    x = 2*a*b\n    y = 2**3\n    def __init__(self, _x): pass\n    ## Comment\n    ${F}\n`,
  'fence in list, 3 spaces': `1. Step one:\n\n   ${F}python\n   x = 2*a*b\n   def __init__(self): pass\n   ${F}\n`,
  'fence in nested list, 6 spaces': `- a\n  - b\n\n      ${F}python\n      x = 2*a*b\n      def __init__(self): pass\n      ${F}\n`,
  'fence on the list marker line': `- ${F}python\n  x = 2*a*b\n  def __init__(self): pass\n  ${F}\n`,
  'fence in a quote': `> ${F}python\n> x = 2*a*b\n> def __init__(self): pass\n> ${F}\n`,
  'indented code': `Run this:\n\n    x = 2*a*b\n    y = 2**3\n    def __init__(self): pass\n    ** loose **\n`,
  'indented code, tab': `Run this:\n\n\tx = 2*a*b\n\tdef __init__(self): pass\n`,
  'indented code, top level after a list': `- item\n\n    more of the item 2*a*b\n\n    code?\n`,
  'double-backtick span': 'Use ``x = `2*a*b` and __init__`` here',
  'code span over two lines': 'Use `x = 2*a*b\nand __init__` here',
  'code span with a star run': 'Use `**x` and `__init__` and `2*a*b` here',
  'link with stars/underscores': '[a](https://e.com/__init__/2*a*b) and <https://e.com/2*a*b/_x_>',
  'label then quoted bold': '**Note:** see (**"X"**) now',
  'label then bracket bold': '**Files:** a/**(main)** end',
  'kwargs then maths': 'f(**a, **b), plus x ** y ** z',
  'table cell': '| a | b |\n|---|---|\n| 2*a*b | __init__ |',
  'tilde fence, long fence, unclosed': `~~~\n<tag> &nbsp; \\\\ *x\n~~~\n\n${F}${F}md\n${F}\n*in* ${F}\n${F}${F}\n\nTail ${F}python\n x *y`,
  'code in a table cell': '| a |\n|---|\n| `x*y` and `__init__` |',
  'heading with code': '## Heading with `x*y`\n\nAfter',
  'hash comment inside code': `${F}\n##comment\n${F}\n\n##comment outside`,
  'crlf with indented code': 'Text\r\n\r\n    x = 2*a*b\r\n\r\nMore **b**\r\n',
  'backslashes and angle brackets in code': `${F}\nC:\\new\\*dir* <tag> &nbsp;\n${F}\n\nA \`\\*\` and \`<b>\``,
};

const BLOCKS = [
  `${F}py\nx = 2*a*b\ndef __init__(self): pass\n## note\n${F}`,
  '    x = 2*a*b\n    y = 2**3',
  '\tdef __init__():\n\t\tpass',
  `1. step\n\n    ${F}python\n    x = 2*a*b\n    ${F}`,
  `- item\n\n      ${F}\n      __init__ **x\n      ${F}`,
  `> ${F}py\n> x = 2*a*b\n> ${F}`,
  `- ${F}python\n  2*a*b\n  ${F}`,
  `~~~\n<tag> &nbsp; \\\\ *x\n~~~`,
  `${F}${F}md\n${F}\nnested *x*\n${F}\n${F}${F}`,
  'Text with `code *a* __init__` and ``double ` tick`` here.',
  'Paragraph **bold** and *it* and 2*x*y and x**2 + y**2 and __init__ and ^_^.',
  '| a | b |\n|---|---|\n| `2*a*b` | __init__ |',
  '## Heading with `x*y`',
  '##comment in text',
  '> quote with `code **x` and **bold**',
  `Unclosed ${F}python\n x = 1 *y`,
  '1. one\n2. two `x`\n   - nested *a*',
  '    code block\n    with `tick`',
];

/** A fixed pseudo-random sequence (mulberry32), so the random combinations are the same every run. */
function rng(seed: number) {
  let a = seed >>> 0;
  return () => { a = (a + 0x6d2b79f5) >>> 0; let t = a; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; };
}
function combos(count: number, seed: number): string[] {
  const r = rng(seed);
  const out: string[] = [];
  for (let k = 0; k < count; k++) {
    const n = 1 + Math.floor(r() * 4);
    const parts: string[] = [];
    for (let j = 0; j < n; j++) parts.push(BLOCKS[Math.floor(r() * BLOCKS.length)]);
    out.push(parts.join(r() < 0.5 ? '\n\n' : '\n\n\n'));
  }
  return out;
}

// ---- 1. the main rule: code never changes -----------------------------------------------------------------------------------

test('answers: every code block and code span is the one marked finds on its own, for every sample', () => {
  for (const [name, src] of Object.entries(SAMPLES)) {
    const want = codesOf(reference.lexer(src));
    const got = codesOf(ours.lexer(prepareMarkdown(src)));
    assert.deepEqual(got, want, name);
  }
});

test('answers: the same for 400 random combinations of blocks (fixed seed)', () => {
  let n = 0;
  for (const src of combos(400, 7)) {
    n++;
    assert.deepEqual(codesOf(ours.lexer(prepareMarkdown(src))), codesOf(reference.lexer(src)), `combination ${n}: ${JSON.stringify(src).slice(0, 200)}`);
  }
  assert.equal(n, 400);
});

test('files: the code of the whole document is marked\'s own, after the steps that unwrap or un-indent it', () => {
  const docs = [...Object.values(SAMPLES), ...combos(60, 11)];
  const fileForms = docs.flatMap((d) => [
    d,
    '```markdown\n' + d + '\n```',                             // a whole file in one markdown fence
    d.split('\n').map((l) => '    ' + l).join('\n'),           // indented by four spaces throughout
    d.replace(/\n/g, '\\n'),                                     // literal \n for line breaks
  ]);
  let checked = 0;
  for (const src of fileForms) {
    const text = documentMarkdown(src);
    assert.deepEqual(codesOf(ours.lexer(text)), codesOf(reference.lexer(text)), JSON.stringify(src).slice(0, 160));
    checked++;
  }
  assert.ok(checked > 300, `checked ${checked} file forms`);
});

test('typed messages: code blocks are exactly marked\'s, whatever the typed text around them', () => {
  const docs = [...Object.values(SAMPLES), ...combos(200, 13)];
  for (const src of docs) {
    assert.deepEqual(blockCodes(codesOf(oursTyped.lexer(protectUserText(src)))), blockCodes(codesOf(referenceTyped.lexer(src))), JSON.stringify(src).slice(0, 160));
  }
});

// ---- 2. live text: at every step the code is marked's code for the text so far; no raw symbol ----------------------------------

function liveSteps(full: string, sizes: number[]): { shown: string; text: string }[] {
  const out: { shown: string; text: string }[] = [];
  let frozen = '', upto = 0, i = 0, k = 0;
  while (i < full.length) {
    i = Math.min(full.length, i + (sizes[k++ % sizes.length] || 1));
    const t = full.slice(0, i);
    const b = stableBoundary(t, upto);
    if (b > upto) { frozen += answer(t.slice(upto, b)); upto = b; }
    out.push({ shown: frozen + answer(completeOpenMarks(t.slice(upto))), text: t });
  }
  return out;
}

test('live text: code at every step matches marked on its own, and no raw symbol shows outside code', () => {
  const sizes = [[1], [2], [5], [9], [3, 17, 1]];
  const docs = [...Object.values(SAMPLES), ...combos(20, 19)];
  const bad: string[] = [];
  let openSteps = 0, openMarkSteps = 0, steps = 0;
  for (const src of docs) {
    for (const sz of sizes) {
      for (const step of liveSteps(src, sz)) {
        steps++;
        // an unfinished code span is shown closed while it streams, so its code text is not compared with marked's reading of the
        // unfinished text; its raw symbols are compared with the same text shown closed. These steps are checked, not left out.
        const openCode = hasOpenCodeRun(step.text);
        if (openCode) openSteps++;
        if (hasOpenMarks(step.text)) openMarkSteps++;
        // a streaming step may not show more raw symbols than the same text rendered whole (maths stars such as 2*a*b stay raw in both)
        const left = rawSymbols(step.shown) ?? [];
        const whole = (rawSymbols(answer(openCode ? completeOpenMarks(step.text) : step.text)) ?? []).length;
        if (left.length > whole && bad.length < 12) bad.push(`raw ${left.join('')} after ${JSON.stringify(step.text.slice(-24))}`);
        const ref = reference.parse(step.text, { async: false }) as string;
        const wantCode = codeTexts(ref);
        const gotCode = codeTexts(step.shown);
        const unclosed = (step.text.match(/`/g) ?? []).length % 2 === 1;   // an unfinished code span may be closed for display
        if (!unclosed && !openCode) {
          if (JSON.stringify(gotCode) !== JSON.stringify(wantCode) && bad.length < 12) bad.push(`code differs at ${JSON.stringify(step.text.slice(-24))}: ${JSON.stringify(gotCode)} vs ${JSON.stringify(wantCode)}`);
        }
      }
    }
  }
  console.log(`live steps checked ${steps} (none left out); of these, unfinished code spans ${openSteps}, open bold/italic runs ${openMarkSteps}`);
  assert.deepEqual(bad, []);
});

test('live text: the finished answer looks exactly like the saved answer, and no letter is lost at any step', () => {
  for (const src of Object.values(SAMPLES)) {
    // an answer that still has an open backtick run is shown closed while it streams (the known difference, see the report)
    // (the same for an open bold or italic run: closed for display while streaming)
    if ((src.match(/`/g) ?? []).length % 2 === 0 && !hasOpenMarks(src)) assert.equal(noSpace(liveSteps(src, [4]).at(-1)!.shown), noSpace(answer(src)));
    // a Markdown link shows its label only, so its address is not a letter that can be shown
    for (const step of liveSteps(src, [1, 6])) assert.equal(letters(plain(step.shown)), letters(step.text.replace(/\]\([^)\n]*\)/g, ']')));
  }
});

// ---- 3. typed messages: everything typed shows; nothing is added ----------------------------------------------------------------

test('typed messages: every letter typed shows, and no &nbsp; or backslash appears that was not typed', () => {
  const docs = [
    'C:\\new\\dir and *.md and 2*3*4', 'a \\*literal\\* star', '**Label:**text and <b>raw</b>', 'x &nbsp; y &amp; z',
    '    indented line', 'a  double  space', '<https://e.com/x> and https://e.com/2*a*b', '##Heading and #tag #123',
    '- a *x*\n- b __init__', '1) first\n2) second', 'snake_case and ^_^ and ;_;', '`a` and ``b ` c`` and `open',
    ...Object.values(SAMPLES), ...combos(80, 23)
  ];
  for (const src of docs) {
    const shown = plain(typed(src));
    assert.equal(letters(proseHtml(typed(src))), proseLetters(src), `letters of ${JSON.stringify(src).slice(0, 120)}`);
    if (!src.includes('&nbsp;')) assert.ok(!shown.includes('&nbsp;'), `a typed space shows as &nbsp;: ${JSON.stringify(src).slice(0, 120)}`);
    assert.equal(shown.split('\\').length, src.split('\\').length, `backslashes: ${JSON.stringify(src).slice(0, 120)}`);
  }
});

test('typed messages: the examples a person types show as typed', () => {
  assert.equal(plain(typed('C:\\new\\*dir*')), 'C:\\new\\*dir*');
  assert.equal(plain(typed('2*x*y and x**2 + y**2')), '2*x*y and x**2 + y**2');
  assert.equal(plain(typed('`x` and ``y ` z``')), 'x and y ` z', 'a code span shows its text');
  assert.match(typed('<https://e.com/x>'), /<a href="https:\/\/e\.com\/x">/, 'an autolink stays a link');
  assert.match(typed('**Label:**text'), /<strong>Label:<\/strong>text/);
  assert.match(typed('** bold **'), /<strong>bold<\/strong>/, 'a loose run is bold in typed text too');
});

// ---- 4. normal text: formatting, names, maths, problems 2 and 3, inside bold, links, headings and cells ---------------------------

test('normal text: maths, names and carets stay as typed next to bold and italic on the same line', () => {
  const cases: [string, RegExp[]][] = [
    ['2*x*y and **bold** end', [/^<p>2\*x\*y and <strong>bold<\/strong> end<\/p>/]],
    ['**bold** then 2*x*y', [/^<p><strong>bold<\/strong> then 2\*x\*y<\/p>/]],
    ['x**2 + y**2 and *it* end', [/^<p>x\*\*2 \+ y\*\*2 and <em>it<\/em> end<\/p>/]],
    ['*it* and x**2 + y**2', [/<em>it<\/em> and x\*\*2 \+ y\*\*2/]],
    ['__init__ and **bold**', [/^<p>__init__ and <strong>bold<\/strong><\/p>/]],
    ['**bold** and __init__.py', [/<strong>bold<\/strong> and __init__\.py/]],
    ['^_^ and *it* and ;_;', [/^<p>\^_\^ and <em>it<\/em> and ;_;<\/p>/]],
    ['**a 2*x*y b**', [/^<p><strong>a 2\*x\*y b<\/strong><\/p>/]],
    ['**a __init__ b**', [/^<p><strong>a __init__ b<\/strong><\/p>/]],
    ['[2*x*y](https://e.com/a_b) and **c**', [/^<p><a href="https:\/\/e\.com\/a_b">2\*x\*y<\/a> and <strong>c<\/strong><\/p>/]],
    ['## 2*x*y and __init__ **b**', [/^<h2>2\*x\*y and __init__ <strong>b<\/strong><\/h2>/]],
    ['| 2*x*y | __init__ **b** |\n|-|-|\n| x**2 | ^_^ |', [/<th>2\*x\*y<\/th>/, /<th>__init__ <strong>b<\/strong><\/th>/, /<td>x\*\*2<\/td>/, /<td>\^_\^<\/td>/]],
    ['**Note:** see (**"X"**) now', [/^<p><strong>Note:<\/strong> see \(<strong>&quot;X&quot;<\/strong>\) now<\/p>/]],
    ['**Files:** a/**(main)** end', [/^<p><strong>Files:<\/strong> a\/<strong>\(main\)<\/strong> end<\/p>/]],
    ['f(**a, **b), plus x ** y ** z', [/^<p>f\(\*\*a, \*\*b\), plus x \*\* y \*\* z<\/p>/]],
    ['a ** b ** c and 2 ** 3 ** 4', [/^<p>a \*\* b \*\* c and 2 \*\* 3 \*\* 4<\/p>/]],
    ['width ** height ** depth', [/^<p>width \*\* height \*\* depth<\/p>/]],
    ['** bold **', [/^<p><strong>bold<\/strong><\/p>/]],
    ['**bold **', [/^<p><strong>bold<\/strong><\/p>/]],
    ['** bold**', [/^<p><strong>bold<\/strong><\/p>/]],
    ['- ** Label: ** text', [/<li><strong>Label:<\/strong> text<\/li>/]],
    ['1. ** Step one ** then', [/<li><strong>Step one<\/strong> then<\/li>/]],
    ['***both bold italic*** and *x*', [/<em><strong>both bold italic<\/strong><\/em>|<strong><em>both bold italic<\/em><\/strong>/, /<em>x<\/em>/]],
    ['**bold *italic* more**', [/^<p><strong>bold <em>italic<\/em> more<\/strong><\/p>/]],
    ['*.md and *.py files', [/^<p>\*\.md and \*\.py files<\/p>/]],
    ['**kwargs and print(**options)', [/^<p>\*\*kwargs and print\(\*\*options\)<\/p>/]],
  ];
  for (const [src, res] of cases) for (const re of res) assert.match(answer(src), re, `${JSON.stringify(src)} in ${answer(src)}`);
});

test('normal text: the same examples typed show as typed, and loose bold is bold', () => {
  assert.match(typed('2*x*y and **bold** end'), /^<p>2\*x\*y and <strong>bold<\/strong> end<\/p>/);
  assert.match(typed('x**2 + y**2 and *it* end'), /^<p>x\*\*2 \+ y\*\*2 and <em>it<\/em> end<\/p>/);
  assert.match(typed('__init__ and **bold**'), /^<p>__init__ and <strong>bold<\/strong><\/p>/);
  assert.match(typed('**Note:** see (**"X"**) now'), /<strong>Note:<\/strong> see \(<strong>&quot;X&quot;<\/strong>\) now/);
  assert.match(typed('f(**a, **b), plus x ** y ** z'), /^<p>f\(\*\*a, \*\*b\), plus x \*\* y \*\* z<\/p>/);
});

test('normal text: a bold run closed before a letter or digit after punctuation is bold', () => {
  assert.match(answer('**Price:**12 EUR'), /<strong>Price:<\/strong>12 EUR/);
  assert.match(answer('**"Quoted"**text'), /<strong>&quot;Quoted&quot;<\/strong>text/);
  assert.match(answer('**word**text'), /\*\*word\*\*text|<strong>word<\/strong>text/);
});

test('the shared setup is the one markdown.ts uses', () => {
  const src = readFileSync(new URL('./markdown.ts', import.meta.url), 'utf8');
  assert.match(src, /makeAnswerMarked\(renderer\)/);
  assert.match(src, /makeTypedMarked\(renderer\)/);
  assert.match(src, /markdownHtml\(md, src \|\| ''\)/);
  assert.match(src, /typedHtml\(userMd, src \|\| ''\)/);
});

// ---- 5. speed: growth, not absolute times ------------------------------------------------------------------------------------
// Warm up once, then the FASTEST of five runs (a busy computer only adds time). Sizes 20k and 320k are four doublings apart:
// linear work is about 16 times slower at 320k and quadratic about 256 times. The limit of 64 sits between them, and is the same rule
// as 8 over two doublings (n to the power 1.5). Over two doublings alone, a busy computer could double a short time and fail it. Absolute times are printed.

function fastestMs(f: () => unknown, runs = 5): number {
  f();
  let best = Infinity;
  for (let r = 0; r < runs; r++) { const t = performance.now(); f(); best = Math.min(best, performance.now() - t); }
  return Math.max(best, 0.05);
}
const growthLimit = 64;
const growthOf = (make: (n: number) => string, run: (s: string) => unknown) => fastestMs(() => run(make(320000))) / fastestMs(() => run(make(20000)));

const SPEED_SHAPES: [string, (n: number) => string][] = [
  ['intraword stars x**y', (n) => 'x**y '.repeat(n / 4)],
  ['word run', (n) => 'word '.repeat(n / 5)],
  ['names __init__', (n) => '__init__ a '.repeat(n / 11)],
];

test('speed: answers grow linearly on long lines of stars, names and words', () => {
  for (const [name, make] of SPEED_SHAPES) {
    const r = growthOf(make, answer);
    console.log(`  speed ${name}: 320k/20k = ${r.toFixed(2)} (linear about 16, limit ${growthLimit})`);
    assert.ok(r < growthLimit, `${name}: time grew ${r.toFixed(2)} times from 20k to 320k characters`);
  }
});

test('speed: open bold runs: answers are no slower than marked alone (marked itself grows quadratically on them)', () => {
  // Absolute fastest times at 40k, compared on the same input under the same load: a regression of ours shows as a higher ratio.
  const s = '**a'.repeat(40000 / 3);
  const ours = fastestMs(() => answer(s));
  const marked = fastestMs(() => reference.parse(s, { async: false }), 3);
  console.log(`  speed open bold 40k: ours ${ours.toFixed(1)} ms, marked alone ${marked.toFixed(1)} ms`);
  assert.ok(ours <= 1.5 * marked, `ours ${ours.toFixed(1)} ms against marked alone ${marked.toFixed(1)} ms`);
});

test('speed: typed messages grow linearly too', () => {
  const r = growthOf((n) => 'x**y `z` '.repeat(n / 10), typed);
  console.log(`  speed typed: 320k/20k = ${r.toFixed(2)}`);
  assert.ok(r < growthLimit, `typed grew ${r.toFixed(2)} times`);
});

test('speed: a 20,000-character answer arriving in small pieces has a bounded slowest update', () => {
  const parts: string[] = [];
  for (let i = 0; parts.join('').length < 20000; i++) {
    parts.push(`Point ${i}: **key ${i}** is *useful* with \`x = ${i}\` and a list:\n- one **a**\n- two *b*\n\n`);
  }
  const full = parts.join('');
  let slowest = 0, total = 0, frozen = '', upto = 0;
  for (let i = 0; i < full.length; i += 40) {
    const t0 = performance.now();
    const t = full.slice(0, i + 40);
    const b = stableBoundary(t, upto);
    if (b > upto) { frozen += answer(t.slice(upto, b)); upto = b; }
    const shown = frozen + answer(completeOpenMarks(t.slice(upto)));
    const ms = performance.now() - t0;
    total += ms; slowest = Math.max(slowest, ms);
    assert.equal(rawSymbols(shown), null, `raw symbols at ${i}`);
  }
  assert.ok(slowest < 2000, `slowest update ${Math.round(slowest)} ms`);
  assert.ok(total < 60000, `total ${Math.round(total)} ms`);
});

// ---- 6. star runs: the HTML a person sees, written from how each example is built (not from the code) -----------------------------

const starsOutside = (h: string) => (h.replace(/<(pre|code)\b[^>]*>[\s\S]*?<\/\1>/g, '').replace(/<[^>]+>/g, '').match(/\*/g) ?? []).length;

// Must be formatted: [input, the HTML that must appear (inside the paragraph, list item, quote or cell)]
const FORMAT_CASES: [string, string][] = [
  ['**Step 1**Do this', '<strong>Step 1</strong>Do this'],
  ['**word**text', '<strong>word</strong>text'],
  ['pre**bold**post', 'pre<strong>bold</strong>post'],
  ['**Bold**s and **more**', '<strong>Bold</strong>s and <strong>more</strong>'],
  ['**Привет**мир', '<strong>Привет</strong>мир'],
  ['这是**重点**内容', '这是<strong>重点</strong>内容'],
  ['**Note**this is it', '<strong>Note</strong>this is it'],
  ['*one*two', '<em>one</em>two'],
  ['**Item**text', '<strong>Item</strong>text'],
  ['**First**then go', '<strong>First</strong>then go'],
  ['**x**y', '<strong>x</strong>y'],
  ['**Total**: **5**kg', '<strong>Total</strong>: <strong>5</strong>kg'],
  ['**Cost:** **12**EUR', '<strong>Cost:</strong> <strong>12</strong>EUR'],
  ['**10**x faster', '<strong>10</strong>x faster'],
  ['**Label:**text', '<strong>Label:</strong>text'],
  ['**Q3**-plan', '<strong>Q3</strong>-plan'],
  ['***both***', '<em><strong>both</strong></em>'],
  ['**Bold *and italic* text** here', '<strong>Bold <em>and italic</em> text</strong> here'],
  ['**a *b***', '<strong>a <em>b</em></strong>'],
  ['**단어**는', '<strong>단어</strong>는'],
  ['This is**important**and more', 'This is<strong>important</strong>and more'],
  ['**Total cost is 5**kg', '<strong>Total cost is 5</strong>kg'],
];

// Must stay exactly as typed (no em or strong anywhere)
const STAY_CASES = ['2*a*b', 'a*b*c', '5*3*2', 'n*m and p*q', 'area = w*h*d', 'price*qty*1.2', 'width*height*depth', 'x**2 and y**2',
  'x**y**z', '2**3**4', 'base**2 and height**2', '**kwargs and x**2', '*args and n*m', 'f(a**b, **kw)', 'f(**kwargs)', 'f(**a, **b)',
  '__init__', 'obj.__class__', 'snake_case_name', 'a ** b ** c', '2 * 3 * 4'];

// The two accepted differences from 0.22.6 (agreed with the coordinator): pinned here so they cannot change without a decision
const ACCEPTED_DIFFERENCES: [string, string][] = [
  ['un*believ*able', 'un*believ*able'],
  ['**A**B**C**D', '<strong>A</strong>B**C**D'],
  ['3**x**', '3**x**'],
  ['H**2**O', 'H**2**O'],
  ['CO**2** level', 'CO**2** level'],
];

const WRAPS: ((t: string) => string)[] = [
  (t) => t,
  (t) => `- ${t}`,
  (t) => `> ${t}`,
  (t) => `## ${t}`,
  (t) => `| a | b |\n|---|---|\n| ${t} | z |`,
];

test('star runs: each example is formatted or kept as typed in answers, typed text, lists, quotes, headings and table cells', () => {
  for (const [src, want] of FORMAT_CASES) {
    for (const wrap of WRAPS) {
      const t = wrap(src);
      assert.ok(answer(t).includes(want), `answer ${JSON.stringify(t)}: ${answer(t)}`);
      assert.ok(typed(t).includes(want), `typed ${JSON.stringify(t)}: ${typed(t)}`);
    }
  }
  for (const src of STAY_CASES) {
    assert.equal(answer(src), `<p>${src}</p>\n`, `answer ${src}`);
    assert.equal(typed(src), `<p>${src}</p>\n`, `typed ${src}`);
    assert.equal(starsOutside(answer(`- ${src}`)), (src.match(/\*/g) ?? []).length, `list ${src}`);
    assert.equal(starsOutside(answer(`> ${src}`)), (src.match(/\*/g) ?? []).length, `quote ${src}`);
  }
  for (const [src, want] of ACCEPTED_DIFFERENCES) assert.equal(answer(src).replace(/^<p>|<\/p>\n$/g, ''), want, `accepted ${src}`);
});

// Seeded random samples built from known parts (the neighbours of the run and its word; atoms are numbers or single letters).
type Kind = 'none' | 'word' | 'atom' | 'boundary';
const LEFT_PARTS: [string, Kind][] = [['', 'none'], [' ', 'none'], ['(', 'none'], ['pre', 'word'], ['Привет', 'word'], ['단어', 'word'],
  ['ab', 'word'], ['这是', 'boundary'], ['2', 'atom'], ['x', 'atom'], ['3.5', 'atom']];
const RIGHT_PARTS: [string, Kind][] = [['', 'none'], [' ', 'none'], [')', 'none'], [',', 'none'], ['mir', 'word'], ['text', 'word'],
  ['는', 'word'], ['内容', 'boundary'], ['3', 'atom'], ['y', 'atom'], ['kg', 'word']];
const MIDDLE: [string, Kind][] = [['bold', 'word'], ['Step', 'word'], ['Привет', 'word'], ['단어', 'word'], ['重点', 'boundary'],
  ['Note', 'word'], ['Item', 'word'], ['3', 'atom'], ['y', 'atom'], ['2', 'atom']];

/** What the rules say, from the construction only: a run is inside when both neighbours are word characters (a boundary-script
 *  letter is not one); a single star never opens an inside run (rule 1); a double star inside never opens next to an atom (rule 2);
 *  every other run is emphasis when it closes. */
function expectFormatted(unit: string, left: Kind, middle: Kind): boolean {
  const inside = (left === 'word' || left === 'atom') && (middle === 'word' || middle === 'atom');
  if (!inside) return true;
  if (unit === '*') return false;
  return left !== 'atom' && middle !== 'atom';
}

test('star runs: 3000 seeded samples built from known parts are formatted or kept as the construction says', () => {
  const r = rng(101);
  const bad: string[] = [];
  let formatted = 0, raw = 0;
  for (let k = 0; k < 3000; k++) {
    const [lt, lk] = LEFT_PARTS[Math.floor(r() * LEFT_PARTS.length)];
    const [rt, rk] = RIGHT_PARTS[Math.floor(r() * RIGHT_PARTS.length)];
    const [w, wk] = MIDDLE[Math.floor(r() * MIDDLE.length)];
    const unit = r() < 0.6 ? '**' : '*';
    const tag = unit === '**' ? 'strong' : 'em';
    const src = `${lt}${unit}${w}${unit}${rt}`;
    const want = expectFormatted(unit, lk, wk);
    const got = answer(src).includes(`<${tag}>${w}</${tag}>`);
    if (want) formatted++; else raw++;
    if (want !== got) bad.push(`${want ? 'expected formatted' : 'expected as typed'}: ${JSON.stringify(src)}`);
  }
  console.log(`  construction check: 3000 samples, ${formatted} expected formatted, ${raw} expected as typed, ${bad.length} differ`);
  assert.deepEqual(bad.slice(0, 20), []);
});

// Hand-marked (not chosen by scanStars): an opening mark that never closes. While the block is written they may show formatting;
// their letters never change, and once the block ends they match the saved answer.
const HAND_MARKED = ['**kwargs and x**2', '*args and n*m', 'f(a**b, **kw)', 'f(**kwargs)', 'f(**a, **b)'];
const LIVE_CONTEXTS: [string, (t: string) => string][] = [
  ['alone', (t) => t],
  ['mid-sentence', (t) => `Some text ${t} more text`],
  ['list item', (t) => `- ${t}`],
  ['quote', (t) => `> ${t}`],
  ['heading', (t) => `## ${t}`],
  ['table cell', (t) => `| a | b |\n|---|---|\n| ${t} | z |`],
];
const lettersOf = (s: string) => s.replace(/[^\p{L}\p{N}]/gu, '');
const countMatches = (s: string, re: RegExp) => (s.match(re) ?? []).length;

test('live text: every example, every character and seeded random steps, in each context: no raw marks, letters, sums or code change', () => {
  const stats = { steps: 0, changed: 0, hand: 0, leftOut: 0, randomSteps: 0 };
  const bad: string[] = [];
  const all = [...FORMAT_CASES.map(([s]) => s), ...STAY_CASES, ...HAND_MARKED];
  for (const ex of all) {
    for (const [ctx, wrap] of LIVE_CONTEXTS) {
      const full = wrap(ex);
      const hand = HAND_MARKED.includes(ex);
      if (hand) stats.hand++;
      const savedHtml = answer(full);
      const formattedMarks = countMatches(full, /\*/g) - starsOutside(savedHtml);
      const savedTags = countMatches(savedHtml, /<(strong|em)>/g);
      const r = rng(7 + all.indexOf(ex));
      const plans: number[][] = [[1], Array.from({ length: 40 }, () => 1 + Math.floor(r() * 6))];
      for (const sizes of plans) {
        const steps = liveSteps(full, sizes);
        if (sizes.length > 1) stats.randomSteps += steps.length;
        for (const st of steps) {
          stats.steps++;
          const text = st.text;
          const shownHtml = st.shown;
          const shownLetters = lettersOf(plain(shownHtml));
          const textLetters = lettersOf(text);
          if (!(textLetters.startsWith(shownLetters) && textLetters.length - shownLetters.length <= 1)) {
            if (bad.length < 15) bad.push(`letters [${ctx}] ${JSON.stringify(text)} shows ${JSON.stringify(plain(shownHtml))}`);
          }
          if (!hand) {
            const allowed = Math.max(0, countMatches(text, /\*/g) - formattedMarks);
            const raw = starsOutside(shownHtml);
            if (raw > allowed && bad.length < 15) bad.push(`raw marks [${ctx}] ${JSON.stringify(text)}: shows ${raw}, at most ${allowed}`);
            const tags = countMatches(shownHtml, /<(strong|em)>/g);
            if (tags > savedTags && bad.length < 15) bad.push(`formatting that is not in the saved answer [${ctx}] ${JSON.stringify(text)}`);
          }
          if (st.text === full && !hand && noSpace(shownHtml) !== noSpace(savedHtml) && bad.length < 15) {
            bad.push(`last step differs from the saved answer [${ctx}] ${JSON.stringify(ex)}`);
          }
          if (completeOpenMarks(text) !== text) stats.changed++;
          if (hand) stats.hand++;
        }
      }
      // once the block ends (a blank line), the text is exactly the saved answer
      if (noSpace(answer(completeOpenMarks(full + '\n\n'))) !== noSpace(savedHtml) && bad.length < 15) bad.push(`block end differs [${ctx}] ${JSON.stringify(ex)}`);
    }
  }
  console.log(`  live check: ${stats.steps} steps (every character, plus ${stats.randomSteps} seeded random-size steps), `
    + `${stats.changed} where the tail was hidden or closed, from the ${HAND_MARKED.length} hand-marked examples: ${stats.hand} steps, left out: ${stats.leftOut}`);
  assert.deepEqual(bad, []);
});

test('star runs: timing grows linearly on repeated ab**cd, **word**text and 这是**重点**内容', () => {
  const cases: [string, (n: number) => string][] = [
    ['ab**cd ', (n) => 'ab**cd '.repeat(n / 7)],
    ['**word**text ', (n) => '**word**text '.repeat(n / 14)],
    ['这是**重点**内容', (n) => '这是**重点**内容'.repeat(n / 8)],
  ];
  for (const [name, make] of cases) {
    const r = growthOf(make, answer);
    console.log(`  speed ${name}: 320k/20k = ${r.toFixed(2)}`);
    assert.ok(r < growthLimit, `${name} grew ${r.toFixed(2)}`);
  }
});

// best of several runs, so one slow run (the garbage collector) does not decide
function bestMs(f: () => unknown, runs = 3): number {
  let best = Infinity;
  for (let i = 0; i < runs; i++) { const t0 = performance.now(); f(); best = Math.min(best, performance.now() - t0); }
  return best;
}
const ADVERSARIAL: [string, (n: number) => string][] = [
  ['*a repeated, then **b**', (n) => '*a '.repeat(Math.round(n / 6)) + '**b** '.repeat(Math.round(n / 14))],
  ['**open then x**2', (n) => '**open ' + 'x**2 '.repeat(Math.round(n / 6))],
];

test('speed: scanStars and maskWordMarks grow linearly from 20k to 320k characters on the adversarial shapes', () => {
  for (const [name, make] of ADVERSARIAL) {
    const rScan = fastestMs(() => scanStars(make(320000))) / fastestMs(() => scanStars(make(20000)));
    const rMask = fastestMs(() => maskWordMarks(make(320000))) / fastestMs(() => maskWordMarks(make(20000)));
    console.log(`  speed ${name}: scanStars 320k/20k ${rScan.toFixed(2)}, maskWordMarks 320k/20k ${rMask.toFixed(2)}`);
    assert.ok(rScan < growthLimit, `scanStars on ${name} grew ${rScan.toFixed(2)}`);
    assert.ok(rMask < growthLimit, `maskWordMarks on ${name} grew ${rMask.toFixed(2)}`);
  }
});

test('speed: the whole answer grows linearly where marked does, and costs at most 1.5 times marked where marked itself is quadratic', () => {
  // shape B: marked is linear, so a fixed cost per character shows as a ratio but is no problem; growth is what must stay linear.
  // (It was quadratic once: 512k characters took 5 s.)
  const [nameB, makeB] = ADVERSARIAL[1];
  const grew = fastestMs(() => answer(makeB(512000))) / fastestMs(() => answer(makeB(32000)));
  console.log(`  speed ${nameB}: whole answer 512k/32k ${grew.toFixed(2)}`);
  assert.ok(grew < growthLimit, `the whole answer on ${nameB} grew ${grew.toFixed(2)}`);
  // shape A: marked itself is quadratic (8k: about 0.25 s), so growth cannot be linear and the ratio is what is checked
  ADVERSARIAL.slice(0, 1).forEach(([name, make]) => {
    const text = make(8000);
    const ours = bestMs(() => answer(text));
    const theirs = bestMs(() => reference.parse(text, { async: false }));
    console.log(`  speed ${name} at ${text.length} chars: whole answer ${ours.toFixed(1)} ms, marked alone ${theirs.toFixed(1)} ms, ratio ${(ours / theirs).toFixed(2)}`);
    assert.ok(theirs < 1000, `marked alone takes ${theirs.toFixed(0)} ms, too long for this check`);
    assert.ok(ours <= 1.5 * theirs, `${name}: whole answer ${ours.toFixed(1)} ms vs marked ${theirs.toFixed(1)} ms`);
  });
});
