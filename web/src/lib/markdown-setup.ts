// The one marked setup for answers and typed messages. markdown.ts and markdown.pipeline.test.ts both use these functions, so the
// app and the tests cannot drift apart. The renderer (code blocks, escaping) is passed in; everything that decides how text is
// read is here: the options, the loose bold extension, the emphasis hook and the block overrides.

import { Marked, Tokenizer, type MarkedExtension } from 'marked';
import { lenientBold, maskWordMarks, MD_OPTIONS, nesting, prepareMarkdown, protectUserText, USER_MD_OPTIONS } from './mdfix.ts';

const base = Tokenizer.prototype as unknown as Record<string, (...a: unknown[]) => unknown>;

const overrides = {
  // An HTML block would swallow the lines after it, and the renderer shows HTML as text anyway: HTML lines are paragraphs.
  html() { return undefined; },
  // "##Heading" with no space is a heading (as with a space); "#tag" and "#123" stay text. Only the raw text of the token changes.
  heading(this: unknown, src: string) {
    const m = /^( {0,3})(#{2,6})(?=\p{L})/u.exec(src);
    if (!m) return false;
    const tok = base.heading.call(this, m[1] + m[2] + ' ' + src.slice(m[0].length)) as { raw: string } | undefined;
    if (!tok) return false;
    tok.raw = src.slice(0, tok.raw.length - 1);
    return tok;
  },
  // Emphasis and links read their inner text on the same lexer: that text is nested (the loose bold rule is off there).
  // A run the mask hides (a word-internal star such as x**y) is not a delimiter: marked's rule is not run on it, since on the masked
  // text it scans to the end of the paragraph for a closer that cannot be there (quadratic on long text).
  emStrong(this: unknown, src: string, masked: string, prev: string) {
    // marked passes the masked text of the whole inline chunk: this run starts at its end (src is the rest of the chunk)
    if (masked.charAt(masked.length - src.length) !== src.charAt(0)) return undefined;
    nesting.depth++;
    try { return base.emStrong.call(this, src, masked, prev); } finally { nesting.depth--; }
  },
  link(this: unknown, src: string) {
    nesting.depth++;
    try { return base.link.call(this, src); } finally { nesting.depth--; }
  }
};

function build(options: object, renderer: object): Marked {
  const m = new Marked({ ...options, extensions: [lenientBold], renderer } as MarkedExtension);
  m.use({ tokenizer: overrides, hooks: { emStrongMask: (n: string) => maskWordMarks(n) } } as never);
  return m;
}

/** Answers and files (see markdownHtml). */
export const makeAnswerMarked = (renderer: object): Marked => build(MD_OPTIONS, renderer);
/** What a person typed (see typedHtml). */
export const makeTypedMarked = (renderer: object): Marked => build(USER_MD_OPTIONS, renderer);

/** The HTML of an answer or a file: the chat-level preparation, then marked. */
export const markdownHtml = (md: Marked, src: string): string => md.parse(prepareMarkdown(src), { async: false }) as string;
/** The HTML of a typed message: the typed-text escaping, then marked. */
export const typedHtml = (md: Marked, src: string): string => md.parse(protectUserText(src), { async: false }) as string;
