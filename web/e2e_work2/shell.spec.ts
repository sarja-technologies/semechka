// Work in the app shell: the Work tab is in the navigation only when the server offers Work, Chat no longer has the
// Chat | Work switch, a person without a profile is asked to create one, and phones get the sidebar and panel as sheets.
import { expect, test } from '@playwright/test';
import { mobile, openFinished, reset, shot } from './support';

test.beforeEach(async ({ request }) => { await reset(request); });

test('Work is in the navigation and Chat has no Chat | Work switch', async ({ page }) => {
  await page.goto('/chat');
  await expect(page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Work' })).toBeVisible();
  await expect(page.getByTestId('mode-switch')).toHaveCount(0);
  await expect(page.getByRole('radiogroup', { name: 'Mode of this conversation' })).toHaveCount(0);
  await page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Work' }).click();
  await expect(page).toHaveURL(/\/work$/);
  await expect(page.getByTestId('profile-switcher')).toContainText('Northwind research');
  // an old Work Mode link lands on the new screen
  await page.goto('/chat?new=1&mode=work');
  await expect(page).toHaveURL(/\/work/);
});

test('first profile: the empty state is one form around the primary action', async ({ page, request }) => {
  await reset(request, { empty: true });
  await page.goto('/work');
  await expect(page.getByRole('heading', { name: 'Create your first profile' })).toBeVisible();
  await shot(page, 'first-profile-1440-light');
  await page.getByLabel('Name').fill('Acme research');
  await page.getByRole('button', { name: 'Create profile' }).click();
  await expect(page.getByTestId('profile-switcher')).toContainText('Acme research');
  await expect(page.getByLabel('Message', { exact: true })).toBeVisible();
});

test.describe('phone', () => {
  test.use(mobile);
  test('sidebar and panel are sheets on a phone', async ({ page }) => {
    await page.goto('/work');
    await page.getByRole('button', { name: 'Show conversations' }).click();
    const side = page.getByRole('complementary', { name: 'Work' });
    await expect(side).toBeVisible();
    await page.getByRole('button', { name: 'Heat pump market 2026', exact: true }).click();
    await page.getByRole('link', { name: 'Compare heat pump subsidies in the Nordics' }).click();
    await expect(side).toBeHidden();
    await expect(page.getByRole('table')).toBeVisible();
    await page.getByTestId('panel-toggle').click();
    const panel = page.getByTestId('right-panel');
    await expect(panel).toBeVisible();
    const box = (await panel.boundingBox())!;
    expect(Math.round(box.width)).toBe(390);
    expect(Math.round(box.height)).toBeGreaterThan(800);
    await panel.getByRole('tab', { name: 'Sources' }).click();
    await expect(panel.locator('ol[aria-label="Sources"] > li')).toHaveCount(6);
    await panel.getByRole('button', { name: 'Close the panel' }).click();
    await expect(panel).toBeHidden();
    const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(over).toBe(0);
  });
});

test('a conversation that does not exist says so', async ({ page }) => {
  await page.goto('/work/c/wc_missing');
  await expect(page.getByRole('heading', { name: 'This conversation does not exist' })).toBeVisible();
  await openFinished(page);
});
