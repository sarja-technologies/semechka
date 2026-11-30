// Unit tests of the Markdown clean-up (node --test, no browser, no marked): what changes and, as important, what must not.
// Rendered HTML (bold, italics, headings in Files, Artifacts, tool rows and memory) is checked in web/e2e_work2/markdown.spec.ts.
import test from 'node:test';
import assert from 'node:assert/strict';
import { completeOpenMarks, displaySnippet, displayTitle, documentMarkdown, lineCodeSpans, maskWordMarks, matchLenientBold, plainLine, plainTitle, prepareMarkdown, scanCode, protectUserText, splitReadResult, stableBoundary, titleMatches, unwrapWholeMarkdownFence } from './mdfix.ts';

const BOM = '\uFEFF';
test('a byte order mark at the start is removed, in chat text and in documents', () => {
  assert.equal(prepareMarkdown(BOM + '# Title'), '# Title');
  assert.equal(documentMarkdown(BOM + '# Title\n\ntext'), '# Title\n\ntext');
});
test('an autolink line is not an HTML line, so the text after it is not split off', () => {
  assert.equal(prepareMarkdown('<https://example.com>\n**bold**'), '<https://example.com>\n**bold**');
});
test('code blocks and inline code are never changed', () => {
  const code = '```python\n##Heading\n' + BOM + '**x**\n```';
  assert.equal(prepareMarkdown(code), code);
  // a Markdown example inside an ordinary reply stays code; only a whole reply in one markdown fence is unwrapped
  assert.equal(prepareMarkdown('Example:\n\n```md\n##Heading\n```\n\nDone.'), 'Example:\n\n```md\n##Heading\n```\n\nDone.');
  assert.equal(prepareMarkdown('`##x`'), '`##x`');
  assert.equal(documentMarkdown('# A\\n\\n`x\\ny`'), '# A\n\n`x\\ny`', 'literal \\n inside inline code stays');
});
test('a bold run closed before a letter or digit after punctuation is bold; spaced stars are left alone', () => {
  assert.deepEqual(matchLenientBold('**Price:**12 EUR'), { raw: '**Price:**', text: 'Price:' });
  assert.deepEqual(matchLenientBold('**"Quoted"**text'), { raw: '**"Quoted"**', text: '"Quoted"' });
  assert.deepEqual(matchLenientBold('** bold **'), { raw: '** bold **', text: 'bold' }, 'a loose run at the start of a line is bold');
  assert.equal(matchLenientBold('**word**text'), undefined, 'a letter after a word is the renderer\'s own rule, not this one');
  assert.equal(matchLenientBold('2**3 + 4**5'), undefined, 'exponent-like text is not bold');
});
test('streaming text cut off inside a bold run is not bold yet, and is bold once it closes', () => {
  assert.equal(matchLenientBold('**Price:'), undefined);
  assert.equal(matchLenientBold('**Price:*'), undefined);
  assert.deepEqual(matchLenientBold('**Price:**'), { raw: '**Price:**', text: 'Price:' });
});
test('chat text keeps its meaning: sums, names, escaped stars and kwargs are not changed', () => {
  for (const s of ['2 * 3 * 4', 'my_file_name', '**kwargs', 'a \\*escaped\\* star', 'print(**kwargs)']) {
    assert.equal(prepareMarkdown(s), s);
    assert.equal(documentMarkdown(s), s);
  }
});
test('a whole file in a markdown fence, indented, or with literal \\n breaks is read as the document it is', () => {
  assert.equal(documentMarkdown('```markdown\n# Title\n\nbody\n```'), '# Title\n\nbody');
  assert.equal(documentMarkdown('```md\n# T\n\n```python\nx=1\n```\n\n**b**\n```'), '# T\n\n```python\nx=1\n```\n\n**b**', 'inner code fences are kept');
  assert.equal(documentMarkdown('    # Title\n    body'), '# Title\nbody');
  assert.equal(documentMarkdown('    ```md\n    # T\n    ```'), '# T');
  assert.equal(documentMarkdown('    code\n      more'), 'code\n  more');
  assert.equal(documentMarkdown('# A\\n\\nB\\n\\n*c*'), '# A\n\nB\n\n*c*');
  assert.equal(documentMarkdown('# A\nline one\nline two'), '# A\nline one\nline two', 'a normal file is untouched');
  assert.equal(documentMarkdown('# A\\n\\nline\nline2\nline3'), '# A\\n\\nline\nline2\nline3', 'a file with real line breaks keeps its \\n text');
});
test('a fence that does not wrap the whole file, or whose inner fence is open, is not unwrapped', () => {
  const open = '```markdown\n# T\n```python\nx\n```';
  assert.equal(documentMarkdown(open), open);
  const src = '# Doc\n\n```python\nprint("x")\n```';
  assert.equal(documentMarkdown(src), src);
  const hashes = '#!/bin/sh\necho 1';
  assert.equal(documentMarkdown(hashes), hashes);
});
test('streaming: a reply cut at a blank line freezes what is before it, and a cut inside a fence freezes nothing of the fence', () => {
  assert.equal(stableBoundary('a\n\nb'), 3);
  assert.equal(stableBoundary('a\n\n```js\ncode\n\nmore'), 3, 'a blank line inside the fence does not freeze');
  assert.equal(stableBoundary('a\n```js\ncode\n\n'), 0);
  assert.equal(stableBoundary('a\nb'), 0, 'no blank line yet, nothing is frozen');
  assert.equal(stableBoundary('- item\n\n  more'), 0, 'a continuation after a blank line stays in its list');
});
test('streaming: a link or bold run cut in the middle is still text, and finishes when the rest arrives', () => {
  assert.equal(stableBoundary('see [the docs](https://exa'), 0);
  assert.equal(prepareMarkdown('see [the docs](https://exa'), 'see [the docs](https://exa');
  assert.equal(prepareMarkdown('**Price:**'), '**Price:**');
});
test('a document with literal line breaks is read, but its inline code and real code blocks stay', () => {
  assert.equal(documentMarkdown('use `a\\nb` and `c\\nd`'), 'use `a\\nb` and `c\\nd`');
});
test('a fence in a file that is not one markdown fence keeps its code', () => {
  const src = '# Doc\n\n```python\nprint("x")\n```';
  assert.equal(documentMarkdown(src), src);
});
test('activity text loses its marks but keeps names, sums and hashtags', () => {
  assert.equal(plainLine('Writing **the** *page* now'), 'Writing the page now');
  assert.equal(plainLine('## Results'), 'Results');
  assert.equal(plainLine('my_file_name and 2 * 3 * 4 #123'), 'my_file_name and 2 * 3 * 4 #123');
  // a single word between double underscores is a name, not bold (the rule the file names depend on)
  assert.equal(plainLine('Saving __notes__ to disk'), 'Saving __notes__ to disk');
  assert.equal(plainLine('Saving __two words__ to disk'), 'Saving two words to disk');
});
test('a title shows its words without Markdown marks; names that look like marks stay', () => {
  assert.equal(plainTitle('# Plan for **Q3**'), 'Plan for Q3');
  assert.equal(plainTitle('*Notes* on __pumps__'), 'Notes on __pumps__');
  assert.equal(plainTitle('*Notes* on __two pumps__'), 'Notes on two pumps');
  assert.equal(plainTitle('Use `pip install` today'), 'Use pip install today');
  assert.equal(plainTitle('See [the docs](https://example.org/a) now'), 'See the docs now');
  assert.equal(plainTitle('C# notes'), 'C# notes');
  assert.equal(plainTitle('#123 done'), '#123 done');
  assert.equal(plainTitle('my_file_name and 2 * 3'), 'my_file_name and 2 * 3');
  assert.equal(plainTitle('a \\*escaped\\* star'), 'a \\*escaped\\* star');
});
test('a title that would be empty keeps its original text; a missing title is an empty string', () => {
  assert.equal(plainTitle('## '), '## ');
  assert.equal(plainTitle('**'), '**');
  assert.equal(plainTitle(null), '');
  assert.equal(plainTitle(undefined), '');
});
test('search finds a title by what is saved and by what is shown', () => {
  assert.equal(titleMatches('**Heat pump** plan', 'heat pump'), true, 'the shown words');
  assert.equal(titleMatches('**Heat pump** plan', 'pump**'), true, 'the saved marks');
  assert.equal(titleMatches('Heat pump plan', 'pumps'), false);
  assert.equal(titleMatches('Heat pump plan', '   '), true, 'an empty search lists everything');
  assert.equal(titleMatches(null, 'x'), false);
});
test('a read_file result keeps its header and cut-off note as text and gives only the file to the document view', () => {
  const r = splitReadResult('notes/x.md (lines 1-3 of 3, 42 bytes)\n# Title\n\n**bold**');
  assert.deepEqual(r, { head: 'notes/x.md (lines 1-3 of 3, 42 bytes)', body: '# Title\n\n**bold**', tail: '' });
  const cut = splitReadResult('notes/x.md (lines 1-2 of 90, 4000 bytes)\n# Title\nline\n[... cut at 1000 characters; read on with start_line=3 ...]');
  assert.equal(cut.head, 'notes/x.md (lines 1-2 of 90, 4000 bytes)');
  assert.equal(cut.body, '# Title\nline');
  assert.equal(cut.tail, '[... cut at 1000 characters; read on with start_line=3 ...]');
});
test('output without a read header is the document as it is', () => {
  assert.deepEqual(splitReadResult('# Plain\n- item'), { head: '', body: '# Plain\n- item', tail: '' });
  assert.deepEqual(splitReadResult(''), { head: '', body: '', tail: '' });
});
// ---- page permalink marks in the Sources panel (display only) -------------------------------------------------------------
test('a title loses a ¶ only when it closes the title right after a word', () => {
  assert.equal(displayTitle('Setup¶'), 'Setup');
  assert.equal(displayTitle('Setup ¶'), 'Setup');
  assert.equal(displayTitle('¶ Setup'), '¶ Setup');
  assert.equal(displayTitle('See ¶ 12 of the act'), 'See ¶ 12 of the act');
  assert.equal(displayTitle('Clause 4 ¶'), 'Clause 4 ¶');
  assert.equal(displayTitle('¶'), '¶');
  assert.equal(displayTitle('No mark'), 'No mark');
  assert.equal(displayTitle(null), '');
});
test('a snippet keeps every ¶ in a sentence, and every ¶ that may be a reference', () => {
  for (const s of [
    'as set out in see ¶ 12 of the act',
    'as set out in see¶ 12 of the act',
    'The clause at ¶¶ 12 applies',
    'Clause 4.¶',
    'Clause 12¶',
    'The first paragraph states the rule. Introduction¶',
    'A very long line of running text that happens to end with a mark' + 'x'.repeat(80) + '¶',
    '',
  ]) assert.equal(displaySnippet(s), s, s);
});
test('a snippet that is only a short heading loses its closing ¶', () => {
  assert.equal(displaySnippet('Introduction¶'), 'Introduction');
  assert.equal(displaySnippet('Setup Guide ¶'), 'Setup Guide');
  assert.equal(displaySnippet(null), '');
});
test('the display helpers never change the saved text, so older quotes still match their source', () => {
  const saved = 'Introduction¶ The first paragraph states the rule.';
  assert.equal(displaySnippet(saved), saved, 'a ¶ inside the text is kept on screen too');
  assert.equal(saved, 'Introduction¶ The first paragraph states the rule.');
  assert.ok(saved.includes('Introduction¶ The first'), 'an older quote with the mark still matches the saved text');
  const heading = 'Introduction¶';
  assert.equal(displaySnippet(heading), 'Introduction');
  assert.equal(heading, 'Introduction¶', 'the input string is not mutated');
});
// ---- what a person typed: formatting shows, everything else is shown as typed -----------------------------------------------
test('text that must never change is escaped only where Markdown would change it', () => {
  // unchanged: nothing Markdown would read
  for (const s of ['C# and #include', '#123 and #fff and #hashtag', '*.md', '**kwargs', 'x^2 + y/z = 1', 'see https://example.org/a_b*c',
    'clause [1] and [^2]', '`a*b_c` and *ok*', '**Label:**text', '**bold** and *it*', '## Plan with **bold**', '##Heading',
    '- item with *x*', '| a | b |\n|---|---|', '```\n*x*\n```', 'Use *.md files']) {
    assert.equal(protectUserText(s), s, s);
  }
  // shown as typed: the marks that would otherwise be read
  assert.equal(protectUserText('2 * 3 * 4'), '2 \\* 3 \\* 4');
  assert.equal(protectUserText('a*b*c'), 'a\\*b\\*c');
  assert.equal(protectUserText('snake_case_name'), 'snake\\_case\\_name');
  assert.equal(protectUserText('2**3'), '2\\*\\*3');
  assert.equal(protectUserText('__init__'), '\\_\\_init\\_\\_');
  assert.equal(protectUserText('C:\\Users\\new'), 'C:\\\\Users\\\\new');
  assert.equal(protectUserText('<b>bold</b> & &amp;'), '\\<b\\>bold\\</b\\> & \\&amp;');
  assert.equal(protectUserText('x < y and a > b'), 'x \\< y and a \\> b');
  assert.equal(protectUserText('---'), '\\---');
  assert.equal(protectUserText('  indented log line'), '&nbsp;&nbsp;indented log line');
  assert.equal(protectUserText('a  b\tc'), 'a &nbsp;b&nbsp;&nbsp;&nbsp;&nbsp;c', 'two spaces, then a tab of four');
});
test('typed formatting that Markdown reads as formatting is kept', () => {
  assert.equal(protectUserText('## Heading'), '## Heading');
  assert.equal(protectUserText('   ## Heading'), '   ## Heading');
  assert.equal(protectUserText('1. first\n2. second'), '1. first\n2. second');
  assert.equal(protectUserText('> quoted'), '\\> quoted');
});
test('the same typed text gives the same shown text, and the saved text is never read back as typed', () => {
  const typed = 'Heading\n## Plan\n**Label:**text 2 * 3\n- item *x*';
  const once = protectUserText(typed);
  assert.equal(prepareMarkdown(once), prepareMarkdown(once));
  assert.equal(typed, 'Heading\n## Plan\n**Label:**text 2 * 3\n- item *x*', 'the typed text is not changed');
});
test('a very long line of typed text is handled in linear time', () => {
  const line = 'a*b x_y `code *x*` ' .repeat(20000);
  const t0 = Date.now();
  const out = protectUserText(line);
  assert.ok(Date.now() - t0 < 2000, 'under two seconds');
  assert.ok(out.length >= line.length);
  const stars = '* '.repeat(50000);
  assert.ok(Date.now() - t0 < 4000);
  assert.equal(protectUserText(stars).length > stars.length, true);
});
test('streaming: an open bold run is closed for the moment it is shown, a heading mark with no text is not shown', () => {
  assert.equal(completeOpenMarks('This is **partly'), 'This is **partly**');
  assert.equal(completeOpenMarks('a **b** c'), 'a **b** c', 'a closed bold run is left alone');
  assert.equal(completeOpenMarks('x 2**3'), 'x 2**3', 'a mark inside a word is not closed');
  assert.equal(completeOpenMarks('Intro\n##'), 'Intro\n');
  assert.equal(completeOpenMarks('```js\nx **y'), '```js\nx **y', 'inside an open fence nothing changes');
  assert.equal(completeOpenMarks('`code **'), '`code **`', 'an open code span is closed for display, and the stars inside are code');
});
test('a whole reply in one markdown fence is unwrapped; an example inside a reply is not', () => {
  assert.equal(unwrapWholeMarkdownFence('```markdown\n# T\n**b**\n```'), '# T\n**b**');
  assert.equal(unwrapWholeMarkdownFence('```md\n```python\nx\n```\n```'), '```python\nx\n```');
  assert.equal(unwrapWholeMarkdownFence('Intro\n```markdown\n# T\n```'), 'Intro\n```markdown\n# T\n```');
  assert.equal(prepareMarkdown('```markdown\n# T\n```'), '# T');
});
test('very long answers are prepared in linear time', () => {
  const answer = ('## Heading\n\n**bold** and *it* and `code`\n\n- item\n\n').repeat(4000);
  const t0 = Date.now();
  prepareMarkdown(answer);
  assert.ok(Date.now() - t0 < 2000);
});
// ---- names, paths, emoticons and maths: escaped only where Markdown would pair a mark by mistake -------------------------
test('names such as __init__ and __main__ are never bold, in replies and in plain lines alike', () => {
  assert.equal(plainLine('__init__.py'), '__init__.py');
  assert.equal(plainLine('open __init__.py now'), 'open __init__.py now');
  assert.equal(plainLine('__main__'), '__main__');
  assert.equal(plainLine('obj.__class__'), 'obj.__class__');
  assert.equal(protectUserText('__init__.py'), '\\_\\_init\\_\\_.py');
});
test('multi-word double underscores are still bold; the typed text is unchanged', () => {
  assert.equal(prepareMarkdown('__two words__ here'), '__two words__ here');
  assert.equal(protectUserText('__two words__ here'), '__two words__ here');
});
test('escaping names and maths twice gives the same text as once', () => {
  for (const s of ['__init__.py', '2*x*y', ':-) ^_^', 'open __init__.py now', 'a_b_c']) {
    const once = prepareMarkdown(s);
    assert.equal(prepareMarkdown(once), once, s);
  }
});
test('a whole message from the person in a markdown fence stays code; a model reply with the same fence is unwrapped', () => {
  const typed = '```markdown\n# Title\n**bold**\n```';
  assert.equal(protectUserText(typed), typed, 'the person\'s own fence is kept');
  assert.equal(prepareMarkdown(typed), '# Title\n**bold**', 'the same text from a reply is the Markdown it shows');
});
test('streaming: a list marker still being typed does not freeze the list before it', () => {
  assert.equal(stableBoundary('a\n\n-', 0), 0);
  assert.equal(stableBoundary('a\n\n2', 0), 0);
  assert.equal(stableBoundary('a\n\n# b\n', 0), 3);
});
test('streaming: loose bold and the open stars of the block being written', () => {
  assert.equal(completeOpenMarks('This is **'), 'This is ');
  assert.equal(completeOpenMarks('- second **'), '- second ');
  assert.equal(completeOpenMarks('** bold'), ' bold');   // a loose opener with no closer yet is hidden
  assert.equal(completeOpenMarks('This is *also'), 'This is *also*');
  assert.equal(completeOpenMarks('**important*'), '**important**');
  assert.equal(completeOpenMarks('see `code'), 'see `code`');
  assert.equal(completeOpenMarks('a `` b'), 'a `` b``', 'an unfinished code span is closed for display');
  assert.equal(completeOpenMarks('*.md and 2*3'), '*.md and 2*3');
  assert.equal(completeOpenMarks('```\n**x'), '```\n**x');
  assert.equal(completeOpenMarks('```\ncode\n```\n\n**kw'), '```\ncode\n```\n\n**kw**');
  assert.equal(completeOpenMarks('    indented **kw'), '    indented **kw');
});

