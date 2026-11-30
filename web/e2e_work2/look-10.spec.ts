// Raw Markdown marks (#, *, \*) must not show in Work. Made-up text goes through the real page code (page.route keeps the real
// response and changes only its text). Real backend: playwright.work2-real.config.ts. Copy of the scanner in e2e/look-10.spec.ts.

// Work: made-up text goes through the real page code. Each place keeps the real response and changes only its text (route.fetch,
// then route.fulfill), or adds frames to the real events stream. Runs are finished before the page opens, so the events stream
// ends. Every test first checks that its made-up token is on the page, then checks the Markdown and the kept names.
import type { Page, Route } from '@playwright/test';
import { expect, openAgents, openConversation, openTab, startConversation, test, TOPIC, type Person } from './support';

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


const W = '/api/work/v2';
test.use({ permissions: ['clipboard-read', 'clipboard-write'] });
const tok = (n: string) => `Tk${n}Zq`;
const apiRe = (p: string) => new RegExp(`/api/work/v2${p}(\\?.*)?$`);
const listOf = (j: any, key: string): any[] => (Array.isArray(j) ? j : (j?.[key] ?? []));

/** Lets the real response through, changes what `fn` changes, and answers with it. */
async function rewriteJson(route: Route, fn: (j: any) => void) {
  const res = await route.fetch();
  const j = await res.json();
  fn(j);
  await route.fulfill({ response: res, json: j });
}
/** Lets the real events stream through and adds made-up frames after it (the run is finished, so the stream ends). */
async function appendFrames(route: Route, frames: Record<string, unknown>[]) {
  const res = await route.fetch();
  const body = await res.text();
  await route.fulfill({ response: res, body: body + frames.map((f) => `data: ${JSON.stringify(f)}\n\n`).join('') });
}

/** Rewrites an event stream frame by frame. `fn` gets each frame's data and returns it (changed in place or new) or null to drop
 *  the frame. What changed is decided by the text, because `fn` can change its own object. A frame that is kept and not changed
 *  keeps its exact bytes: its id:, event: and data: lines and its place in the order. */
async function editEvents(route: Route, fn: (ev: any) => any): Promise<void> {
  const res = await route.fetch();
  const body = await res.text();
  const out: string[] = [];
  for (const block of body.split('\n\n')) {
    const lines = block.split('\n');
    const i = lines.findIndex((l) => l.startsWith('data: '));
    if (i < 0) { out.push(block); continue; }
    const ev = JSON.parse(lines[i].slice(6));
    const before = JSON.stringify(ev);
    const next = fn(ev);
    if (next === null) continue;
    const after = JSON.stringify(next);
    if (after === before) { out.push(block); continue; }
    lines[i] = `data: ${after}`;
    out.push(lines.join('\n'));
  }
  await route.fulfill({ response: res, body: out.join('\n\n') });
}

/** Every Markdown case in one answer, with the must-keep names. `u` is the token that proves the text is on the page. */
function answerMd(u: string) {
  return [
    `# ${u} title`, '', `Plain ${u} paragraph with **bold**, *italic*, ***both*** and \`code *x*\`.`, '',
    `##${u} no space`, '', `**${u} Label:**text`, '', `** ${u} spaced **`, '',
    `Paragraph before ${u}`, `## ${u} after a paragraph`,
    `- ${u} item`, `- ${u} **nested** item`, `  - ${u} child`, '',
    `1. ${u} first`, '2. second', '',
    `| ${u} a | b |`, '| --- | --- |', '| *x* | **y** |', '',
    `> ${u} quoted`, '',
    `[${u} link](https://example.com/page)`, '',
    'Keep #include, C#, #123, #fff, *.md, 2 * 3 * 4, a*b*c, snake_case_name, **kwargs, a_b*c.', '',
    'Names: __init__.py, src/__init__.py, __main__, obj.__class__.', '',
  ].join('\n');
}
/** Reasoning text with the same kinds of Markdown. */
function thinkMd(u: string) {
  return [`${u} thinking **plan**`, '', `- ${u} step one`, `##${u} weak heading`, 'Names: __main__, obj.__class__.'].join('\n');
}

