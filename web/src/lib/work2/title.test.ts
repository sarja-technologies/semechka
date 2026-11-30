import { test } from 'node:test';
import assert from 'node:assert/strict';
import { titleFrom } from './format.ts';

test('Markdown marks are not saved in a new chat title', () => {
  assert.equal(titleFrom('# Title'), 'Title');
  assert.equal(titleFrom('## **Bold** title'), 'Bold title');
  assert.equal(titleFrom('*Italic* and `code` here'), 'Italic and `code` here');   // code is kept exactly
  assert.equal(titleFrom('Check __init__.py now'), 'Check __init__.py now');
});

test('marks that are part of a word stay as they are', () => {
  assert.equal(titleFrom('C# tips'), 'C# tips');
  assert.equal(titleFrom('#123 bug'), '#123 bug');
  assert.equal(titleFrom('my_file_name'), 'my_file_name');
});

test('a first line with only symbols gives way to the next line with words', () => {
  assert.equal(titleFrom('***\n\nReal words here'), 'Real words here');
  assert.equal(titleFrom('# \n## Plan the launch\nmore'), 'Plan the launch');
  assert.equal(titleFrom('2026\nHeat pumps'), '2026');   // a number is words, so the first line stays
});

test('when no line has words, the first line is kept as it was', () => {
  assert.equal(titleFrom('***'), '***');
  assert.equal(titleFrom('---\n***'), '---');
});

test('a long title with bold text near the cut is cut as plain text', () => {
  const t = titleFrom(`**Market** analysis of ${'heat pumps and subsidies '.repeat(6)}for 2026`);
  assert.ok(!/[*_`#]/.test(t), t);
  assert.ok(t.length <= 80, `${t.length}`);
  assert.ok(t.endsWith('…'));
  assert.ok(t.startsWith('Market analysis of heat pumps'));
  const bold = titleFrom(`Compare **${'x'.repeat(74)}** and the rest`);
  assert.ok(!bold.includes('*'), bold);
});
