import { test } from 'node:test';
import assert from 'node:assert/strict';
import { plainWords } from './format.ts';

test('file names keep their symbols: __init__.py, __main__, *.py', () => {
  assert.equal(plainWords('__init__.py'), '__init__.py');
  assert.equal(plainWords('Reading src/__init__.py'), 'Reading src/__init__.py');
  assert.equal(plainWords('python -m pkg.__main__'), 'python -m pkg.__main__');
  assert.equal(plainWords('__main__'), '__main__');
  assert.equal(plainWords('Find *.py files'), 'Find *.py files');
});

test('a path with # in it keeps the #, and so do C# and #123', () => {
  assert.equal(plainWords('Open notes/#draft/a.md'), 'Open notes/#draft/a.md');
  assert.equal(plainWords('C# tips and #123 bug'), 'C# tips and #123 bug');
});

test('sentences are cleaned, and a name inside one keeps its symbols', () => {
  assert.equal(plainWords('# Title'), 'Title');
  assert.equal(plainWords('**Done** with *notes*'), 'Done with notes');
  assert.equal(plainWords('**Done** with src/__init__.py'), 'Done with src/__init__.py');
  assert.equal(plainWords('Edited *one* file.'), 'Edited one file.');
});

test('commands, web addresses and code are never changed', () => {
  assert.equal(plainWords('run `ls *.txt`'), 'run `ls *.txt`');
  assert.equal(plainWords('see https://example.test/a_b/c*d'), 'see https://example.test/a_b/c*d');
  assert.equal(plainWords('rm -rf build/*'), 'rm -rf build/*');
});
