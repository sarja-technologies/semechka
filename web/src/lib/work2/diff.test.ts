import test from 'node:test';
import assert from 'node:assert/strict';
import { diffLines } from './diff.ts';

test('diff lines are classified and keep their markers', () => {
  const l = diffLines('diff --git a/x b/x\nindex 123..456 100644\n--- a/x\n+++ b/x\n@@ -1 +1 @@\n-old\n+new\n same');
  assert.deepEqual(
    l.map((x) => x.t),
    ['meta', 'meta', 'meta', 'meta', 'hunk', 'del', 'add', 'ctx'],
  );
  assert.equal(l[5].s, '-old');
  assert.equal(l[6].s, '+new');
  assert.equal(l[7].s, ' same');
});

test('empty diff returns one empty context line', () => {
  assert.deepEqual(diffLines(''), [{ t: 'ctx', s: '' }]);
});