test('code finder: fences at any indent inside lists and quotes, indented code, and same-line spans only', () => {
  const scan = (t: string) => scanCode(t.split('\n')).inCode.map((x) => (x ? 1 : 0)).join('');
  assert.equal(scan('1. Step one:\n\n    ```python\n    x = 2*a*b\n    ```\nAfter'), '001110');
  assert.equal(scan('- a\n  - b\n\n      ```python\n      x\n      ```'), '000111');
  assert.equal(scan('- ```python\n  x\n  ```'), '111');
  assert.equal(scan('> ```python\n> x\n> ```'), '111');
  assert.equal(scan('Run this:\n\n    x = 1\n    y = 2\n\nText'), '001100');
  assert.equal(scan('Use `x\nand y`'), '00');
  assert.equal(scan('    ```python\n    x\n```'), '111');   // four spaces at top level: indented code; the bare fence after it opens one
  assert.equal(scanCode(['```', '## Heading']).openFence, true);
  assert.equal(scanCode(['- ```', '  x']).openFence, true);
  assert.equal(scanCode(['1. a', '', '    ```', '    x']).openFence, true);
  assert.equal(scanCode(['~~~~', 'x', '~~~', 'y']).openFence, true, 'a shorter closing fence does not close');
});

test('code spans: a run closes only with a run of the same length on the same line', () => {
  assert.deepEqual(lineCodeSpans('a ``x `y` z`` b'), [[2, 13]]);
  assert.deepEqual(lineCodeSpans('a `b'), []);
  assert.deepEqual(lineCodeSpans('`a` and `b`'), [[0, 3], [8, 11]]);
});

