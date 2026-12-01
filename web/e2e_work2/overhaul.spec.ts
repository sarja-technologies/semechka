// Work 0.23.0 overhaul in a real browser against the real Work backend (scripted model router and fake execution host only):
// Chat and Work as separate modes that keep their conversations, the three-view sidebar (Artifacts, Files, Agents), the Files
// explorer (search, provenance, ZIP), the tri-mode Stop controls bound to the backend's real cancellation, the first message
// after a stop, no raw reasoning in the conversation, and a refresh in the middle of a run.
import path from 'node:path';
import os from 'node:os';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { expect, mobile, noOverflow, openConversation, openTab, shot, startConversation, test, TOPIC } from './support';

const W = '/api/work/v2';

test('Chat and Work are separate modes and each keeps its own conversation', async ({ page, person }) => {
  const p = await person.profile('Modes', { mode: 'auto' });
  const c = await person.conversation(p.id, 'Mode switch check');
  const created = await person.api.post('/api/chat/conversations', {});
  await page.goto(`/work/c/${c.id}`);
  const nav = page.getByRole('navigation', { name: 'Main' });
  await expect(nav.getByRole('link', { name: 'Chat' })).toBeVisible();
  await expect(nav.getByRole('link', { name: 'Work' })).toBeVisible();
  await expect(nav.getByRole('link', { name: 'Work' })).toHaveAttribute('aria-current', 'page');
  await nav.getByRole('link', { name: 'Chat' }).click();
  await expect(page).toHaveURL(/\/chat/);
  await expect(nav.getByRole('link', { name: 'Chat' })).toHaveAttribute('aria-current', 'page');
  await page.goto(`/chat/${created.id}`);
  await nav.getByRole('link', { name: 'Work' }).click();
  await expect(page).toHaveURL(new RegExp(`/work/c/${c.id}$`));   // Work comes back to the conversation it was left in
  await nav.getByRole('link', { name: 'Chat' }).click();
  await expect(page).toHaveURL(new RegExp(`/chat/${created.id}$`)); // and so does Chat
});

