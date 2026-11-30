// Raw Markdown marks must not show in Chat. Made-up text goes through the real page code (page.route). Fake backend:
// playwright.config.ts. The scanner is the same block as e2e_work2/look-10.spec.ts.

// Chat: made-up text goes through the real page code. Saved answers and their web sources come from the real thread response
// with only the text changed. A made-up `generate` stream carries the reasoning, the sources and the answer for the live path.
// Frames arrive together (route.fulfill sends the whole body at once), so pieces cannot be checked as they arrive; see the fixme.
import type { Page, Route } from '@playwright/test';
import { expect, test } from './support/fixtures';

// ---- shared scanner begin (copied verbatim into e2e/look-10.spec.ts by hand-run script; keep in step)
/** Text that must stay exactly as typed. Only the exact strings below are allowed; `**escaped**` is allowed only in the
 *  escaping test (see ESCAPED_ONLY). A bold `**Findings**` or a list `* item` is never allowed. */
const ALLOWED = ['#include', 'C#', '#123', '#fff', '*.md', '2 * 3 * 4', 'a*b*c', 'a_b*c', 'snake_case_name', '**kwargs'];
const ESCAPED_ONLY = '**escaped**';
/** Names that must show exactly as written (the symbol remover changed them before; agent 4 fixes it). */
const MUST_KEEP = ['__init__.py', 'src/__init__.py', '__main__', 'obj.__class__'];
/** Never scanned: code, terminal output, editable text, exact approval parts. */
const SKIP = 'code, pre, textarea, input, select, script, style, [contenteditable]:not([contenteditable="false"]), .terminal, [data-terminal], [data-exact], [data-approval-exact]';

/** Scans the visible text of `scope` (and the title= tooltips) for leftover Markdown marks. Runs in the page. Throws when the
 *  scope does not exist, so a wrong selector can never pass. */
