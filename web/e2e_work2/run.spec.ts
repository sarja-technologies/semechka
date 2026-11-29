// A whole run through the real web app against the Work test double: send, the activity line and agent tree, focusing an
// agent, approving and denying, the browser session, the final answer with citations and its sources; then steering a
// running lead (message, queue), pause and resume, and stop.
import { expect, test } from '@playwright/test';
import { chooseMode, reset, shot } from './support';

test.beforeEach(async ({ request }) => { await reset(request); });

test('send in Ask mode: tree, focus, approve one and deny one, browser, answer with citations, sources', async ({ page }) => {
  await page.goto('/work');
  await expect(page.getByRole('heading', { name: 'New conversation' })).toBeVisible();
  await expect(page.getByTestId('model-chip')).toContainText('gpt-oss-120b'); // the profile's lead model
  await chooseMode(page, 'Ask');
  await expect(page.getByTestId('mode-chip')).toContainText('Ask');
  const box = page.getByLabel('Message', { exact: true });
  await box.fill('What are the 2026 heat pump subsidies in Finland, Sweden and Norway?');
  await box.press('Enter');
  await page.waitForURL(/\/work\/c\//);

  // the user message, then the run: one activity line; the panel opens on the agents once the lead starts helpers
  await expect(page.locator('.you .bubble').first()).toContainText('2026 heat pump subsidies');
  const activity = page.getByTestId('activity').first();
  await expect(activity).toBeVisible();
  const panel = page.getByTestId('right-panel');
  await expect(panel).toBeVisible();
  await expect(panel.getByRole('tree')).toBeVisible();
  await expect(panel.getByRole('treeitem')).toHaveCount(4);

  // the first approval: a researcher wants to write a file
  const write = page.locator('.ask', { hasText: 'notes/norway.md' }).first();
  await expect(write).toBeVisible({ timeout: 20_000 });
  await shot(page, 'run-approval-1440-light');

  // focus a researcher: its details and live words
  await panel.getByRole('treeitem').nth(3).click();
  await expect(panel.getByTestId('agent-detail')).toContainText('Researcher');
  await expect(panel.getByTestId('agent-detail')).toContainText('Enova');

  await write.getByRole('button', { name: 'Approve' }).click();
  await expect(page.getByText('Approved', { exact: false }).first()).toBeVisible();

  // the second approval: the lead wants to run a command; deny it with a note
  const exec = page.locator('.ask', { hasText: 'python3 chart.py' }).first();
  await expect(exec).toBeVisible({ timeout: 20_000 });
  await exec.getByRole('button', { name: 'Add a note' }).click();
  await exec.getByRole('textbox').fill('No chart this time');
  await exec.getByRole('button', { name: 'Deny' }).click();
  await expect(page.getByText('The lead writes the report without the chart.')).toBeVisible({ timeout: 15_000 });

  // the answer: a table and citations; the run folds to one line
  await expect(page.locator('.answer table')).toBeVisible({ timeout: 20_000 });
  await expect(activity).toContainText(/Worked for/);
  await expect(page.locator('.answer a.cite').first()).toBeVisible();

  // a citation opens Sources at that source
  await page.locator('.answer a.cite', { hasText: '3' }).first().click();
  await expect(panel.getByRole('tab', { name: 'Sources' })).toHaveAttribute('aria-selected', 'true');
  await expect(panel.locator('li.on[data-n="3"]')).toContainText('ROT');
  await expect(panel.locator('ol[aria-label="Sources"] > li')).toHaveCount(6);

  // the browser session of the Swedish researcher
  await panel.getByRole('tab', { name: 'Browser' }).click();
  await expect(panel.getByText('skatteverket.se', { exact: false }).first()).toBeVisible();
  await expect(panel.getByText(/^Clicked /)).toBeVisible();

  // artifacts arrived
  await panel.getByRole('tab', { name: 'Artifacts' }).click();
  await expect(panel.getByRole('button', { name: /Nordic heat pump support 2026/ })).toBeVisible();
  await shot(page, 'run-done-1440-light');
});

test('steer a running lead: send now, queue, pause and resume, then stop', async ({ page }) => {
  await page.goto('/work');
  const box = page.getByLabel('Message', { exact: true });
  await box.fill('Compare installer capacity in the Nordics');
  await page.getByRole('button', { name: 'Send' }).click();
  await page.waitForURL(/\/work\/c\//);
  const lead = page.getByLabel('Message to the lead agent');
  await expect(lead).toBeVisible();
  await expect(page.getByRole('button', { name: 'Stop the run' })).toBeVisible();

  // a message to the running lead (Send now is the default delivery)
  await expect(page.getByTestId('delivery')).toHaveText(/Send now/);
  await lead.fill('Include Denmark as a fourth column');
  await lead.press('Enter');
  await expect(page.getByText('You, while it worked')).toBeVisible();
  await expect(page.getByText('The lead read your message')).toBeVisible();

  // queue: starts as a new run when this one ends
  await page.getByTestId('delivery').click();
  await page.getByRole('menuitemradio', { name: /^Queue/ }).click();
  await expect(page.getByTestId('delivery')).toHaveText(/Queue/);
  await lead.fill('Then write a short summary in Finnish');
  await lead.press('Enter');
  await expect(page.getByText('Queued: starts when the current run ends')).toBeVisible();

  // pause and resume
  await page.getByRole('button', { name: 'Pause' }).click();
  await expect(page.getByTestId('activity').first()).toContainText('Paused');
  await page.getByRole('button', { name: 'Resume' }).click();
  await expect(page.getByTestId('activity').first()).toContainText(/Working/);

  // stop: the run ends as stopped; the queued message then starts its own run
  await page.getByRole('button', { name: 'Stop the run' }).click();
  await expect(page.getByTestId('activity').first()).toContainText('Stopped');
  await expect(page.getByTestId('activity')).toHaveCount(2, { timeout: 15_000 });
  await page.getByRole('button', { name: 'Stop the run' }).click();
  await expect(page.getByTestId('activity').nth(1)).toContainText('Stopped');
});

test('Esc leaves the composer without stopping the run; Shift+Enter makes a new line', async ({ page }) => {
  await page.goto('/work');
  const box = page.getByLabel('Message', { exact: true });
  await box.fill('line one');
  await box.press('Shift+Enter');
  await box.pressSequentially('line two');
  await expect(box).toHaveValue('line one\nline two');
  await box.press('Enter');
  await page.waitForURL(/\/work\/c\//);
  const lead = page.getByLabel('Message to the lead agent');
  await lead.focus();
  await lead.press('Escape');
  await expect(lead).not.toBeFocused();
  await expect(page.getByRole('button', { name: 'Stop the run' })).toBeVisible();
});

test('Full Workspace Access asks for confirmation and the chip then says so', async ({ page }) => {
  await page.goto('/work');
  await page.getByTestId('mode-chip').click();
  await page.getByRole('radio', { name: /^Full Workspace Access/ }).click();
  await expect(page.getByRole('dialog', { name: 'Allow full workspace access?' })).toBeVisible();
  await page.getByRole('button', { name: 'Allow full access' }).click();
  // the profile allows Automatic at most: the chip shows the mode runs really get and why
  await expect(page.getByTestId('mode-chip')).toContainText('Automatic');
  await expect(page.getByTestId('mode-chip')).toHaveAttribute('title', /limited by the profile/);
});

test('model chip opens the role picker with measured capabilities', async ({ page }) => {
  await page.goto('/work');
  await page.getByTestId('model-chip').click();
  const pop = page.getByRole('dialog', { name: 'Models' });
  await expect(pop.getByLabel('Lead')).toBeVisible();
  await expect(pop.getByText('Calls tools natively')).toBeVisible();
  await pop.getByLabel('Lead').selectOption('qwen3-vl-32b-instruct');
  await expect(page.getByTestId('model-chip')).toContainText('Qwen3-VL 32B Instruct');
  await expect(pop.getByText('Calls tools through JSON, not natively')).toBeVisible();
  // a model the server marks not ready for Work cannot be chosen
  await expect(pop.getByLabel('Lead').locator('option', { hasText: 'Gemma 3 27B' })).toBeDisabled();
});
