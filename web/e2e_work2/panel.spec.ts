// The panel beside a conversation, on a run the real backend finished in Automatic mode (its researchers searched, read
// and browsed; the lead wrote files, ran a command and published a chart and a report): open and close (remembered), resize
// by dragging and by keyboard (remembered), and every tab: agents (with reasoning), files (viewer, upload, download, delete),
// terminal (the agents' command and a real exec stream of our own), browser, artifacts (sandboxed preview, download) and
// sources with findings.
import path from 'node:path';
import os from 'node:os';
import { mkdtempSync, writeFileSync } from 'node:fs';
import { expect, mobile, openConversation, openTab, test, TOPIC, type Person } from './support';

async function finished(person: Person, mode: 'auto' | 'ask' = 'auto') {
  const p = await person.profile('Market research', { mode: 'auto' });
  const j = await person.project(p.id, 'Heat pumps 2026');
  return person.finishedRun({ pid: p.id, prj: j.id, text: TOPIC, mode });
}

test('open, close and resize the panel; both are remembered', async ({ page, person }) => {
  const r = await finished(person);
  await openConversation(page, r.cid);
  const toggle = page.getByTestId('panel-toggle');
  const panel = page.getByTestId('right-panel');
  if (await panel.isVisible()) { await toggle.click(); await expect(panel).toBeHidden(); }
  await toggle.click();
  await expect(panel).toBeVisible();
  await expect(toggle).toHaveAttribute('aria-pressed', 'true');

  const grip = page.getByTestId('panel-grip');
  const before = (await panel.boundingBox())!.width;
  const g = (await grip.boundingBox())!;
  await page.mouse.move(g.x + g.width / 2, g.y + 200);
  await page.mouse.down();
  await page.mouse.move(g.x - 120, g.y + 200, { steps: 6 });
  await page.mouse.up();
  const wider = (await panel.boundingBox())!.width;
  expect(wider).toBeGreaterThan(before + 100);
  await grip.focus();
  await grip.press('ArrowRight');
  await expect.poll(async () => (await panel.boundingBox())!.width).toBeLessThan(wider);
  const kept = Math.round((await panel.boundingBox())!.width);

  await page.reload();
  await expect(page.locator('.answer table')).toBeVisible();
  await expect(panel).toBeVisible();
  expect(Math.round((await panel.boundingBox())!.width)).toBe(kept);
  await panel.getByRole('button', { name: 'Close the panel' }).click();
  await expect(panel).toBeHidden();
  await page.reload();
  await expect(page.locator('.answer table')).toBeVisible();
  await expect(panel).toBeHidden();
});