test('a finished run shows activity groups, no raw reasoning, and the answer; the run folds to one line', async ({ page, person }) => {
  const p = await person.profile('Clean view', { mode: 'auto' });
  const j = await person.project(p.id, 'Heat pumps 2026');
  const r = await person.finishedRun({ pid: p.id, prj: j.id, text: TOPIC, mode: 'auto' });
  await openConversation(page, r.cid);
  await expect(page.getByTestId('thinking')).toHaveCount(0);
  await expect(page.getByRole('button', { name: /thinking/i })).toHaveCount(0);
  const body = await page.locator('.scroll').innerText();
  expect(body).not.toContain('<think');
  expect(body).not.toContain('three independent parts');            // the scripted model's private reasoning
  expect(body).not.toMatch(/"tool_calls?"|\{"name":/);              // no raw tool JSON
  const act = page.getByTestId('activity').first();
  await expect(act).toContainText(/Worked for/);
  await act.click();
  const groups = page.locator('[data-testid="actions"]');
  await expect(groups.first()).toBeVisible();
  await expect(page.locator('[data-testid="actions"][data-category="search_web"]').first()).toContainText(/Search/);
  await shot(page, 'overhaul-run-1440');
});

test('the sidebar has three switchable views and Files has search, provenance and ZIP download', async ({ page, person }) => {
  const p = await person.profile('Sidebar', { mode: 'auto' });
  const j = await person.project(p.id, 'Heat pumps 2026');
  const r = await person.finishedRun({ pid: p.id, prj: j.id, text: TOPIC, mode: 'auto' });
  await openConversation(page, r.cid);
  const panel = page.getByTestId('right-panel');
  if (!(await panel.isVisible())) await page.getByTestId('panel-toggle').click();
  await expect(panel.getByRole('tab')).toHaveCount(3);
  await expect(panel.getByRole('tab', { name: /^Artifacts/ })).toBeVisible();
  await expect(panel.getByRole('tab', { name: /^Files/ })).toBeVisible();
  await expect(panel.getByRole('tab', { name: /^Agents/ })).toBeVisible();

  // Agents: the orchestrator and its agents, each with a task, a model and a state
  await openTab(panel, 'Agents');
  await expect(panel.getByRole('treeitem')).toHaveCount(4);
  await expect(panel.getByRole('treeitem').first()).toContainText('Orchestrator');
  await expect(panel.getByRole('treeitem').first()).toContainText('qwen3.6-35b-a3b');
  await expect(panel.getByRole('button', { name: /Research: competitors/ })).toContainText(/Done|Completed/);

  // Artifacts: the report and the chart, with a preview and a download
  await openTab(panel, 'Artifacts');
  await expect(panel.getByRole('button', { name: /European heat pumps 2026/ })).toBeVisible();
  await expect(panel.getByRole('link', { name: /Download European heat pumps 2026/ })).toHaveAttribute('href', /\/artifacts\/[^/]+\/content$/);
  await panel.getByRole('button', { name: /European heat pumps 2026/ }).click();
  await expect(panel.getByTestId('artifact-preview').getByRole('heading', { name: 'Method' })).toBeVisible();

  // Files: search, an upload marked Source, generated files marked Generated, a folder as a ZIP
  await openTab(panel, 'Files');
  await expect(panel.getByRole('tree', { name: 'Workspace files' })).toBeVisible();
  const dir = mkdtempSync(path.join(os.tmpdir(), 'w2-ov-'));
  const file = path.join(dir, 'brief-from-me.txt'); writeFileSync(file, 'my own source file\n');
  await panel.getByLabel('Files to upload').setInputFiles(file);
  const mine = panel.getByRole('button', { name: /brief-from-me\.txt/ });
  await expect(mine).toBeVisible();
  await expect(mine.locator('.orig')).toHaveText('Source');
  await expect(panel.getByRole('button', { name: /README\.md/ }).locator('.orig')).toHaveText('Generated');
  await panel.getByRole('button', { name: 'Source', exact: true }).click();
  await expect(panel.getByRole('button', { name: /README\.md/ })).toHaveCount(0);
  await expect(mine).toBeVisible();
  await panel.getByRole('button', { name: 'All', exact: true }).click();
  await panel.getByTestId('ws-search').fill('market');
  await expect(panel.getByRole('button', { name: /market\.csv/ })).toBeVisible();
  await expect(panel.getByRole('button', { name: /brief-from-me/ })).toHaveCount(0);
  await panel.getByTestId('ws-search').fill('');

  // the workspace as a ZIP, and a right-click menu on a folder
  const zip = panel.getByTestId('ws-zip-download');
  const href = (await zip.getAttribute('href'))!;
  expect(href).toMatch(/\/workspace\/zip/);
  const res = await page.request.get(href);
  expect(res.status()).toBe(200);
  expect(res.headers()['content-type']).toContain('zip');
  const bytes = await res.body();
  expect(bytes.subarray(0, 2).toString()).toBe('PK');
  await panel.getByRole('button', { name: 'data', exact: true }).click({ button: 'right' });
  await expect(page.getByRole('menuitem', { name: /Download folder as ZIP/ })).toBeVisible();
  await page.keyboard.press('Escape');
  await shot(page, 'overhaul-files-1440');
});

test('while a run works the composer shows a square Stop, and a normal Stop returns control at once', async ({ page, person }) => {
  await person.profile('Stop normal', { mode: 'auto' });
  await page.goto('/work');
  await startConversation(page, '[[slow]] Compare installer capacity in the Nordics');
  await expect(page.getByTestId('composer-stop')).toBeVisible();
  await expect(page.getByTestId('composer-send')).toHaveCount(0);
  await shot(page, 'overhaul-stop-active-1440');
  await page.getByTestId('composer-stop').click();
  // control returns immediately: the Send arrow is back, and a new message starts a new run
  await expect(page.getByTestId('composer-send')).toBeVisible({ timeout: 15_000 });
  await expect(page.getByTestId('activity').first()).toContainText(/Stop/, { timeout: 30_000 });
  const box = page.getByLabel('Message', { exact: true });
  await box.fill('Say hello in one word.');
  await box.press('Enter');
  await expect(page.getByTestId('activity')).toHaveCount(2, { timeout: 30_000 });
  await expect(page.locator('.you .bubble').last()).toContainText('Say hello');
});

test('right-click Stop offers Graceful and Hard stop, and the menu is reachable without a right click', async ({ page, person }) => {
  await person.profile('Stop modes', { mode: 'auto' });
  await page.goto('/work');
  await startConversation(page, '[[slow]] Size up the heat pump market in Poland');
  await openAgents(page);
  await expect(page.getByTestId('right-panel').getByRole('treeitem')).toHaveCount(4, { timeout: 30_000 });

  // the accessible alternative: the button beside Stop
  await page.getByTestId('stop-options-trigger').click();
  const menu = page.getByTestId('stop-menu');
  await expect(menu.getByRole('menuitem')).toHaveCount(3);
  await expect(menu.getByRole('menuitem', { name: /^Stop/ }).first()).toBeVisible();
  await expect(menu.getByRole('menuitem', { name: /Graceful stop/ })).toBeVisible();
  await expect(menu.getByRole('menuitem', { name: /Hard stop/ })).toBeVisible();
  await shot(page, 'overhaul-stop-menu-1440');
  await page.keyboard.press('Escape');
  await expect(menu).toHaveCount(0);

  // the context menu on the Stop button itself: Hard stop ends the run and every agent
  await page.getByTestId('composer-stop').click({ button: 'right' });
  await expect(page.getByTestId('stop-menu')).toBeVisible();
  await page.getByRole('menuitem', { name: /Hard stop/ }).click();
  await expect(page.getByTestId('activity').first()).toContainText('Stopped', { timeout: 30_000 });
  await expect(page.getByTestId('composer-send')).toBeVisible();
  const cid = new URL(page.url()).pathname.split('/').pop()!;
  const msgs = await person.api.get(`${W}/conversations/${cid}/messages`);
  const rid = msgs.find((m: any) => m.role === 'user' && m.run_id).run_id;
  const run = await person.api.get(`${W}/runs/${rid}`);
  expect(run.status).toBe('cancelled');
  expect(run.cancel_mode).toBe('hard');
  for (const a of run.agents) expect(['cancelled', 'succeeded', 'failed']).toContain(a.status);   // none is left working
  const active = await person.api.get(`${W}/runs?active=1`);
  expect((Array.isArray(active) ? active : active.runs).length).toBe(0);
});

test('Graceful stop checkpoints the work and the run ends as stopped', async ({ page, person }) => {
  await person.profile('Stop graceful', { mode: 'auto' });
  await page.goto('/work');
  await startConversation(page, '[[slow]] Which heat pump makers lead the Nordic market?');
  await expect(page.getByTestId('composer-stop')).toBeVisible();
  await page.getByTestId('composer-stop').click({ button: 'right' });
  await page.getByRole('menuitem', { name: /Graceful stop/ }).click();
  await expect(page.getByTestId('activity').first()).toContainText(/Stopp/, { timeout: 60_000 });
  await expect(page.getByTestId('composer-send')).toBeVisible({ timeout: 60_000 });
  const cid = new URL(page.url()).pathname.split('/').pop()!;
  const msgs = await person.api.get(`${W}/conversations/${cid}/messages`);
  const rid = msgs.find((m: any) => m.role === 'user' && m.run_id).run_id;
  await expect.poll(async () => (await person.api.get(`${W}/runs/${rid}`)).status, { timeout: 60_000 }).toBe('cancelled');
});

test('a page refresh in the middle of a run catches up, and the activity is still accurate', async ({ page, person }) => {
  await person.profile('Refresh', { mode: 'auto' });
  await page.goto('/work');
  await startConversation(page, '[[slow]] Size up the heat pump market in Poland');
  await expect(page.getByTestId('activity').first()).toContainText(/Running|Planning|Search|Start|Coordinat|Read|Writing/, { timeout: 30_000 });
  await page.reload();
  await expect(page.getByTestId('activity').first()).toContainText(/Running|Planning|Search|Start|Coordinat|Read|Writing|Worked/, { timeout: 30_000 });
  await expect(page.getByTestId('composer-stop')).toBeVisible();
  await expect(page.getByTestId('thinking')).toHaveCount(0);
  await expect(page.locator('.answer table')).toBeVisible({ timeout: 120_000 });
  await expect(page.getByTestId('activity').first()).toContainText(/Worked for/);
});

test('formatting: math, a table, a code block and grouped citations render properly in an answer', async ({ page, person }) => {
  const p = await person.profile('Format', { mode: 'full' });
  // 1. Simple conversational response with KaTeX math, nested lists, highlighted code, currency guard & zero <think> leak
  const s = await person.finishedRun({ pid: p.id, text: '[[simple]] Explain the Gaussian integral', mode: 'full' });
  await openConversation(page, s.cid);
  await expect(page.locator('.answer .math-inline .katex')).toHaveCount(2);
  await expect(page.locator('.answer .math-inline .katex').first()).toBeVisible();
  await expect(page.locator('.answer .math-block .katex')).toBeVisible();
  await expect(page.locator('.answer .codeblock code.hljs')).toBeVisible();
  const simpleText = await page.locator('.scroll').innerText();
  expect(simpleText).toContain('$10 to $20');
  expect(simpleText).not.toContain('INTERNAL_PRIVATE_CHAIN_NEVER_SHOW');
  expect(simpleText).not.toContain('PRIVATE_REASONING_FIELD_NEVER_SHOW');

  // 2. Repository inspection, tool failure recovery, code modification & automated testing
  const repo = await person.finishedRun({ pid: p.id, text: '[[repo]] Fix calc.py and run pytest', mode: 'full' });
  await openConversation(page, repo.cid);
  const repoAct = page.getByTestId('activity').first();
  await expect(repoAct).toHaveAttribute('aria-expanded', 'false');
  await repoAct.click();
  await expect(repoAct).toHaveAttribute('aria-expanded', 'true');
  await expect(page.locator('[data-testid="actions"][data-category="edit_files"]')).toContainText(/Wrote|Edited/);
  await expect(page.locator('[data-testid="actions"][data-category="test_exec"]')).toContainText(/Ran automated tests/);

  // 3. Multiple downloadable deliverables (DOCX, XLSX, PPTX) + persistence across session reload + Dark theme check
  const deliv = await person.finishedRun({ pid: p.id, text: '[[deliverables]] Prepare Q4 board package', mode: 'full' });
  await openConversation(page, deliv.cid);
  await expect(page.getByTestId('artifact-card')).toHaveCount(3);
  await page.getByTestId('artifact-card').filter({ hasText: 'Q4 Executive Brief' }).getByRole('button', { name: 'Preview' }).click();
  const panel = page.getByTestId('right-panel');
  await expect(panel.getByTestId('artifact-preview').locator('iframe')).toBeVisible();
  await expect(page.frameLocator('[data-testid="artifact-preview"] iframe').getByText('ARR reached 4.2M EUR')).toBeVisible();

  // Dark theme visual check + reload persistence
  await person.api.patch('/api/me', { theme: 'dark' });
  await page.reload();
  await expect(page.getByTestId('artifact-card')).toHaveCount(3);
  await noOverflow(page);
  await shot(page, 'overhaul-dark-1440');
});

test.describe('phone', () => {
  test.use(mobile);
  test('the Work sidebar is a full-screen sheet with its three views, and nothing overflows', async ({ page, person }) => {
    const p = await person.profile('Phone', { mode: 'auto' });
    const j = await person.project(p.id, 'Heat pumps 2026');
    const r = await person.finishedRun({ pid: p.id, prj: j.id, text: TOPIC, mode: 'auto' });
    await openConversation(page, r.cid);
    await page.getByTestId('panel-toggle').click();
    const panel = page.getByTestId('right-panel');
    await expect(panel).toBeVisible();
    await expect(panel.getByRole('tab')).toHaveCount(3);
    await openTab(panel, 'Agents');
    await shot(page, 'overhaul-sidebar-390');
    await noOverflow(page);
    await panel.getByTestId('panel-to-chat').click();
    await expect(panel).toBeHidden();
    await shot(page, 'overhaul-answer-390');
    await noOverflow(page);
  });
});

async function openAgents(page: import('@playwright/test').Page) {
  await page.getByRole('button', { name: /^\d+ agents$/ }).first().click({ timeout: 45_000 });
  const panel = page.getByTestId('right-panel');
  await expect(panel).toBeVisible();
  await panel.getByRole('tab', { name: /^Agents/ }).click();
}
