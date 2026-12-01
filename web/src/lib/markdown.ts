import DOMPurify from 'dompurify';
import { citeParts, HAS_CITE } from './chat/web';
import { extractMath, injectMathHtml } from './math';
import { prepareMarkdown } from './mdfix';
import { makeAnswerMarked, makeTypedMarked, markdownHtml, typedHtml } from './markdown-setup';
import hljs from 'highlight.js/lib/core';
import js from 'highlight.js/lib/languages/javascript';
import ts from 'highlight.js/lib/languages/typescript';
import py from 'highlight.js/lib/languages/python';
import bash from 'highlight.js/lib/languages/bash';
import json from 'highlight.js/lib/languages/json';
import css from 'highlight.js/lib/languages/css';
import xml from 'highlight.js/lib/languages/xml';
import sql from 'highlight.js/lib/languages/sql';
import rust from 'highlight.js/lib/languages/rust';
import go from 'highlight.js/lib/languages/go';
import yaml from 'highlight.js/lib/languages/yaml';
import c from 'highlight.js/lib/languages/c';
import cpp from 'highlight.js/lib/languages/cpp';
import java from 'highlight.js/lib/languages/java';
import csharp from 'highlight.js/lib/languages/csharp';
import ruby from 'highlight.js/lib/languages/ruby';
import php from 'highlight.js/lib/languages/php';
import swift from 'highlight.js/lib/languages/swift';
import kotlin from 'highlight.js/lib/languages/kotlin';
import diff from 'highlight.js/lib/languages/diff';
import dockerfile from 'highlight.js/lib/languages/dockerfile';
import ini from 'highlight.js/lib/languages/ini';
import mdLang from 'highlight.js/lib/languages/markdown';
for (const [n, l] of Object.entries({
  javascript: js, typescript: ts, python: py, bash, json, css, xml, sql, rust, go, yaml, c,
  cpp, java, csharp, ruby, php, swift, kotlin, diff, dockerfile, ini, markdown: mdLang
})) hljs.registerLanguage(n, l);
hljs.registerAliases(['js', 'jsx', 'mjs', 'cjs'], { languageName: 'javascript' });
hljs.registerAliases(['ts', 'tsx'], { languageName: 'typescript' });
hljs.registerAliases(['sh', 'shell', 'zsh'], { languageName: 'bash' });
hljs.registerAliases(['html', 'svg', 'svelte'], { languageName: 'xml' });
hljs.registerAliases(['py'], { languageName: 'python' });
hljs.registerAliases(['cc', 'cxx', 'hpp', 'h++'], { languageName: 'cpp' });
hljs.registerAliases(['cs', 'dotnet'], { languageName: 'csharp' });
hljs.registerAliases(['rb'], { languageName: 'ruby' });
hljs.registerAliases(['kt', 'kts'], { languageName: 'kotlin' });
hljs.registerAliases(['patch'], { languageName: 'diff' });
hljs.registerAliases(['docker'], { languageName: 'dockerfile' });
hljs.registerAliases(['toml', 'conf', 'cfg'], { languageName: 'ini' });
hljs.registerAliases(['md'], { languageName: 'markdown' });

const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
// lenientBold (mdfix.ts): a bold run the built-in rule refuses, read the same way.
const renderer = {
    code({ text, lang }: { text: string; lang?: string }) {
      const l = (lang || '').split(/\s/)[0].toLowerCase();
      const body = l && hljs.getLanguage(l) ? hljs.highlight(text, { language: l, ignoreIllegals: true }).value : esc(text);
      // The Copy button is wired by event delegation in Markdown.svelte; it copies the code's text content.
      return `<div class="codeblock"><div class="codehead"><span class="lang">${l ? esc(l) : 'text'}</span><button type="button" class="copy-code">Copy</button></div><pre><code class="hljs${l ? ' language-' + esc(l) : ''}">${body}</code></pre></div>`;
    },
    html({ text }: { text: string }) { return esc(text); }  // raw HTML from a model is shown as text, never rendered
};
const md = makeAnswerMarked(renderer);
// What a person typed: a single line break stays a line break.
const userMd = makeTypedMarked(renderer);

DOMPurify.addHook('afterSanitizeAttributes', (node: Element) => {
  if (node.tagName === 'A') { node.setAttribute('rel', 'noopener noreferrer nofollow'); node.setAttribute('target', '_blank'); }
});

export function renderMarkdown(src: string): string {
  const prepped = prepareMarkdown(src || '');
  const { text: masked, math } = extractMath(prepped);
  const html = md.parse(masked, { async: false }) as string;
  const clean = DOMPurify.sanitize(html, { USE_PROFILES: { html: true }, FORBID_TAGS: ['style', 'form', 'input', 'img', 'iframe'], FORBID_ATTR: ['style'] });
  return math.length ? injectMathHtml(clean, math) : clean;
}