/** A finished run folds to its line (data-testid="activity"): open it to reach its rows, tasks, notices and steer bubbles. */
async function openRun(page: Page) {
  const act = page.getByTestId('activity').first();
  await expect(act).toHaveAttribute('aria-expanded', 'false');
  await act.click();
  await expect(act).toHaveAttribute('aria-expanded', 'true');
}

async function finished(person: Person, text: string, prjName = 'Look ten') {
  const p = await person.profile('Market research', { mode: 'auto' });
  const j = await person.project(p.id, prjName);
  const run = await person.finishedRun({ pid: p.id, prj: j.id, text, mode: 'auto' });
  return { pid: p.id, prj: j.id, ...run };
}
const body = (text: string) => `${TOPIC}\n\n${text}`;

test('saved answer: made-up Markdown is formatted, no marks, names kept', async ({ page, person }) => {
  const u = tok('answer');
  const r = await finished(person, body('Saved answer case.'));
  await page.route(apiRe(`/conversations/${r.cid}/messages`), (route) => rewriteJson(route, (j) => {
    for (const m of listOf(j, 'messages')) if (m.role === 'assistant') m.content = answerMd(u);
  }));
  await openConversation(page, r.cid);
  await expect(page.getByText(`${u} paragraph`).first()).toBeVisible();
  await expect(page.locator('h1', { hasText: `${u} title` })).toBeVisible();
  await expect(page.locator('h2', { hasText: `${u} no space` })).toBeVisible();
  await expect(page.locator('h2', { hasText: `${u} after a paragraph` })).toBeVisible();
  await expect(page.locator('strong', { hasText: `${u} Label:` })).toBeVisible();
  await expect(page.locator('li', { hasText: `${u} nested` }).locator('strong')).toHaveCount(1);
  await expect(page.locator('table', { hasText: `${u} a` }).locator('em')).toHaveCount(1);
  await expect(page.locator('blockquote', { hasText: `${u} quoted` })).toBeVisible();
  await expectClean(page, 'saved answer');
  await expectKept(page, 'saved answer');
});

test('saved answer: an escaped symbol stays a symbol (the only allowed `**escaped**`)', async ({ page, person }) => {
  const u = tok('escape');
  const r = await finished(person, body('Escape case.'));
  await page.route(apiRe(`/conversations/${r.cid}/messages`), (route) => rewriteJson(route, (j) => {
    for (const m of listOf(j, 'messages')) if (m.role === 'assistant') m.content = `\\*\\*escaped\\*\\* ${u}`;
  }));
  await openConversation(page, r.cid);
  await expect(page.getByText(u).first()).toBeVisible();
  const text = await page.evaluate(() => document.body.innerText);
  expect(text, 'the escaped text shows as typed').toContain('**escaped**');
  await expect(page.locator('strong', { hasText: 'escaped' })).toHaveCount(0);
  await expectClean(page, 'escaped answer', 'body', [ESCAPED_ONLY]);
});

test('AI answer: a whole answer inside a markdown fence is formatted', async ({ page, person }) => {
  const u = tok('wholefence');
  const r = await finished(person, body('Whole fence case.'));
  await page.route(apiRe(`/conversations/${r.cid}/messages`), (route) => rewriteJson(route, (j) => {
    for (const m of listOf(j, 'messages')) if (m.role === 'assistant') m.content = `\`\`\`markdown\n# ${u} whole\n\n**bold** ${u}\n\`\`\``;
  }));
  await openConversation(page, r.cid);
  await expect(page.locator('h1', { hasText: `${u} whole` })).toBeVisible();
  await expect(page.locator('strong', { hasText: 'bold' })).toBeVisible();
  await expect(page.locator('pre', { hasText: `${u} whole` })).toHaveCount(0);
  await expectClean(page, 'whole fenced answer');
});

test('AI answer: a Markdown example inside a normal answer stays code', async ({ page, person }) => {
  const u = tok('example');
  const r = await finished(person, body('Example case.'));
  await page.route(apiRe(`/conversations/${r.cid}/messages`), (route) => rewriteJson(route, (j) => {
    for (const m of listOf(j, 'messages')) if (m.role === 'assistant') m.content = `Here is an example:\n\n\`\`\`markdown\n# ${u} example\n\n**shown** ${u}\n\`\`\`\n\nAfter the example.`;
  }));
  await openConversation(page, r.cid);
  await expect(page.locator('pre', { hasText: `# ${u} example` })).toBeVisible();
  await expect(page.locator('h1', { hasText: `${u} example` })).toHaveCount(0);
  await expect(page.getByText('After the example.')).toBeVisible();
});

