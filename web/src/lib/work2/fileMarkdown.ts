// Markdown files in Work's file viewer: which names are Markdown, and the text to render for them. A file that starts with a
// front-matter block (lines between two `---` lines) shows that block as a YAML code block, so its lines can never become a
// heading, a rule or a paragraph. Everything else goes through `documentMarkdown`, as before.
import { documentMarkdown } from '../mdfix.ts';

const MD_NAME = /\.(md|markdown|mdown|mdx)$/i;

/** True for .md, .markdown, .mdown and .mdx in any letter case, in any folder, with more dots in the name. Looks at the file
 *  name only, never at the type the server sent. */
export function isMarkdownPath(path: string): boolean {
  return MD_NAME.test(path.split('/').pop() ?? '');
}

/** Front matter: a first line `---` and a closing `---` (or `...`) line. `front` is null when there is no such block. */
export function splitFrontMatter(src: string): { front: string | null; body: string } {
  const lines = (src ?? '').replace(/^\uFEFF/, '').replace(/\r\n?/g, '\n').split('\n');
  if (lines.length < 2 || lines[0].trimEnd() !== '---') return { front: null, body: lines.join('\n') };
  const end = lines.findIndex((l, i) => i > 0 && (l.trimEnd() === '---' || l.trimEnd() === '...'));
  if (end < 0) return { front: null, body: lines.join('\n') };
  return { front: lines.slice(1, end).join('\n'), body: lines.slice(end + 1).join('\n') };
}

/** The Markdown text to render for a whole .md file. Front matter becomes a `yaml` code block placed above the body. */
export function fileMarkdown(src: string): string {
  const { front, body } = splitFrontMatter(src);
  const main = documentMarkdown(body);
  if (!front || !front.trim()) return main;
  return `${fence(front, 'yaml')}\n\n${main}`;
}

// a fence one backtick longer than any run of backticks inside the code, so the code cannot close it
function fence(code: string, lang: string): string {
  const longest = Math.max(2, ...(code.match(/`+/g) ?? []).map((m) => m.length));
  const f = '`'.repeat(longest + 1);
  return `${f}${lang}\n${code}\n${f}`;
}