test('agents, files, terminal, browser, artifacts and sources tabs', async ({ page, person }) => {
  const r = await finished(person);
  await openConversation(page, r.cid);
  const panel = page.getByTestId('right-panel');
  if (!(await panel.isVisible())) await page.getByTestId('panel-toggle').click();

  // agents: the run's real tree; a finished researcher's result, model and steps, and the reasoning behind a step
  await openTab(panel, 'Agents');
  await expect(panel.getByRole('treeitem')).toHaveCount(4);
  await panel.getByRole('button', { name: /Research: competitors/ }).click();
  const detail = page.getByTestId('agent-detail');
  await expect(detail).toContainText('The five largest makers hold 47 to 58 percent');
  await expect(detail).toContainText('qwen3.6-35b-a3b');
  await expect(detail.getByTestId('thinking').first()).toBeVisible();
  await expect(detail.getByTestId('thinking').first()).toContainText('work it out');

  // files: the tree, a CSV as a table, Markdown rendered, HTML source and sandboxed preview, upload, download, delete
  await openTab(panel, 'Files');
  await panel.getByRole('button', { name: 'data', exact: true }).click();
  await panel.getByRole('button', { name: /market\.csv/ }).click();
  await expect(panel.getByRole('columnheader', { name: 'segment' })).toBeVisible();
  await expect(panel.getByRole('cell', { name: 'Residential' })).toBeVisible();
  const dl = panel.getByRole('link', { name: /Download market\.csv/ });
  await expect(dl).toHaveAttribute('href', /\/workspace\/file\?path=data%2Fmarket\.csv$/);
  const [csv] = await Promise.all([page.waitForEvent('download'), dl.click()]);
  expect(csv.suggestedFilename()).toBe('market.csv');
  await panel.getByTestId('panel-back').click();
  await expect(panel.getByRole('tree', { name: 'Workspace files' })).toBeVisible();
  await expect(panel.getByRole('button', { name: /market\.csv/ })).toBeVisible();
  // Back to the list and into Files again: the folder that was left open still shows its files
  await panel.getByTestId('panel-back').click();
  await expect(panel.getByTestId('panel-back')).toHaveCount(0);
  await openTab(panel, 'Files');
  await expect(panel.getByRole('button', { name: /market\.csv/ })).toBeVisible();
  await panel.getByRole('button', { name: /README\.md/ }).click();
  await expect(panel.getByRole('heading', { name: 'Heat pump market 2026' })).toBeVisible();
  await panel.getByTestId('panel-back').click();
  await expect(panel.getByRole('tree', { name: 'Workspace files' })).toBeVisible();
  await expect(panel.getByRole('button', { name: /README\.md/ })).toBeVisible();
  await panel.getByRole('button', { name: /chart\.html/ }).click();
  await expect(panel.getByRole('region', { name: 'Contents of chart.html' })).toContainText('<!doctype html>');
  await panel.getByRole('button', { name: 'Preview', exact: true }).click();
  await expect(panel.locator('iframe[title="Preview of chart.html"]')).toHaveAttribute('sandbox', '');
  await expect(page.frameLocator('iframe[title="Preview of chart.html"]').getByRole('heading', { name: /market by segment/ })).toBeVisible();
  await panel.getByTestId('panel-back').click();
  await expect(panel.getByRole('tree', { name: 'Workspace files' })).toBeVisible();
  await expect(panel.getByRole('button', { name: /chart\.html/ })).toBeVisible();

  const dir = mkdtempSync(path.join(os.tmpdir(), 'w2-'));
  const file = path.join(dir, 'upload-check.txt'); writeFileSync(file, 'uploaded from the browser test\n');
  // the last folder opened is the upload target, and the panel says so
  await expect(panel.getByText('Uploads go to data/')).toBeVisible();
  await panel.getByLabel('Files to upload').setInputFiles(file);
  const row = panel.getByRole('button', { name: /upload-check\.txt/ });
  await expect(row).toBeVisible();
  await row.click();
  await expect(panel.getByRole('region', { name: 'Contents of data/upload-check.txt' })).toContainText('uploaded from the browser test');
  await panel.getByRole('button', { name: 'Delete upload-check.txt' }).click();
  await page.getByRole('dialog', { name: 'Delete this file?' }).getByRole('button', { name: 'Delete file' }).click();
  await expect(panel.getByRole('button', { name: /upload-check\.txt/ })).toHaveCount(0);

  // terminal: the lead's command with its saved output, and commands of our own streamed from the execution host
  await openTab(panel, 'Terminal');
  await expect(panel.getByText('This is not an interactive terminal', { exact: false })).toBeVisible();
  const agentCmd = panel.getByTestId('exec').filter({ hasText: 'python3 chart.py' });
  await expect(agentCmd.locator('.who')).toHaveText('Orchestrator');
  if ((await agentCmd.locator('button.hd').getAttribute('aria-expanded')) !== 'true') await agentCmd.locator('button.hd').click();
  await expect(agentCmd.locator('pre.term')).toContainText('python ran chart.py');
  const cmd = panel.getByLabel('Command to run in the workspace');
  await cmd.fill('ls');
  await cmd.press('Enter');
  const mine = panel.getByTestId('exec').filter({ has: page.locator('.who', { hasText: /^You$/ }) });
  await expect(mine.last().locator('pre.term')).toContainText('README.md');
  await expect(mine.last().locator('pre.term')).toContainText('notes/');
  await expect(panel.getByText('Exit code 0').last()).toBeVisible();
  await cmd.fill('nonexistent-tool --flag');
  await panel.getByRole('button', { name: 'Run', exact: true }).click();
  await expect(panel.getByText('Exit code 127').last()).toBeVisible();
  await expect(mine.last().locator('pre.term')).toContainText('nonexistent-tool: not found');

  // browser: the researcher's session, its screenshot and what it did there
  await openTab(panel, 'Browser');
  await expect(panel.getByText('gamma-policy.eu/briefs/heat-pump-subsidies', { exact: false }).first()).toBeVisible();
  await expect(panel.getByText('The agent has closed this browser', { exact: false })).toBeVisible();
  await expect(panel.getByText(/^Clicked /)).toBeVisible();
  const img = panel.locator('.shot img');
  await expect.poll(() => img.evaluate((i: HTMLImageElement) => i.complete ? i.naturalWidth : 0)).toBeGreaterThan(100);

  // artifacts: list, a sandboxed chart preview, a rendered report, download
  await openTab(panel, 'Artifacts');
  await panel.getByRole('button', { name: /Market by segment, 2026/ }).click();
  const frame = panel.locator('iframe[title^="Preview of"]');
  await expect(frame).toHaveAttribute('sandbox', '');
  await expect(page.frameLocator('iframe[title^="Preview of"]').getByRole('heading', { name: /market by segment, 2026/ })).toBeVisible();
  await panel.getByTestId('panel-back').click();
  await expect(panel.locator('ul.list')).toBeVisible();
  await expect(panel.getByRole('button', { name: /Market by segment, 2026/ })).toBeVisible();
  await panel.getByRole('button', { name: /European heat pumps 2026/ }).click();
  await expect(panel.getByTestId('artifact-preview').getByRole('heading', { name: 'Method' })).toBeVisible();
  const adl = panel.getByRole('link', { name: /Download European heat pumps 2026/ });
  await expect(adl).toHaveAttribute('href', /\/artifacts\/[^/]+\/content$/);
  const [rep] = await Promise.all([page.waitForEvent('download'), adl.click()]);
  expect(rep.suggestedFilename()).toBe('European heat pumps 2026.md');

  // sources: numbered with address and date, and the project's findings by status
  await openTab(panel, 'Sources');
  await expect(panel.locator('ol[aria-label="Sources"] > li')).toHaveCount(4);
  await expect(panel.getByText(/retrieved /).first()).toBeVisible();
  await expect(panel.getByText('Browser page', { exact: false })).toBeVisible();
  for (const h of ['Verified', 'Conflicting', 'Assumptions', 'Open questions']) await expect(panel.getByRole('heading', { name: h })).toBeVisible();
});