test('user message: a fence stays code; the mistakes and kept names are clean; Copy is exact', async ({ page, person }) => {
  const u = tok('usercode');
  const m = tok('usermsg');
  const r = await finished(person, body('User fence case.'));
  const text = `Look at this:\n\n\`\`\`markdown\n# ${u} user\n\`\`\`\n\n${answerMd(m)}`;
  const sent = await person.send({ pid: r.pid, prj: r.prj, text });
  await person.finish(sent);
  await openConversation(page, sent.cid);
  await expect(page.locator('pre', { hasText: `# ${u} user` })).toBeVisible();
  await expect(page.locator('h1', { hasText: `${u} user` })).toHaveCount(0);
  await expect(page.locator('h2', { hasText: `${m} no space` })).toBeVisible();
  await expect(page.locator('strong', { hasText: `${m} Label:` })).toBeVisible();
  await expectClean(page, 'user message');
  await expectKept(page, 'user message');
  await page.getByRole('button', { name: 'Copy message' }).last().click();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(text);
});

test('user message sent while agents work: formatted and clean', async ({ page, person }) => {
  const u = tok('steer');
  const p = await person.profile('Market research', { mode: 'auto' });
  const j = await person.project(p.id, 'Steer');
  const first = await person.send({ pid: p.id, prj: j.id, text: TOPIC, mode: 'auto' });
  await person.send({ pid: p.id, prj: j.id, text: `**${u} check** this while you work\n\n${answerMd(u)}`, cid: first.cid });
  await person.finish(first);
  await openConversation(page, first.cid);
  await openRun(page);
  await expect(page.locator('strong', { hasText: `${u} check` })).toBeVisible();
  await expect(page.locator('h2', { hasText: `${u} no space` })).toBeVisible();
  await expectClean(page, 'message sent while working');
});

test('saved answer: clean after a reload', async ({ page, person }) => {
  const u = tok('reload');
  const r = await finished(person, body('Reload case.'));
  await page.route(apiRe(`/conversations/${r.cid}/messages`), (route) => rewriteJson(route, (j) => {
    for (const m of listOf(j, 'messages')) if (m.role === 'assistant') m.content = answerMd(u);
  }));
  await openConversation(page, r.cid);
  await page.reload();
  await openConversation(page, r.cid);
  await expect(page.getByText(`${u} paragraph`).first()).toBeVisible();
  await expectClean(page, 'answer after reload');
});

test('thinking, turned on: made-up reasoning is shown in full and clean', async ({ page, person }) => {
  const u = tok('think');
  const r = await finished(person, body('Thinking case.'));
  await page.route(new RegExp(`/api/work/v2/runs/${r.rid}/agents/[^/]+/transcript(\\?.*)?$`), (route) => rewriteJson(route, (j) => {
    for (const s of j.steps ?? []) s.reasoning = thinkMd(u);
  }));
  await openConversation(page, r.cid);
  // thinking is on by default: the toggle offers to hide it
  const toggle = page.getByTestId('thinking-toggle');
  await expect(toggle).toHaveText(/Hide thinking/);
  await openRun(page);
  await expect(page.getByText(`${u} thinking`).first()).toBeVisible();
  await expectClean(page, 'thinking on');
});

