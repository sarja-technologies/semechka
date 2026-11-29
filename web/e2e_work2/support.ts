// Shared steps for the Work browser tests. The mock (dev/work2-mock) is reset before every test.
import { expect, type APIRequestContext, type Locator, type Page } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const SHOTS = process.env.WORK2_SHOTS || path.resolve(HERE, '../../docs/work2/screenshots/web');
mkdirSync(SHOTS, { recursive: true });

export async function reset(request: APIRequestContext, o: { empty?: boolean; speed?: number; maxMode?: string } = {}) {
  const r = await request.post('/__mock/reset', { data: o });
  expect(r.ok()).toBeTruthy();
}
export async function shot(page: Page, name: string) {
  await page.waitForTimeout(250);
  await page.screenshot({ path: path.join(SHOTS, `${name}.png`) });
}
/** Open the finished conversation of the canned project. */
export async function openFinished(page: Page) {
  await page.goto('/work');
  await page.getByRole('button', { name: 'Heat pump market 2026', exact: true }).click();
  await page.getByRole('link', { name: 'Compare heat pump subsidies in the Nordics' }).click();
  await expect(page.getByRole('table')).toBeVisible();
}
/** Choose the permission mode in the composer. */
export async function chooseMode(page: Page, label: 'Ask' | 'Automatic' | 'Full Workspace Access') {
  await page.getByTestId('mode-chip').click();
  await page.getByRole('radio', { name: new RegExp(`^${label}`) }).click();
}
export const mobile = { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true };
/** Open a tab of the right panel: from the tab row when it is there, else from More (tabs that do not fit move there). */
export async function openTab(panel: Locator, name: string) {
  const tab = panel.getByRole('tab', { name, exact: true });
  if (await tab.count()) await tab.click();
  else {
    await panel.getByRole('button', { name: 'More' }).click();
    await panel.getByRole('menuitem', { name, exact: true }).click();
  }
  await expect(panel.getByRole('tab', { name, exact: true })).toHaveAttribute('aria-selected', 'true');
}