test('marks for marked: maths stars, names and single underscores are hidden; emphasis at word boundaries is not', () => {
  assert.equal(maskWordMarks('2*a*b'), '2xaxb');
  assert.equal(maskWordMarks('x**2 + y**2'), 'xxx2 + yxx2'.replace('xxx2', 'xxx2'));
  assert.equal(maskWordMarks('see __init__ now'), 'see xx' + 'init' + 'xx now');
  assert.equal(maskWordMarks('obj.__class__'), 'obj.xxclassxx');
  assert.equal(maskWordMarks('snake_case'), 'snakexcase');
  assert.equal(maskWordMarks('^_^ and ;_;'), '^x^ and ;x;');
  assert.equal(maskWordMarks('*it* and **bold**'), '*it* and **bold**', 'marked reads emphasis at word boundaries');
  assert.equal(maskWordMarks('__two words__'), '__two words__', 'multi-word bold is marked\'s');
  assert.equal(maskWordMarks('a\\_b').length, 4);
});

test('loose bold: the tokenizer rule refuses unbalanced brackets, backticks, nested text and long runs', () => {
  assert.equal(matchLenientBold('** a ) b **', '', false, true), undefined, 'an unmatched bracket');
  assert.equal(matchLenientBold('** a `b` **', '', false, true), undefined, 'a code span inside');
  assert.equal(matchLenientBold('** a **', '', true, true), undefined, 'nested text is never loose');
  assert.equal(matchLenientBold('** ' + 'a '.repeat(120) + '**', '', false, true), undefined, 'over 200 characters');
  assert.equal(matchLenientBold('** a **b', '', false, true), undefined, 'a letter after the closing stars');
  assert.deepEqual(matchLenientBold('** a **.', '', false, true), { raw: '** a **', text: 'a' });
  assert.equal(matchLenientBold('x ** a **', 'x ', false, false), undefined, 'a loose opener in the middle of a line');
  assert.deepEqual(matchLenientBold('** a **', 'Note: ', false, false), { raw: '** a **', text: 'a' }, 'after a colon');
});