test('agents: names and final results (agent chat) are clean', async ({ page, person }) => {
  const u = tok('agent');
  const r = await finished(person, body('Agents case.'));
  // the orchestrator always shows as "Orchestrator"; the helpers (agents with a parent) carry the topic names
  const real = await person.api.get(`${W}/runs/${r.rid}`);
  const helpers = new Set<string>((real.agents ?? []).filter((a: any) => a.parent_agent_id).map((a: any) => a.id));
  expect(helpers.size, 'the run has a helper agent').toBeGreaterThan(0);
  const topic = `${u} topic`, result = `${u} result **final**`;
  let snapshotEdits = 0, frameEdits = 0;
  await page.route(new RegExp(`/api/work/v2/runs/${r.rid}(\\?.*)?$`), (route) => rewriteJson(route, (j) => {
    snapshotEdits++;
    for (const a of (j.run ?? j).agents ?? []) if (helpers.has(a.id)) { a.title = topic; a.result_summary = result; }
  }));
  // the replayed agent frames carry the same title and result, at the top level or inside `agent`, so both sources agree
  await page.route(apiRe(`/runs/${r.rid}/events`), (route) => editEvents(route, (ev) => {
    const id = ev.agent_id ?? ev.agent?.id;
    if (!['agent_started', 'agent_status', 'agent_finished'].includes(ev.type) || !helpers.has(id)) return ev;
    let touched = false;
    const set = (o: any) => {
      if ('title' in o) { o.title = topic; touched = true; }
      if ('result_summary' in o) { o.result_summary = result; touched = true; }
    };
    set(ev);
    if (ev.agent && typeof ev.agent === 'object') set(ev.agent);
    if (touched) frameEdits++;
    return ev;
  }));
  await page.route(new RegExp(`/api/work/v2/runs/${r.rid}/agents/[^/]+/transcript(\\?.*)?$`), (route) => rewriteJson(route, (j) => {
    for (const s of j.steps ?? []) s.content = `${u} final answer\n\n**Done** ${u}`;
  }));
  await openConversation(page, r.cid);
  await openRun(page);
  const panel = page.getByTestId('right-panel');
  if (!(await panel.isVisible())) await page.getByTestId('panel-toggle').click();
  await openAgents(page);
  await expect(panel.getByText(topic).first()).toBeVisible();
  await expectClean(page, 'agents panel', '[data-testid="right-panel"]');
  // the orchestrator is "Orchestrator", so the made-up name is on a helper: open that helper's chat
  await panel.getByText(topic).first().click();
  await expect(page.getByText(`${u} result`).first()).toBeVisible();
  await expectClean(page, 'agent chat');
  await expect.poll(() => snapshotEdits, { message: 'the made-up snapshot was used' }).toBeGreaterThan(0);
  await expect.poll(() => frameEdits, { message: 'at least one replayed agent frame was changed' }).toBeGreaterThan(0);
});

test('plan waiting for approval: its task titles show, and the remove label is clean', async ({ page, person }) => {
  const u = tok('plan');
  const r = await finished(person, body('Plan case.'));
  // no spec helper leaves a run waiting for plan approval: this finished run is given the snapshot of a waiting plan, and
  // the replayed run_status, plan_updated and task_status frames are dropped so they cannot move the status or the tasks on
  const t1 = `${u} **task** one`, t2 = `${u} task two`;
  let snapshotEdits = 0, planFrames = 0;
  await page.route(new RegExp(`/api/work/v2/runs/${r.rid}(\\?.*)?$`), (route) => rewriteJson(route, (j) => {
    snapshotEdits++;
    const run = j.run ?? j;
    run.status = 'planned';
    run.tasks = [
      { id: 'look10-task-1', key: 'one', title: t1, role: 'research', status: 'planned' },
      { id: 'look10-task-2', key: 'two', title: t2, role: 'research', status: 'planned' },
    ];
  }));
  await page.route(apiRe(`/runs/${r.rid}/events`), (route) => editEvents(route, (ev) => {
    if (!['run_status', 'plan_updated', 'task_status'].includes(ev.type)) return ev;
    planFrames++;
    return null;
  }));
  await openConversation(page, r.cid);
  await expect(page.getByRole('heading', { name: 'The plan has 2 tasks' })).toBeVisible();
  await expect(page.getByText(`${u} task one`).first()).toBeVisible();
  await expect(page.getByRole('button', { name: `Remove task ${u} task one` })).toBeVisible();
  await expectClean(page, 'plan waiting for approval');
  await expect.poll(() => snapshotEdits, { message: 'the made-up plan snapshot was used' }).toBeGreaterThan(0);
  await expect.poll(() => planFrames, { message: 'plan frames were dropped' }).toBeGreaterThan(0);
});

