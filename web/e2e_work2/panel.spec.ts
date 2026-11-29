// The panel beside a conversation, on the finished canned conversation: open and close (remembered), resize by dragging and
// by keyboard (remembered), and every tab: agents, files (viewer, upload, download, delete), terminal, artifacts, sources.
import { expect, test } from '@playwright/test';
import { openFinished, reset, shot, openTab } from './support';
import path from 'node:path';
import { writeFileSync, mkdtempSync } from 'node:fs';
import os from 'node:os';

test.beforeEach(async ({ request }) => { await reset(request); });

test('open, close and resize the panel; both are remembered', async ({ page }) => {
  await openFinished(page);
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
  await expect(panel).toBeVisible();
  expect(Math.round((await panel.boundingBox())!.width)).toBe(kept);
  await page.getByRole('button', { name: 'Close the panel' }).first().click();
  await expect(panel).toBeHidden();
  await page.reload();
  await expect(page.getByRole('table')).toBeVisible();
  await expect(panel).toBeHidden();
});

test('agents, files, terminal, artifacts and sources tabs', async ({ page }) => {
  await openFinished(page);
  const panel = page.getByTestId('right-panel');
  if (!(await panel.isVisible())) await page.getByTestId('panel-toggle').click();

  // agents: the run's real tree, and a finished agent's result
  await openTab(panel, 'Agents');
  await expect(panel.getByRole('treeitem')).toHaveCount(4);
  await panel.getByRole('treeitem').nth(2).click();
  await expect(panel.getByTestId('agent-detail')).toContainText('ROT deduction at invoice');
  await expect(panel.getByTestId('agent-detail')).toContainText('Qwen3 30B A3B Instruct');

  // files: tree, CSV as a table, Markdown rendered, upload, download, delete with confirm
  await openTab(panel, 'Files');
  await panel.getByRole('button', { name: 'data', exact: true }).click();
  await panel.getByRole('button', { name: /subsidies\.csv/ }).click();
  await expect(panel.getByRole('columnheader', { name: 'max_eur' })).toBeVisible();
  await expect(panel.getByRole('link', { name: /Download subsidies\.csv/ })).toHaveAttribute('href', /download=1/);
  await panel.getByRole('button', { name: 'Back to the files' }).click();
  await panel.getByRole('button', { name: /README\.md/ }).click();
  await expect(panel.getByRole('heading', { name: 'Heat pump market 2026' })).toBeVisible();
  await panel.getByRole('button', { name: 'Back to the files' }).click();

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

  // terminal: the agent's commands, and a command of our own with streamed output (not a PTY, and it says so)
  await openTab(panel, 'Terminal');
  await expect(panel.getByText('This is not an interactive terminal', { exact: false })).toBeVisible();
  await expect(panel.getByText('python3 chart.py', { exact: false }).first()).toBeVisible();
  const cmd = panel.getByLabel('Command to run in the workspace');
  await cmd.fill('ls');
  await cmd.press('Enter');
  await expect(panel.locator('pre.term').last()).toContainText('README.md');
  await expect(panel.getByText('Exit code 0').last()).toBeVisible();
  await cmd.fill('nonexistent-tool --flag');
  await panel.getByRole('button', { name: 'Run', exact: true }).click();
  await expect(panel.getByText('Exit code 127').last()).toBeVisible();

  // artifacts: list, a sandboxed chart preview, a rendered report, download
  await openTab(panel, 'Artifacts');
  await panel.getByRole('button', { name: /Maximum support per household/ }).click();
  const frame = panel.locator('iframe[title^="Preview of"]');
  await expect(frame).toHaveAttribute('sandbox', '');
  await expect(page.frameLocator('iframe[title^="Preview of"]').getByRole('heading', { name: /Maximum support per household/ })).toBeVisible();
  await shot(page, 'panel-artifact-1440-light');
  await panel.getByRole('button', { name: 'Back to the artifacts' }).click();
  await panel.getByRole('button', { name: /Nordic heat pump support 2026/ }).click();
  await expect(panel.getByTestId('artifact-preview').getByRole('heading', { name: 'Method' })).toBeVisible();
  await expect(panel.getByRole('link', { name: /Download Nordic heat pump support 2026/ })).toHaveAttribute('href', /download=1/);

  // sources: numbered with address and date, and the project's findings by status
  await openTab(panel, 'Sources');
  await expect(panel.locator('ol[aria-label="Sources"] > li')).toHaveCount(6);
  await expect(panel.getByText(/retrieved /).first()).toBeVisible();
  for (const h of ['Verified', 'Conflicting', 'Assumptions', 'Open questions']) await expect(panel.getByRole('heading', { name: h })).toBeVisible();
  await shot(page, 'panel-sources-1440-light');
});

test('tabs with nothing to show stay reachable under More', async ({ page }) => {
  await openFinished(page);
  const panel = page.getByTestId('right-panel');
  if (!(await panel.isVisible())) await page.getByTestId('panel-toggle').click();
  await panel.getByRole('button', { name: 'More' }).click();
  await page.getByRole('menuitem', { name: 'Browser' }).click();
  await expect(panel.getByRole('tab', { name: 'Browser' })).toHaveAttribute('aria-selected', 'true');
  await expect(panel.getByText('When an agent opens a web page', { exact: false })).toBeVisible();
});