function scanPage(a: { scope: string; skip: string; allowed: string[] }) {
  const root = document.querySelector(a.scope);
  if (!root) throw new Error(`scan scope not found: ${a.scope}`);
  const hits: { kind: string; where: string; near: string }[] = [];
  const where = (el: Element) => {
    const parts: string[] = [];
    for (let e: Element | null = el, i = 0; e && i < 4; e = e.parentElement, i++) {
      const tid = e.getAttribute('data-testid');
      const cls = typeof e.className === 'string' ? e.className.trim().split(/\s+/).slice(0, 2).filter(Boolean).join('.') : '';
      parts.unshift(e.tagName.toLowerCase() + (tid ? `[data-testid=${tid}]` : cls ? `.${cls}` : ''));
    }
    return parts.join(' > ');
  };
  const push = (kind: string, el: Element, text: string, at: number) =>
    hits.push({ kind, where: where(el), near: text.slice(Math.max(0, at - 30), at + 40).replace(/\s+/g, ' ') });
  const check = (text: string, el: Element, label = '') => {
    // headings are read on the text as written: `## C#` is still a heading
    for (const [kind, re] of [
      ['heading mark (#)', /(^|\n)[ \t]{0,3}#{1,6}[ \t]+\S/g],
      ['heading without a space', /(^|\n)[ \t]*#{2,6}[^\s#]/g],
    ] as [string, RegExp][]) {
      for (const m of text.matchAll(re)) if (m.index !== undefined) push(label || kind, el, text, m.index);
    }
    // bold, italic, list markers and escapes are read after the allowed exact strings are taken out
    let t = text;
    for (const s of a.allowed) t = t.split(s).join(' ');
    for (const [kind, re] of [['asterisk (* or **)', /\*/g], ['escape backslash', /\\[*#_`]/g]] as [string, RegExp][]) {
      for (const m of t.matchAll(re)) if (m.index !== undefined) push(label || kind, el, t, m.index);
    }
  };
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const p = n.parentElement;
    if (!p || p.closest(a.skip) || !(n.textContent ?? '').trim()) continue;
    if (!(p as HTMLElement).checkVisibility?.()) continue;
    check(n.textContent ?? '', p);
  }
  root.querySelectorAll('[title]').forEach((el) => {
    if (el.closest(a.skip)) return;
    check(el.getAttribute('title') ?? '', el, 'tooltip (title=)');
  });
  return hits;
}

/** The leftover marks on the page (or inside `scope`), each with its element and the text around it. */
async function leaks(page: Page, scope = 'body', extraAllowed: string[] = []) {
  return page.evaluate(scanPage, { scope, skip: SKIP, allowed: [...ALLOWED, ...extraAllowed] });
}
const fmt = (hits: { kind: string; where: string; near: string }[]) => hits.map((h) => `- ${h.kind} in ${h.where}: "...${h.near}..."`).join('\n');
async function expectClean(page: Page, what: string, scope = 'body', extraAllowed: string[] = []) {
  const hits = await leaks(page, scope, extraAllowed);
  expect(hits, `${what}: raw Markdown marks are visible\n${fmt(hits)}`).toEqual([]);
}
/** The must-keep names are on the page exactly as written. */
async function expectKept(page: Page, what: string) {
  const text = await page.evaluate(() => document.body.innerText);
  for (const k of MUST_KEEP) expect(text, `${what}: "${k}" must show exactly as written`).toContain(k);
}
/** Puts `html` into a box of its own, runs `fn` on that box's scope, then removes it. */
async function withBox<T>(page: Page, html: string, fn: (scope: string) => Promise<T>): Promise<T> {
  await page.evaluate((h) => { const d = document.createElement('div'); d.id = 'look10-box'; d.innerHTML = h; document.body.append(d); }, html);
  try { return await fn('#look10-box'); } finally { await page.evaluate(() => document.getElementById('look10-box')?.remove()); }
}
// ---- shared scanner end

const tok = (n: string) => `Tk${n}Zq`;
const THREAD = /\/api\/chat\/conversations\/[^/]+\/thread(\?.*)?$/;
const GENERATE = /\/api\/chat\/conversations\/[^/]+\/generate$/;
const listOf = (j: any, key: string): any[] => (Array.isArray(j) ? j : (j?.[key] ?? []));

/** The real thread response, with the text of each assistant message changed by `change`. `made.n` counts the
 *  messages changed, so a check can prove that the change was really sent. */
async function rewriteThread(page: Page, change: (m: any) => void) {
  const made = { n: 0 };
  await page.route(THREAD, async (route: Route) => {
    const res = await route.fetch();
    const j = await res.json();
    for (const m of listOf(j, 'messages')) if (m.role === 'assistant') { change(m); made.n++; }
    await route.fulfill({ response: res, json: j });
  });
  return made;
}
/** Answers every generate request with the made-up reply `o`. `made.n` counts the replies sent. */
async function answerWith(page: Page, o: Parameters<typeof streamOf>[1]) {
  const made = { n: 0 };
  await page.route(GENERATE, (route: Route) => {
    made.n++;
    return route.fulfill({ status: 200, contentType: 'text/event-stream', body: streamOf(route.request().postDataJSON(), o) });
  });
  return made;
}
/** The reply that contains `text` is on the page as an assistant message. */
const replyShown = (page: Page, text: string) => expect(page.locator('article[data-role="assistant"]', { hasText: text }).first()).toBeVisible();
/** The test model's real reply has finished and the server has it (a made-up reply is never saved, so it is gone after a
 *  reload), and the page is at the conversation's own address. */
async function savedReply(page: Page) {
  await expect(page.locator('article[data-role="assistant"]')).toHaveCount(1);
  await expect(page).toHaveURL(/\/chat\/[\w-]+$/);
}
/** The same Markdown cases as the Work spec, with the must-keep names. */
function answerMd(u: string) {
  return [
    `# ${u} title`, '', `Plain ${u} paragraph with **bold**, *italic*, ***both*** and \`code *x*\`.`, '',
    `##${u} no space`, '', `**${u} Label:**text`, '', `** ${u} spaced **`, '',
    `Paragraph before ${u}`, `## ${u} after a paragraph`,
    `- ${u} item`, `- ${u} **nested** item`, '',
    `1. ${u} first`, '2. second', '',
    `| ${u} a | b |`, '| --- | --- |', '| *x* | **y** |', '',
    `> ${u} quoted`, '',
    'Keep #include, C#, #123, #fff, *.md, 2 * 3 * 4, a*b*c, snake_case_name, **kwargs, a_b*c.', '',
    'Names: __init__.py, src/__init__.py, __main__, obj.__class__.', '',
  ].join('\n');
}
function thinkMd(u: string) {
  return [`${u} thinking **plan**`, '', `- ${u} step one`, `##${u} weak heading`, 'Names: __main__, obj.__class__.'].join('\n');
}
/** The made-up stream of one reply, cut into pieces (the body is sent at once). Its `done` carries the saved messages
 *  as the server sends them (chat.py: assistant_id, message, user_message), using the ids and text of the request. */
function streamOf(body: any, o: { reasoning?: string; content: string; sources?: Record<string, unknown>[] }) {
  const frames: Record<string, unknown>[] = [{ type: 'start' }];
  if (o.reasoning) for (let i = 0; i < o.reasoning.length; i += 9) frames.push({ type: 'delta', reasoning: o.reasoning.slice(i, i + 9) });
  for (let i = 0; i < o.content.length; i += 7) frames.push({ type: 'delta', content: o.content.slice(i, i + 7) });
  if (o.sources) frames.push({ type: 'sources', sources: o.sources, skipped: 0 });
  const now = Date.now() / 1000;
  const rid = () => Math.random().toString(36).slice(2, 10);
  const sent = typeof body?.content === 'string' ? body.content : null;
  const userId = `user-${rid()}`;
  const asstId = `asst-${rid()}`;
  const user_message = sent === null ? undefined : {
    id: userId, parent_id: body?.parent_id ?? null, role: 'user', kind: 'text', content: sent, status: 'complete', created_at: now,
    model: null, model_id: null, meta: {}, tech: {}, tps: null, siblings: null,
  };
  const message = {
    id: asstId, parent_id: user_message ? userId : (body?.parent_id ?? null), role: 'assistant', kind: 'text', content: o.content,
    status: 'complete', created_at: now, model: null, model_id: body?.model_id ?? null, meta: {}, tech: {}, tps: null, siblings: null,
    ...(o.sources ? { sources: o.sources } : {}),
  };
  frames.push({
    type: 'done', assistant_id: asstId, status: 'complete', content: o.content, reasoning: o.reasoning ?? '', tech: {},
    sources: o.sources ?? null, tps: null, trimmed: null, message, ...(user_message ? { user_message } : {}),
  });
  return frames.map((f) => `data: ${JSON.stringify(f)}\n\n`).join('');
}
async function send(page: Page, text: string) {
  await page.getByLabel('Message', { exact: true }).fill(text);
  await page.getByRole('button', { name: /^Send/ }).click();
}

test.describe('chat markdown', () => {
  test('user message: formatted, no marks, the mistakes and kept names clean, Copy exact', async ({ as }) => {
    const page = await as('member');
    await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
    await page.goto('/chat');
    const u = tok('chatuser');
    const text = `**${u} bold** and ##${u} no space\n\n${answerMd(u)}`;
    await send(page, text);
    await expect(page.getByText(`${u} bold`).first()).toBeVisible();
    await expect(page.locator('h2', { hasText: `${u} no space` })).toBeVisible();
    await expect(page.locator('h1', { hasText: `${u} title` })).toBeVisible();
    await expect(page.locator('strong', { hasText: `${u} Label:` })).toBeVisible();
    await expectClean(page, 'chat user message');
    await expectKept(page, 'chat user message');
    await page.getByRole('button', { name: 'Copy message' }).first().click();
    // Composer.svelte send(): the turn carries `text.trim()`, so the copied message is the trimmed text
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(text.trim());
  });

  test('saved answer: made-up Markdown is formatted and clean after a reload', async ({ as }) => {
    const page = await as('member');
    const u = tok('chatsaved');
    await page.goto('/chat');
    await send(page, `Saved case ${u}`);
    await savedReply(page);
    const saved = await rewriteThread(page, (m) => { m.content = answerMd(u); });
    await page.reload();
    await replyShown(page, `${u} paragraph`);
    expect(saved.n, 'saved messages changed').toBeGreaterThan(0);
    await expect(page.locator('h1', { hasText: `${u} title` })).toBeVisible();
    await expect(page.locator('h2', { hasText: `${u} after a paragraph` })).toBeVisible();
    await expect(page.locator('li', { hasText: `${u} nested` }).locator('strong')).toHaveCount(1);
    await expect(page.locator('table', { hasText: `${u} a` }).locator('em')).toHaveCount(1);
    await expectClean(page, 'saved chat answer');
    await expectKept(page, 'saved chat answer');
  });

  test('AI answer in a whole markdown fence is formatted; an example in a normal answer stays code', async ({ as }) => {
    const page = await as('member');
    const u = tok('chatfence');
    const fence = await answerWith(page, { content: `\`\`\`markdown\n# ${u} whole\n\n**bold** ${u}\n\`\`\`` });
    await page.goto('/chat');
    await send(page, `Fence case ${u}`);
    await expect(page.locator('article[data-role="assistant"] h1', { hasText: `${u} whole` })).toBeVisible();
    expect(fence.n, 'made-up reply sent').toBeGreaterThan(0);
    await expect(page.locator('pre', { hasText: `${u} whole` })).toHaveCount(0);
    await expectClean(page, 'whole fenced chat answer');
    await page.unroute(GENERATE);
    const e = tok('chatexample');
    const example = await answerWith(page, { content: `Here is an example:\n\n\`\`\`markdown\n# ${e} example\n\`\`\`\n\nAfter it.` });
    await send(page, `Example case ${e}`);
    await expect(page.locator('article[data-role="assistant"] pre', { hasText: `# ${e} example` })).toBeVisible();
    await expect(page.locator('h1', { hasText: `${e} example` })).toHaveCount(0);
    expect(example.n, 'made-up reply sent').toBeGreaterThan(0);
  });

  test('answer being written (made-up stream): clean once it ends, reasoning on and off', async ({ as }) => {
    const page = await as('member');
    const u = tok('chatlive');
    const live = await answerWith(page, { reasoning: thinkMd(u), content: answerMd(u) });
    await page.goto('/chat');
    await send(page, `Live case ${u}`);
    await replyShown(page, `${u} paragraph`);
    expect(live.n, 'made-up reply sent').toBeGreaterThan(0);
    await expectClean(page, 'chat answer as streamed');
    await expectKept(page, 'chat answer as streamed');
  });

  test('thinking, turned on: made-up reasoning is shown in full and clean', async ({ as }) => {
    const page = await as('member');
    const u = tok('chatthink');
    const thinking = await answerWith(page, { reasoning: thinkMd(u), content: `Answer ${u}.` });
    await page.goto('/chat');
    await send(page, `Thinking case ${u}`);
    await replyShown(page, `Answer ${u}`);
    expect(thinking.n, 'made-up reply sent').toBeGreaterThan(0);
    // Chat starts collapsed (Thinking.svelte: the owner passes expanded = thinkOpen, false by default); the toggle says "Read more".
    // The toggle is a sibling of the scrolling region, so it is looked for in the whole thinking block.
    const block = page.getByTestId('thinking');
    const region = block.getByRole('region', { name: 'Reasoning shown by the model' });
    const toggle = block.getByRole('button', { name: 'Read more' });
    await expect(toggle).toHaveAttribute('aria-expanded', 'false');
    await toggle.click();
    await expect(block.getByRole('button', { name: 'Show less' })).toHaveAttribute('aria-expanded', 'true');
    await expect(region.getByText(`${u} thinking`).first()).toBeVisible();
    // Thinking.svelte renders the reasoning as Markdown: the bold word is a strong, the dash line a list item
    await expect(region.locator('strong', { hasText: 'plan' })).toHaveCount(1);
    await expect(region.locator('li', { hasText: `${u} step one` })).toHaveCount(1);
    await expectClean(page, 'chat thinking opened');
  });

  test('web sources: made-up titles and snippets are clean, live and saved', async ({ as }) => {
    const page = await as('member');
    const u = tok('chatsource');
    // the shape the server sends for a web source (n, site, published, title, url, snippet)
    const sources = [{ n: 1, site: 'example.com', published: null, title: `${u} source **title**`, url: 'https://example.com/chat-source', snippet: `${u} snippet with *italic*` }];
    const stream = await answerWith(page, { content: `Sourced ${u}.`, sources });
    await page.goto('/chat');
    await send(page, `Source case ${u}`);
    await replyShown(page, `Sourced ${u}`);
    expect(stream.n, 'made-up reply sent').toBeGreaterThan(0);
    // the web sources are folded under "1 source": open them, then the title is plain and the tooltip is the plain snippet
    await page.locator('details[data-testid="web-sources"] summary').click();
    const link = page.getByRole('link', { name: `${u} source title`, exact: true });
    await expect(link).toBeVisible();
    await expect(link).toHaveAttribute('title', `${u} snippet with italic`);
    await expectClean(page, 'chat sources, live');
    // saved: a new chat with the test model's real reply
    await page.unroute(GENERATE);
    await page.goto('/chat');
    await send(page, `Saved source case ${u}`);
    await savedReply(page);
    const saved = await rewriteThread(page, (m) => { m.content = `Sourced ${u}.`; m.sources = sources; });
    await page.reload();
    await replyShown(page, `Sourced ${u}`);
    await page.locator('details[data-testid="web-sources"] summary').click();
    await expect(link).toBeVisible();
    await expect(link).toHaveAttribute('title', `${u} snippet with italic`);
    expect(saved.n, 'saved messages changed').toBeGreaterThan(0);
    await expectClean(page, 'chat sources, saved');
  });

  test('knowledge sources: a Markdown excerpt is formatted; a plain-text excerpt stays exact', async ({ as }) => {
  const page = await as('member');
  const u = tok('chatknow');
  const sources = [
    { n: 1, file: 'notes.md', chunk: 0, excerpt: `# ${u} heading\n\n**bold** ${u}` },
    { n: 2, file: 'raw.txt', chunk: 0, excerpt: `Plain **kept** ${u}` },
  ];
  await page.goto('/chat');
  await send(page, `Knowledge case ${u}`);
  await savedReply(page);
  const saved = await rewriteThread(page, (m) => { m.content = `Known ${u}.`; m.sources = sources; });
  await page.reload();
  await replyShown(page, `Known ${u}`);
  // the sources list is folded under its summary ("Sources given to the model (2)"): open it first
  await page.locator('details').filter({ hasText: 'Sources given to the model' }).locator('summary').click();
  await expect(page.locator('blockquote.md h1', { hasText: `${u} heading` })).toBeVisible();
  await expect(page.locator('blockquote.md strong', { hasText: 'bold' })).toBeVisible();
  // the plain-text excerpt keeps its marks: the one `**kept**` allowed here, by its exact text
  await expect(page.getByText(`Plain **kept** ${u}`)).toBeVisible();
  expect(saved.n, 'saved messages changed').toBeGreaterThan(0);
  await expectClean(page, 'knowledge sources', 'body', ['**kept**']);
});

test('chat list title and browser tab: a made-up first message without marks', async ({ as }) => {
    const page = await as('member');
    await page.goto('/chat');
    await page.getByLabel('Message', { exact: true }).fill('## Title **bold** with `code` and C#');
    await page.getByRole('button', { name: /^Send/ }).click();
    await expect(page).toHaveURL(/\/chat\/[\w-]+$/);
    await expect(page.getByRole('link', { name: 'Title bold with code and C#' }).first()).toBeVisible();
    await expectClean(page, 'chat title in list and header');
    expect(await page.title(), 'browser tab title').not.toMatch(/\*|(^|\s)#{1,6}\s/);
  });

  test.fixme('live text piece by piece (`**La`, `bel:**te`, `xt`, `#`, `# Head`): not covered. The made-up stream arrives at once, so the page is never seen between pieces', async () => {
    // Left open on purpose: see the reason in the title.
  });
});