/** What a person typed, as Markdown: formatting they wrote shows; everything else is shown as typed (protectUserText). */
export function renderUserMarkdown(src: string): string {
  const html = typedHtml(userMd, src || '');
  return DOMPurify.sanitize(html, { USE_PROFILES: { html: true }, FORBID_TAGS: ['style', 'form', 'input', 'img', 'iframe'], FORBID_ATTR: ['style'] });
}

// ---- caching and streaming ------------------------------------------------------------------------------
// Rendering is the expensive part of showing a reply (parse, highlight, sanitise). Finished messages are rendered once
// per distinct text; while a reply streams, finished blocks are frozen and only the unfinished tail is re-rendered.
const CACHE_MAX = 300;
const cache = new Map<string, string>();

export function renderCached(src: string): string {
  const hit = cache.get(src);
  if (hit !== undefined) { cache.delete(src); cache.set(src, hit); return hit; }
  const html = renderMarkdown(src);
  cache.set(src, html);
  if (cache.size > CACHE_MAX) cache.delete(cache.keys().next().value as string);
  return html;
}

/** renderUserMarkdown, cached under its own key so a model reply with the same text is not mixed up with it. */
export function renderUserCached(src: string): string {
  const key = '\u0000user\u0000' + src;
  const hit = cache.get(key);
  if (hit !== undefined) { cache.delete(key); cache.set(key, hit); return hit; }
  const html = renderUserMarkdown(src);
  cache.set(key, html);
  if (cache.size > CACHE_MAX) cache.delete(cache.keys().next().value as string);
  return html;
}

// stableBoundary lives in mdfix.ts (pure, testable with node --test); StreamText imports it from here.
export { stableBoundary } from './mdfix';

/** Delegated click handler for the Copy button that every rendered code block carries. */
export async function onCodeCopyClick(e: MouseEvent) {
  const btn = (e.target as HTMLElement).closest<HTMLButtonElement>('button.copy-code');
  if (!btn) return;
  const code = btn.closest('.codeblock')?.querySelector('code')?.textContent ?? '';
  try { await navigator.clipboard.writeText(code); btn.textContent = 'Copied'; }
  catch { btn.textContent = 'Copy unavailable'; }
  setTimeout(() => { btn.textContent = 'Copy'; }, 1600);
}

// ---- inline citations ------------------------------------------------------------------------------------------
export type Cite = { n: number; url: string; title?: string; site?: string };
const SKIP = new Set(['A', 'CODE', 'PRE', 'KBD', 'SAMP', 'BUTTON']);

/** `[n]` markers in rendered reply HTML become small links to source n, only where source n exists; every other
 *  marker, and anything inside code or an existing link, is left exactly as it was. Built with DOM nodes (never by
 *  string concatenation), and only for http(s) links. */
export function linkCitations(html: string, cites: Cite[]): string {
  if (!cites?.length || typeof document === 'undefined' || !HAS_CITE.test(html)) return html;
  const by = new Map<number, Cite>();
  for (const c of cites) if (/^https?:\/\//i.test(c.url) && !by.has(c.n)) by.set(c.n, c);
  if (!by.size) return html;
  const have = new Set(by.keys());
  const t = document.createElement('template');
  t.innerHTML = html;
  const walker = document.createTreeWalker(t.content, NodeFilter.SHOW_TEXT, {
    acceptNode(node) {
      for (let p = node.parentElement; p; p = p.parentElement) if (SKIP.has(p.tagName)) return NodeFilter.FILTER_REJECT;
      return HAS_CITE.test(node.nodeValue ?? '') ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP;
    }
  });
  const nodes: Text[] = [];
  for (let n = walker.nextNode(); n; n = walker.nextNode()) nodes.push(n as Text);
  let changed = false;
  for (const node of nodes) {
    const parts = citeParts(node.nodeValue ?? '', have);
    if (!parts) continue;
    const frag = document.createDocumentFragment();
    for (const p of parts) {
      if (typeof p === 'string') { frag.append(p); continue; }
      const c = by.get(p)!;
      const a = document.createElement('a');
      a.className = 'cite'; a.href = c.url; a.target = '_blank'; a.rel = 'noopener noreferrer nofollow';
      a.textContent = String(c.n);
      a.title = [c.title, c.site].filter(Boolean).join(', ');
      a.setAttribute('aria-label', `Source ${c.n}${c.title ? `: ${c.title}` : ''}`);
      frag.append(a);
    }
    node.replaceWith(frag);
    changed = true;
  }
  return changed ? t.innerHTML : html;
}