test('artifact in the saved run data only: the server\'s real record, a clean title', async ({ page, person }) => {
  const u = tok('artifact');
  const r = await finished(person, body('Artifact case.'));
  // the real data: the snapshot lists artifact_id (tools/core.py ArtifactRef, runs.py run_view); the record has id (profiles.py artifact_view)
  const real = await person.api.get(`${W}/runs/${r.rid}`);
  expect(real.artifacts?.length, 'the run saved an artifact').toBeGreaterThan(0);
  const aid: string = real.artifacts[0].artifact_id;
  expect(aid, 'real field name artifact_id').toBeTruthy();
  const record = await person.api.get(`${W}/artifacts/${aid}`);
  expect(record.id, 'the real record uses id').toBe(aid);
  const made = `${u} report **title**`;
  let snapshotEdits = 0, recordEdits = 0, droppedFrames = 0;
  await page.route(new RegExp(`/api/work/v2/runs/${r.rid}(\\?.*)?$`), (route) => rewriteJson(route, (j) => {
    snapshotEdits++;
    (j.run ?? j).artifacts[0].title = made;
  }));
  // the panel asks for the record of an artifact with no mime: the same made-up title there (exact route, no /content or /preview)
  await page.route(new RegExp(`/api/work/v2/artifacts/${aid}(\\?.*)?$`), (route) => rewriteJson(route, (j) => {
    recordEdits++;
    j.title = made;
  }));
  // no artifact_added event reaches the page: the saved data is the only source
  await page.route(apiRe(`/runs/${r.rid}/events`), (route) => editEvents(route, (ev) => {
    if (ev.type !== 'artifact_added') return ev;
    droppedFrames++;
    return null;
  }));
  await openConversation(page, r.cid);
  const panel = page.getByTestId('right-panel');
  if (!(await panel.isVisible())) await page.getByTestId('panel-toggle').click();
  await openTab(panel, 'Artifacts');
  await expect(panel.getByText(`${u} report`).first()).toBeVisible();
  await expectClean(page, 'artifacts panel (saved)', '[data-testid="right-panel"]');
  await expect.poll(() => snapshotEdits, { message: 'the made-up snapshot was used' }).toBeGreaterThan(0);
  await expect.poll(() => recordEdits, { message: 'the made-up record was used' }).toBeGreaterThan(0);
  await expect.poll(() => droppedFrames, { message: 'at least one artifact_added frame was removed' }).toBeGreaterThan(0);
});

test('artifact in a live update only: the saved snapshot has none, the update carries the artifact', async ({ page, person }) => {
  const u = tok('liveart');
  const r = await finished(person, body('Live artifact case.'));
  // the snapshot is made to have no saved artifact; the artifact arrives as a live update, with the server's flat fields
  await page.route(new RegExp(`/api/work/v2/runs/${r.rid}(\\?.*)?$`), (route) => rewriteJson(route, (j) => {
    const run = j.run ?? j;
    run.artifacts = [];
    run.artifact_count = 0;
  }));
  await page.route(apiRe(`/runs/${r.rid}/events`), (route) => appendFrames(route, [{
    type: 'artifact_added', run_id: r.rid, artifact_id: 'look10-live-art', title: `${u} report **title**`, kind: 'report', tool_call_id: 'look10-tc',
  }]));
  await openConversation(page, r.cid);
  const panel = page.getByTestId('right-panel');
  if (!(await panel.isVisible())) await page.getByTestId('panel-toggle').click();
  await openTab(panel, 'Artifacts');
  await expect(panel.getByText(`${u} report`).first()).toBeVisible();
  await expectClean(page, 'artifacts panel (live)', '[data-testid="right-panel"]');
});

test('sources: a made-up source title and snippet are clean', async ({ page, person }) => {
  const u = tok('source');
  const r = await finished(person, body('Source case.'));
  await page.route(apiRe(`/runs/${r.rid}/events`), (route) => appendFrames(route, [{
    type: 'source_added', run_id: r.rid, source_id: 'look10-src', url: 'https://example.com/look10', title: `${u} source **title**`, snippet: `${u} snippet with *italic*`, kind: 'web', tool_call_id: 'look10-tc',
  }]));
  await openConversation(page, r.cid);
  const panel = page.getByTestId('right-panel');
  if (!(await panel.isVisible())) await page.getByTestId('panel-toggle').click();
  await openTab(panel, 'Sources');
  await expect(panel.getByText(`${u} source`).first()).toBeVisible();
  await expectClean(page, 'sources panel', '[data-testid="right-panel"]');
});

