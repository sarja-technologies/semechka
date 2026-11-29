// Profile and project settings: plain forms saved together, then knowledge, memory review (accept, edit, delete),
// decisions and archiving, each acting at once. Also the sidebar: profile switcher, new project, rename and delete.
import { expect, test } from '@playwright/test';
import { reset, shot } from './support';

test.beforeEach(async ({ request }) => { await reset(request); });

test('profile settings: save the form, knowledge note, memory accept, edit and delete', async ({ page }) => {
  await page.goto('/work');
  await page.getByTestId('profile-switcher').click();
  await page.getByRole('menuitem', { name: 'Profile settings' }).click();
  await expect(page.getByRole('heading', { name: 'Northwind research', level: 1 })).toBeVisible();
  const save = page.getByRole('button', { name: 'Save changes' });
  await expect(save).toHaveCount(0); // the save bar appears only once something changed
  await page.getByLabel('Instructions').fill('Answer in plain English. Cite every claim with its source.');
  await page.getByLabel('Depth').selectOption('deep');
  await expect(save).toBeEnabled();
  await save.click();
  await expect(page.getByText('Profile saved')).toBeVisible();
  await page.reload();
  await expect(page.getByLabel('Instructions')).toHaveValue('Answer in plain English. Cite every claim with its source.');
  await expect(page.getByLabel('Depth')).toHaveValue('deep');

  // knowledge: a note
  await page.getByRole('button', { name: 'Add a note' }).click();
  const dlg = page.getByRole('dialog', { name: 'Add a note' });
  await dlg.getByLabel('Title').fill('Price policy');
  await dlg.getByLabel('Text').fill('List prices include installation.');
  await dlg.getByRole('button', { name: 'Add note' }).click();
  await expect(page.locator('#knowledge').getByText('Price policy')).toBeVisible();

  // memory review
  const memory = page.locator('#memory');
  const proposed = memory.locator('[data-testid="memory"][data-status="proposed"]');
  await expect(proposed).toHaveCount(2);
  await proposed.filter({ hasText: 'Skatteverket' }).getByRole('button', { name: 'Accept' }).click();
  await expect(memory.locator('[data-status="active"]', { hasText: 'Skatteverket' })).toBeVisible();
  await expect(proposed).toHaveCount(1);
  const tables = memory.locator('[data-testid="memory"]', { hasText: 'Prefers tables' });
  await tables.getByRole('button', { name: 'Edit this memory' }).click();
  await memory.getByLabel('Memory text').fill('Prefers tables for comparisons of more than two items.');
  await memory.getByRole('button', { name: 'Save', exact: true }).click();
  await expect(memory.getByText('Prefers tables for comparisons of more than two items.')).toBeVisible();
  await memory.locator('[data-testid="memory"]', { hasText: 'ground-source' }).getByRole('button', { name: 'Delete this memory' }).click();
  await page.getByRole('dialog', { name: 'Delete this memory?' }).getByRole('button', { name: 'Delete memory' }).click();
  await expect(memory.getByText('ground-source')).toHaveCount(0);
  await page.evaluate(() => scrollTo(0, 0));
  await shot(page, 'profile-settings-1440-light');
});

test('project settings: brief, permission mode, decisions, findings, history; archive', async ({ page }) => {
  await page.goto('/work/p/wpj_heat');
  await expect(page.getByRole('heading', { name: 'Heat pump market 2026', level: 1 })).toBeVisible();
  await page.getByLabel('Objectives').fill('Rank the three markets, with evidence.');
  await page.getByRole('radio', { name: /^Ask/ }).check();
  await page.getByRole('button', { name: 'Save changes' }).click();
  await expect(page.getByText('Project saved')).toBeVisible();
  await page.reload();
  await expect(page.getByLabel('Objectives')).toHaveValue('Rank the three markets, with evidence.');
  await expect(page.getByRole('radio', { name: /^Ask/ })).toBeChecked();
  // Full is more than the profile (Automatic) allows
  await expect(page.getByRole('radio', { name: /^Full Workspace Access/ })).toBeDisabled();

  await page.getByRole('button', { name: 'Record a decision' }).click();
  const dlg = page.getByRole('dialog', { name: 'Record a decision' });
  await dlg.getByLabel('Title').fill('Report format');
  await dlg.getByLabel('Decision').fill('One page per country.');
  await dlg.getByRole('button', { name: 'Record decision' }).click();
  await expect(page.locator('#decisions').getByText('Report format', { exact: true })).toBeVisible();
  await page.getByLabel('Status of Currency').selectOption('active');
  await expect(page.getByLabel('Status of Currency')).toHaveValue('active');

  for (const h of ['Verified', 'Conflicting', 'Assumptions', 'Open questions']) await expect(page.locator('#findings').getByRole('heading', { name: h })).toBeVisible();
  await expect(page.locator('#history').getByRole('link', { name: /Compare heat pump subsidies/ })).toBeVisible();
  await expect(page.locator('#knowledge').getByText('Not indexed')).toBeVisible();
  await page.evaluate(() => scrollTo(0, 0));
  await shot(page, 'project-settings-1440-light');

  await page.getByRole('button', { name: 'Archive project…' }).click();
  await page.getByRole('dialog', { name: 'Archive this project?' }).getByRole('button', { name: 'Archive project' }).click();
  await page.waitForURL(/\/work(\?|$)/);
  await expect(page.getByRole('button', { name: 'Heat pump market 2026', exact: true })).toHaveCount(0);
});

test('sidebar: switch profile, new project, rename and delete a conversation', async ({ page }) => {
  await page.goto('/work');
  await page.getByTestId('profile-switcher').click();
  await page.getByRole('menuitemradio', { name: 'Personal' }).click();
  await expect(page.getByTestId('profile-switcher')).toContainText('Personal');
  await expect(page.getByRole('link', { name: 'Plan a weekend in Turku' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Clean up the installer price list' })).toHaveCount(0);

  await page.getByRole('button', { name: 'New project' }).click();
  const dlg = page.getByRole('dialog', { name: 'New project' });
  await dlg.getByLabel('Name').fill('Summer house');
  await dlg.getByRole('button', { name: 'Create project' }).click();
  await expect(page.getByRole('heading', { name: 'Summer house' })).toBeVisible();
  await expect(page.getByTestId('project-chip')).toContainText('Summer house');

  const row = page.getByRole('link', { name: 'Plan a weekend in Turku' });
  await row.hover();
  await page.getByRole('button', { name: 'Actions for Plan a weekend in Turku' }).click();
  await page.getByRole('menuitem', { name: 'Rename' }).click();
  const name = page.getByLabel('Conversation name');
  await name.fill('Weekend in Turku, June');
  await name.press('Enter');
  await expect(page.getByRole('link', { name: 'Weekend in Turku, June' })).toBeVisible();
  await page.getByRole('button', { name: 'Actions for Weekend in Turku, June' }).click();
  await page.getByRole('menuitem', { name: 'Delete…' }).click();
  await page.getByRole('dialog', { name: 'Delete this conversation?' }).getByRole('button', { name: 'Delete conversation' }).click();
  await expect(page.getByRole('link', { name: 'Weekend in Turku, June' })).toHaveCount(0);
});