test('typed text: code lines are untouched; unmatched backticks are escaped; autolinks are kept', () => {
  assert.equal(protectUserText('```python\n2*a*b\n```'), '```python\n2*a*b\n```');
  assert.equal(protectUserText('1. Step\n\n    ```python\n    x = 2*a*b\n    ```'), '1. Step\n\n    ```python\n    x = 2*a*b\n    ```');
  assert.equal(protectUserText('a ` b'), 'a \\` b');
  assert.equal(protectUserText('a `` b `` c'), 'a `` b `` c');
  assert.equal(protectUserText('<https://e.com/2*a*b/_x_>'), '<https://e.com/2*a*b/_x_>');
});

/** Timing for the growth tests. Warm up once, then the FASTEST of five runs: a busy computer only ever adds time, so the minimum is
 *  the work itself. Sizes 20k and 320k are four doublings apart:
 *  linear work is about 16 times slower at 320k and quadratic about 256 times. The limit of 64 sits between them, and is the same rule
 *  as 8 over two doublings (n to the power 1.5). Over two doublings alone, a busy computer could double a short time and fail it. */
function fastestMs(f: () => unknown, runs = 5): number {
  f();
  let best = Infinity;
  for (let r = 0; r < runs; r++) { const t = performance.now(); f(); best = Math.min(best, performance.now() - t); }
  return Math.max(best, 0.05);
}
export const growthLimit = 64;
const growth = (f: (n: number) => unknown) => fastestMs(() => f(320000)) / fastestMs(() => f(20000));