test('notices: a made-up notice in the run is clean', async ({ page, person }) => {
  const u = tok('notice');
  const r = await finished(person, body('Notice case.'));
  await page.route(apiRe(`/runs/${r.rid}/events`), (route) => appendFrames(route, [{
    type: 'notice', run_id: r.rid, kind: 'budget', text: `${u} notice with **bold** and # hash`,
  }]));
  await openConversation(page, r.cid);
  await openRun(page);
  await expect(page.getByText(`${u} notice`).first()).toBeVisible();
  await expectClean(page, 'notices');
});

test('knowledge notes on a profile page: a note made through the real API shows its title, clean', async ({ page, person }) => {
  const u = tok('knowledge');
  const p = await person.profile('Knowledge owner', { mode: 'auto' });
  // POST /profiles/{pid}/knowledge with JSON {title, text}: the server stores the note; the page lists it from the real response
  await person.api.post(`${W}/profiles/${p.id}/knowledge`, { title: `${u} note **title**`, text: 'A note body with *italic* text.' });
  await page.goto(`/work/profile/${p.id}`);
  await expect(page.getByText(`${u} note`).first()).toBeVisible();
  await expectClean(page, 'knowledge notes');
});

test('memories, decisions, profile and project pages carry made-up Markdown, clean', async ({ page, person }) => {
  const u = tok('memory');
  const p = await person.profile(`## ${u} profile **name**`, { description: `**${u}** description`, identity: `# ${u} who`, instructions: `- ${u} rule`, background: `${u} C# and #123` });
  const j = await person.project(p.id, `## ${u} project **name**`, { brief: `**${u}** brief`, objectives: `- ${u} goal`, instructions: `> ${u} stay` });
  await person.api.post(`${W}/profiles/${p.id}/memories`, { text: `**${u}** remember the *budget*: #1 rule, see *.md files`, kind: 'fact' });
  await person.api.post(`${W}/projects/${j.id}/decisions`, { title: `## ${u} decision`, decision: `**Use** the *lighter* option ${u}`, rationale: `> because ${u} \`snake_case_name\`` });
  await page.goto(`/work/profile/${p.id}`);
  await expect(page.getByText(`${u} remember`).first()).toBeVisible();
  await expectClean(page, 'profile page and memories');
  // the project's artifacts: the real list is a bare array of artifact_view records; two made-up records join it
  const now = Math.floor(Date.now() / 1000);
  let listEdits = 0;
  await page.route(apiRe(`/projects/${j.id}/artifacts`), (route) => rewriteJson(route, (list: any[]) => {
    listEdits++;
    list.push(
      { id: 'look10-art-1', profile_id: p.id, project_id: j.id, run_id: null, conversation_id: null, title: `**${u} artifact** report`, kind: 'report', mime: 'text/markdown', size: 42, sha256: null, workspace_path: null, created_at: now },
      { id: 'look10-art-2', profile_id: p.id, project_id: j.id, run_id: null, conversation_id: null, title: '__init__.py', kind: 'code', mime: 'text/x-python', size: 20, sha256: null, workspace_path: '__init__.py', created_at: now },
    );
  }));
  await page.goto(`/work/p/${j.id}`);
  await expect(page.getByText(`${u} decision`).first()).toBeVisible();
  await expect(page.locator('#artifacts').getByText(`${u} artifact report`).first()).toBeVisible();
  await expect(page.getByRole('link', { name: `Download ${u} artifact report` })).toBeVisible();
  await expect(page.locator('#artifacts .nm', { hasText: '__init__.py' })).toHaveText('__init__.py');
  await expect(page.getByRole('link', { name: 'Download __init__.py' })).toBeVisible();
  await expectClean(page, 'project page and decisions');
  await expect.poll(() => listEdits, { message: 'the made-up artifact list was used' }).toBeGreaterThan(0);
});