test('the list shows its sections in order; a full view opens from its section and Back returns with the focus on it', async ({ page, person }) => {
  // in Ask mode the researcher reads the subsidy page instead of browsing it: this run has no browser session
  const r = await finished(person, 'ask');
  await openConversation(page, r.cid);
  const panel = page.getByTestId('right-panel');
  if (!(await panel.isVisible())) await page.getByTestId('panel-toggle').click();
  // Browser has nothing to show here, so it is not listed; Files and Terminal always are
  await expect(panel.locator('section[data-section="browser"]')).toHaveCount(0);
  await expect(panel.locator('section[data-section="files"]')).toBeVisible();
  await expect(panel.locator('section[data-section="terminal"]')).toBeVisible();
  const order = await panel.locator('section[data-section]').evaluateAll((els) => els.map((e) => e.getAttribute('data-section')));
  expect(order).toEqual(['agents', 'artifacts', 'files', 'terminal', 'sources'].filter((s) => order.includes(s)));
  // a heading opens its full view; Back returns to the list, and the focus is on that heading's button
  await panel.getByRole('heading', { name: 'Files', exact: true, level: 2 }).getByRole('button', { name: 'Files', exact: true }).click();
  await expect(panel.getByRole('heading', { name: 'Files', exact: true, level: 2 })).toBeVisible();
  await expect(panel.getByTestId('panel-back')).toBeVisible();
  await panel.getByTestId('panel-back').click();
  await expect(panel.locator('section[data-section="files"]')).toBeVisible();
  await expect(panel.getByRole('heading', { name: 'Files', exact: true, level: 2 }).getByRole('button', { name: 'Files', exact: true })).toBeFocused();
});

