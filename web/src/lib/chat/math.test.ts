import test from 'node:test';
import assert from 'node:assert/strict';
import { extractMath, injectMathHtml } from '../math.ts';

test('extracts inline and display LaTeX math and renders KaTeX HTML + MathML', () => {
  const src = 'Inline $E = mc^2$ and \\(a^2 + b^2 = c^2\\).\n\n$$\n\\int_0^\\infty e^{-x^2}\\,dx = \\frac{\\sqrt{\\pi}}{2}\n$$';
  const { text, math } = extractMath(src);
  assert.equal(math.length, 3);
  assert.deepEqual(math.map((m) => m.display), [false, false, true]);
  const html = injectMathHtml(`<p>${text}</p>`, math);
  assert.ok(html.includes('class="math-inline"'));
  assert.ok(html.includes('class="math-block"'));
  assert.ok(html.includes('katex'));
});

test('currency amounts and code spans are never misparsed as math', () => {
  const src = 'Plans cost $10 to $20 per month ($5-$15 annual), and `$E = mc^2$` stays code.\n```py\nx = "$a + b$"\n```';
  const { text, math } = extractMath(src);
  assert.equal(math.length, 0);
  assert.equal(text, src);
});