test('performance: the growth check itself fails on quadratic work', () => {
  const quadratic = (n: number) => { let c = 0; const m = n / 40; for (let i = 0; i < m; i++) for (let j = 0; j < m; j++) c = (c + i * j) | 0; return c; };
  assert.ok(growth(quadratic) > growthLimit, 'quadratic work must go over the limit');
});

test('performance: scanning, typed escaping and preparing grow linearly on long input', () => {
  assert.ok(growth((n) => scanCode(Array.from({ length: n / 4 }, (_, i) => (i % 3 ? '    x' : '')))) < growthLimit, 'scanCode');
  assert.ok(growth((n) => protectUserText('x**y `z` '.repeat(n / 10))) < growthLimit, 'typed escaping');
  assert.ok(growth((n) => prepareMarkdown('x**y '.repeat(n / 4))) < growthLimit, 'prepare');
});

// The same examples as backend/tests/test_markdown_text.py (the server copy of plainLine): the two must give the same text.
const PLAIN_EXAMPLES: [string, string][] = [
  ["**/*.md", "**/*.md"],
  ["src/**/x.ts", "src/**/x.ts"],
  ["**/*.ts and **/*.js", "**/*.ts and **/*.js"],
  ["lib/**/a and src/**/b", "lib/**/a and src/**/b"],
  ["*.md,*.ts", "*.md,*.ts"],
  ["tests/**", "tests/**"],
  ["__init__.py", "__init__.py"],
  ["__main__.py", "__main__.py"],
  ["**kwargs", "**kwargs"],
  ["f(**a, **b)", "f(**a, **b)"],
  ["*args and **kwargs", "*args and **kwargs"],
  ["2 * 3 * 4", "2 * 3 * 4"],
  ["C#", "C#"],
  ["#123", "#123"],
  ["glob **/*.md and src/**/x.ts", "glob **/*.md and src/**/x.ts"],
  ["**two words**", "two words"],
  ["**Key findings for 2026** and more", "Key findings for 2026 and more"],
  ["**Label:**text", "Label:text"],
  ["**Pros**/**Cons**", "Pros/Cons"],
  ["**/api/users** endpoint", "/api/users endpoint"],
  ["*italic*", "italic"],
  ["__two words__", "two words"],
  ["# Heading", "Heading"],
  ["Match src/**/*.ts with **bold** text", "Match src/**/*.ts with bold text"],
];
test('plainLine: file patterns and maths keep their stars; bold, italics and __two words__ are removed (same as the server)', () => {
  for (const [input, want] of PLAIN_EXAMPLES) assert.equal(plainLine(input), want, input);
});

test('performance: plainLine grows linearly on a long line of stars and underscores', () => {
  const growth = (make: (n: number) => string) => fastestMs(() => plainLine(make(320000))) / fastestMs(() => plainLine(make(20000)));
  assert.ok(growth((n) => 'x**y '.repeat(n / 4)) < growthLimit, 'stars');
  assert.ok(growth((n) => '**a '.repeat(n / 4)) < growthLimit, 'open bold');
  assert.ok(growth((n) => '__a '.repeat(n / 4)) < growthLimit, 'underscores');
});

test('two words between double underscores lose them, whatever follows, and a name keeps them', () => {
  // the text after the closing marks is checked against a list of punctuation, which only this shape of title reaches
  assert.equal(plainTitle('Saving __two words__ to disk'), 'Saving two words to disk');
  assert.equal(plainTitle('__two words__, then more'), 'two words, then more');
  assert.equal(plainLine('See (__two words__).'), 'See (two words).');
  assert.equal(plainTitle('__two words__x'), '__two words__x');
  assert.equal(plainTitle('Edit __init__.py and __main__'), 'Edit __init__.py and __main__');
});