test('sidebar, header and browser tab show a made-up title without marks', async ({ page, person }) => {
  const p = await person.profile('Titles', { mode: 'auto' });
  const j = await person.project(p.id, 'Titles');
  const c = await person.conversation(p.id, '## Title **bold** with `code` and C#', j.id);
  await person.send({ pid: p.id, prj: j.id, text: TOPIC, cid: c.id, mode: 'auto' }).then((s) => person.finish(s));
  await openConversation(page, c.id);
  await expect(page.getByText('Title bold with code and C#').first()).toBeVisible();
  await expectClean(page, 'titles');
  expect(await page.title(), 'browser tab title').not.toMatch(/\*|(^|\s)#{1,6}\s/);
});

test('approval card: formatted reason and risk, the exact command stays in its <pre>', async ({ page, person }) => {
  const u = tok('approval');
  const p = await person.profile('Approvals', { mode: 'ask' });
  const j = await person.project(p.id, 'Approvals');
  const sent = await person.send({ pid: p.id, prj: j.id, text: TOPIC, mode: 'ask' });
  // wait through the API until the run really has an approval waiting (time limit); run_view lists it (runs.py call_out)
  let waiting: any[] = [];
  await expect.poll(async () => { waiting = (await person.api.get(`${W}/runs/${sent.rid}`)).approvals ?? []; return waiting.length; },
    { timeout: 120_000, message: 'a real approval is waiting' }).toBeGreaterThan(0);
  expect(waiting[0].tool, 'real field name tool').toBeTruthy();
  // the snapshot's reason is approval_reason (runs.py call_out, fold.ts approvalOf) and its risk is risk. The first approval is a
  // file write, so the record is made a command: its main argument is then args.command, shown exactly as it will run
  const command = `echo "#${u} C#" && wc -w report.md`;
  const reason = `**${u} reason** for \`snake_case_name\` and C#`;
  const risk = `*${u} risk* in #123`;
  let snapshotEdits = 0;
  await page.route(new RegExp(`/api/work/v2/runs/${sent.rid}(\\?.*)?$`), (route) => rewriteJson(route, (run) => {
    snapshotEdits++;
    for (const a of (run.run ?? run).approvals ?? []) { a.approval_reason = reason; a.risk = risk; a.tool = 'run_command'; a.effect = 'exec'; a.args = { command }; }
  }));
  // the live approval_request would replace these values: this run's event stream is blocked
  await page.route(apiRe(`/runs/${sent.rid}/events`), (route) => route.abort());
  await page.goto(`/work/c/${sent.cid}`);
  const card = page.locator('.ask', { hasText: `${u} reason` }).first();
  await expect(card).toBeVisible({ timeout: 45_000 });
  await expect(card.locator('.why strong', { hasText: `${u} reason` })).toBeVisible();
  await expect(card.locator('.why code', { hasText: 'snake_case_name' })).toBeVisible();
  await expect(card.locator('.risk em', { hasText: `${u} risk` })).toBeVisible();
  await expect(card.getByRole('heading', { name: /wants to run a command$/ })).toBeVisible();
  expect(await card.locator('pre').textContent(), 'the exact command and nothing else').toBe(command);
  await expectClean(page, 'approval card');
  await expect.poll(() => snapshotEdits, { message: 'the made-up approval snapshot was used' }).toBeGreaterThan(0);
  await person.finish(sent);
});

// The [[livemd]] run (backend/tests/work2_webscript.py) sends its thought and its answer one character at a time, slowly enough
// for each character to be its own step on the page. Nothing here is made up in the browser: it is the real stream.
type LiveSeen = { thinking: string[]; 'live-text': string[]; bad: string[] };
/** Looks at the text still being written at every frame. Keeps each different state it showed, and reports a raw mark outside code
 *  (only the two sums are taken out, by their exact text) and any bold or italics that are not the start of the expected words. */
function watchLiveMarks() {
  const out: LiveSeen = { thinking: [], 'live-text': [], bad: [] };
  (window as unknown as { __liveSeen: LiveSeen }).__liveSeen = out;
  const expected: Record<string, string[]> = { STRONG: ['Step 1', 'sell more'], EM: ['findings'] };
  const last: Record<string, string> = {};
  const look = () => {
    for (const id of ['thinking', 'live-text'] as const) {
      const el = document.querySelector<HTMLElement>(`section.run [data-testid="${id}"][aria-busy="true"]`);
      if (!el || el.innerHTML === last[id]) continue;
      last[id] = el.innerHTML;
      const shown = (el.textContent ?? '').trim();
      out[id].push(shown);
      const copy = el.cloneNode(true) as HTMLElement;
      copy.querySelectorAll('code, pre').forEach((c) => c.replaceWith(' '));
      if (/[*#`\\]/.test((copy.textContent ?? '').replace(/x\*\*2|2\*a(\*b)?/g, ''))) out.bad.push(`${id}, raw mark: ${shown.slice(-60)}`);
      copy.querySelectorAll('strong, em').forEach((m) => {
        const t = m.textContent ?? '';
        if (!expected[m.tagName].some((k) => k.startsWith(t))) out.bad.push(`${id}, wrong ${m.tagName.toLowerCase()}: ${t}`);
      });
    }
    requestAnimationFrame(look);
  };
  look();
}

test('live answer: no raw mark or wrong formatting at any step while the thought and the answer are written', async ({ page, person }) => {
  await person.profile('Live Markdown', { mode: 'full' });
  await page.goto('/work');
  await expect(page.getByRole('heading', { name: 'New conversation' })).toBeVisible();
  await page.evaluate(watchLiveMarks);   // before the message is sent, so the first character is seen too
  await startConversation(page, '[[livemd]] Write the findings.');

  // the finished answer: the same words, formatted, with the sums and the code as typed
  const answer = page.locator('.answer').first();
  await expect(answer.getByRole('heading', { name: 'Key findings' })).toBeVisible({ timeout: 90_000 });
  await expect(answer.locator('strong')).toHaveText(['Step 1', 'sell more']);
  await expect(answer.locator('em')).toHaveText(['findings']);
  await expect(answer.locator('li')).toHaveText(['Keep x**2 and 2*a*b', 'Keep **code** too']);
  await expect(answer.locator('li code')).toHaveText('**code**');

  const seen = await page.evaluate(() => (window as unknown as { __liveSeen: LiveSeen }).__liveSeen);
  expect(seen.bad, 'raw marks or wrong formatting while the text was being written').toEqual([]);
  // proof that it was watched as it was written: 71 and 20 different states are possible, and a busy computer may join a few
  expect(seen['live-text'].length, 'different states of the answer').toBeGreaterThanOrEqual(50);
  expect(seen.thinking.length, 'different states of the thought').toBeGreaterThanOrEqual(12);
  // both sides of a bold run that closes right before a letter
  expect(seen['live-text'].some((t) => t.endsWith('Step 1')), 'seen just before the bold run closed').toBe(true);
  expect(seen['live-text'].some((t) => t.endsWith('Step 1Do')), 'seen just after it').toBe(true);
});

test('scanner self-test: finds raw marks, ignores code and kept text, escapes only in its own case', async ({ page }) => {
  await page.goto('/work');
  await withBox(page, '<p style="white-space:pre">**raw bold**\n## raw heading\n* list item</p><p title="**tip**">tip</p>', async (scope) => {
    const hits = await leaks(page, scope);
    const kinds = hits.map((h) => h.kind);
    expect(kinds.filter((k) => k.startsWith('asterisk')).length, `found: ${fmt(hits)}`).toBeGreaterThanOrEqual(3);
    expect(kinds.some((k) => k.startsWith('heading')), `found: ${fmt(hits)}`).toBe(true);
    expect(kinds.some((k) => k.startsWith('tooltip')), `found: ${fmt(hits)}`).toBe(true);
  });
  await withBox(page, '<pre>## in pre</pre><code>**in code**</code><p>C# #include *.md 2 * 3 * 4 snake_case_name **kwargs a*b*c a_b*c #123 #fff</p>', async (scope) => {
    expect(await leaks(page, scope), 'code and kept text are not reported').toEqual([]);
  });
  await withBox(page, '<p>**Findings** and * item</p>', async (scope) => {
    expect((await leaks(page, scope, [ESCAPED_ONLY])).length, '**Findings** and a list marker are reported').toBeGreaterThanOrEqual(2);
  });
  await withBox(page, '<p>**escaped**</p>', async (scope) => {
    expect(await leaks(page, scope), 'the escape is reported by default').not.toEqual([]);
    expect(await leaks(page, scope, [ESCAPED_ONLY]), 'the escape passes only in its own test').toEqual([]);
  });
});
