// Unit tests of the Markdown clean-up (node --test, no browser, no marked): what changes and, as important, what must not.
// Rendered HTML (bold, italics, headings in Files, Artifacts, tool rows and memory) is checked in web/e2e_work2/markdown.spec.ts.
import test from 'node:test';
import assert from 'node:assert/strict';
import { documentMarkdown, matchLenientBold, plainLine, prepareMarkdown, stableBoundary } from './mdfix.ts';

const BOM = '\uFEFF';

test('a heading with no space after its hashes gets one; hashtags, numbers and shebangs stay as they are', () => {
  assert.equal(prepareMarkdown('##Heading'), '## Heading');
  assert.equal(prepareMarkdown('###Deep'), '### Deep');
  assert.equal(prepareMarkdown('#hashtag'), '#hashtag');
  assert.equal(prepareMarkdown('#123 done'), '#123 done');
  assert.equal(prepareMarkdown('#!/bin/sh'), '#!/bin/sh');
  assert.equal(prepareMarkdown('C# and #123'), 'C# and #123');
  assert.equal(prepareMarkdown('## Heading'), '## Heading');
});

test('a byte order mark at the start is removed, in chat text and in documents', () => {
  assert.equal(prepareMarkdown(BOM + '# Title'), '# Title');
  assert.equal(documentMarkdown(BOM + '# Title\n\ntext'), '# Title\n\ntext');
});

test('bold right after an HTML line gets a blank line before it, and the HTML line stays text', () => {
  assert.equal(prepareMarkdown('<div>note</div>\n**Bold** text'), '<div>note</div>\n\n**Bold** text');
  assert.equal(prepareMarkdown('plain\n**Bold**'), 'plain\n**Bold**');
});

test('an autolink line is not an HTML line, so the text after it is not split off', () => {
  assert.equal(prepareMarkdown('<https://example.com>\n**bold**'), '<https://example.com>\n**bold**');
});

test('code blocks and inline code are never changed', () => {
  const code = '```md\n##Heading\n' + BOM + '**x**\n```';
  assert.equal(prepareMarkdown(code), code);
  assert.equal(prepareMarkdown('`##x`'), '`##x`');
  assert.equal(documentMarkdown('# A\\n\\n`x\\ny`'), '# A\n\n`x\\ny`', 'literal \\n inside inline code stays');
});

test('a bold run closed before a letter or digit after punctuation is bold; spaced stars are left alone', () => {
  assert.deepEqual(matchLenientBold('**Price:**12 EUR'), { raw: '**Price:**', text: 'Price:' });
  assert.deepEqual(matchLenientBold('**"Quoted"**text'), { raw: '**"Quoted"**', text: '"Quoted"' });
  assert.equal(matchLenientBold('** bold **'), undefined);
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
  assert.equal(plainLine('Saving __notes__ to disk'), 'Saving notes to disk');
});
