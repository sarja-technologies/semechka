// Unit tests of the file viewer's Markdown choice and front matter (node --test, no browser). The rendered page is checked
// in web/e2e_work2/look-5.spec.ts.
import test from 'node:test';
import assert from 'node:assert/strict';
import { fileMarkdown, isMarkdownPath, splitFrontMatter } from './fileMarkdown.ts';

test('names that are Markdown, in any case, folder or with more dots', () => {
  for (const p of ['notes.md', 'NOTES.MD', 'Read Me.markdown', 'docs/v1.2/Plan.Mdown', 'a b/c.d/My notes.md', 'page.mdx', 'PAGE.MDX', 'x.v2.md']) {
    assert.equal(isMarkdownPath(p), true, p);
  }
});

test('names that are not Markdown keep their own view', () => {
  for (const p of ['notes.md.txt', 'notes.md.bak', 'mdx-notes.txt', 'md', 'folder.md/README', 'data.csv', 'readme', 'a.htm', 'b.json']) {
    assert.equal(isMarkdownPath(p), false, p);
  }
});

test('front matter is split off the top of the file only', () => {
  assert.deepEqual(splitFrontMatter('---\ntitle: A\ntags: [x]\n---\n# Body'), { front: 'title: A\ntags: [x]', body: '# Body' });
  assert.deepEqual(splitFrontMatter('---\r\ntitle: A\r\n---\r\n# Body\r\n'), { front: 'title: A', body: '# Body\n' });
  assert.deepEqual(splitFrontMatter('\uFEFF---\na: 1\n...\nText'), { front: 'a: 1', body: 'Text' });
  assert.deepEqual(splitFrontMatter('# Title\n---\nnot front matter'), { front: null, body: '# Title\n---\nnot front matter' });
  assert.deepEqual(splitFrontMatter('---\ntitle: never closed\n# Body'), { front: null, body: '---\ntitle: never closed\n# Body' });
  assert.deepEqual(splitFrontMatter(''), { front: null, body: '' });
  assert.deepEqual(splitFrontMatter('---'), { front: null, body: '---' });
});

test('front matter never renders as a heading or a rule', () => {
  const out = fileMarkdown('---\ntitle: Quarterly plan\nstatus: draft\n---\n# Real heading\n\nBody with **bold**.');
  assert.ok(out.startsWith('```yaml\ntitle: Quarterly plan\nstatus: draft\n```'), out);
  assert.ok(out.includes('# Real heading'), out);
  // the front-matter lines are inside the fence, so no line of them is a Markdown rule or heading outside it
  const outside = out.slice(out.indexOf('```\n\n') + 5);
  assert.ok(!outside.includes('title: Quarterly'), outside);
  assert.ok(!/^-{3,}$/m.test(out.replace(/^```yaml[\s\S]*?```\n/m, '')), out);
});

test('front matter with backticks inside gets a longer fence', () => {
  const out = fileMarkdown('---\nnote: "```js"\n---\nText');
  assert.ok(out.startsWith('````yaml\nnote: "```js"\n````'), out);
  assert.ok(out.endsWith('Text'), out);
});

test('an empty front-matter block adds nothing', () => {
  assert.equal(fileMarkdown('---\n---\n# Only'), '# Only');
});

test('a file without front matter is rendered as before', () => {
  assert.equal(fileMarkdown('# Plain\n\n- one'), '# Plain\n\n- one');
  assert.equal(fileMarkdown(''), '');
});

test('a file cut short inside front matter is not treated as front matter', () => {
  const cut = '---\ntitle: partial';
  assert.equal(fileMarkdown(cut).includes('```yaml'), false);
});