test('an old saved view does not reopen: the panel opens on its list', async ({ page, person }) => {
  const r = await finished(person);
  await openConversation(page, r.cid);
  const panel = page.getByTestId('right-panel');
  if (!(await panel.isVisible())) await page.getByTestId('panel-toggle').click();
  // the panel has saved its key by now; put in the `tab` a version before this one stored
  await page.evaluate(() => {
    for (const k of Object.keys(localStorage)) if (k.startsWith('sem.work2.panel.')) {
      localStorage.setItem(k, JSON.stringify({ ...JSON.parse(localStorage.getItem(k) ?? '{}'), open: true, tab: 'terminal' }));
    }
  });
  await page.reload();
  await expect(page.locator('.answer table')).toBeVisible();
  await expect(panel).toBeVisible();
  await expect(panel.getByTestId('panel-back')).toHaveCount(0);
  await expect(panel.locator('section[data-section="files"]')).toBeVisible();
  await expect(panel.getByText('This is not an interactive terminal', { exact: false })).toHaveCount(0);
});

test('a citation opens Sources at its source; a row of the Sources section opens its own source', async ({ page, person }) => {
  const r = await finished(person);
  await openConversation(page, r.cid);
  const panel = page.getByTestId('right-panel');
  if (!(await panel.isVisible())) await page.getByTestId('panel-toggle').click();
  const cite = page.locator('.answer a.cite').first();
  const n = (await cite.textContent())?.trim();
  await cite.click();
  await expect(panel.getByRole('heading', { name: 'Sources', exact: true, level: 2 })).toBeVisible();
  await expect(panel.locator(`ol[aria-label="Sources"] > li.on[data-n="${n}"]`)).toBeVisible();
  await panel.getByTestId('panel-back').click();
  const row = panel.locator('section[data-section="sources"] button.row').nth(1);
  const other = (await row.getAttribute('data-row'))!.split(':')[1];
  await row.click();
  await expect(panel.locator(`ol[aria-label="Sources"] > li.on[data-n="${other}"]`)).toBeVisible();
});

test.describe('phone', () => {
  test.use(mobile);
  test('on a phone the sidebar is a sheet: Back to chat closes it, Escape closes it, and there is no second close button', async ({ page, person }) => {
    const r = await finished(person);
    await openConversation(page, r.cid);
    const panel = page.getByTestId('right-panel');
    if (await panel.isVisible()) await page.getByTestId('panel-to-chat').click();
    await page.getByTestId('panel-toggle').click();
    await expect(panel).toBeVisible();
    await expect(panel.getByRole('button', { name: 'Close the panel' })).toBeHidden();
    await panel.getByTestId('panel-to-chat').click();
    await expect(panel).toBeHidden();
    await page.getByTestId('panel-toggle').click();
    await expect(panel).toBeVisible();
    // it covers the page, so it has the focus while it is open, and the button that opened it has it again afterwards
    await expect(panel.getByTestId('panel-to-chat')).toBeFocused();
    await page.keyboard.press('Escape');
    await expect(panel).toBeHidden();
    await expect(page.getByTestId('panel-toggle')).toBeFocused();
  });
});
