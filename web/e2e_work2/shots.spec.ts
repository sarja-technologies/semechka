// Screenshots for visual review at 1440x900 and 390x844, light and dark: new conversation, a run waiting for approval,
// the finished conversation with the panel, profile and project settings. Each picture is also checked for sideways overflow.
import { expect, test, type Browser, type Page } from '@playwright/test';
import { chooseMode, reset, shot } from './support';

const SIZES = [{ name: '1440', viewport: { width: 1440, height: 900 }, phone: false }, { name: '390', viewport: { width: 390, height: 844 }, phone: true }];
const SCHEMES = ['light', 'dark'] as const;

async function ctx(browser: Browser, s: (typeof SIZES)[number], scheme: 'light' | 'dark', base: string) {
  const c = await browser.newContext({ baseURL: base, viewport: s.viewport, colorScheme: scheme, hasTouch: s.phone, isMobile: s.phone, reducedMotion: 'reduce' });
  return { c, page: await c.newPage() };
}
async function noOverflow(page: Page) { expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBe(0); }

for (const s of SIZES) for (const scheme of SCHEMES) {
  test(`screens at ${s.name} ${scheme}`, async ({ browser, request, baseURL }) => {
    await reset(request);
    const { c, page } = await ctx(browser, s, scheme, baseURL!);
    const tag = `${s.name}-${scheme}`;
    const problems: string[] = [];
    page.on('pageerror', (e) => problems.push(e.message));
    page.on('console', (m) => { if (m.type() === 'error' && !/Failed to load resource/.test(m.text())) problems.push(m.text()); });

    await page.goto('/work');
    await expect(page.getByRole('heading', { name: 'New conversation' })).toBeVisible();
    await shot(page, `new-${tag}`); await noOverflow(page);

    // a run waiting for approval (Ask mode)
    await chooseMode(page, 'Ask');
    const box = page.getByLabel('Message', { exact: true });
    await box.fill('What are the 2026 heat pump subsidies in Finland, Sweden and Norway, and which market is easiest to sell into?');
    await box.press('Enter');
    await page.waitForURL(/\/work\/c\//);
    await expect(page.locator('.ask', { hasText: 'notes/norway.md' }).first()).toBeVisible({ timeout: 20_000 });
    if (s.phone) { const p = page.getByTestId('right-panel'); if (await p.isVisible()) await p.getByRole('button', { name: 'Close the panel' }).click(); }
    await shot(page, `run-approval-${tag}`); await noOverflow(page);
    if (s.phone) {
      await page.getByTestId('panel-toggle').click();
      await page.getByTestId('right-panel').getByRole('tab', { name: 'Agents' }).click();
      await shot(page, `run-agents-sheet-${tag}`);
      await page.getByTestId('right-panel').getByRole('button', { name: 'Close the panel' }).click();
    }
    await page.locator('.ask', { hasText: 'notes/norway.md' }).first().getByRole('button', { name: 'Approve' }).click();
    const exec = page.locator('.ask', { hasText: 'python3 chart.py' }).first();
    await expect(exec).toBeVisible({ timeout: 20_000 });
    await exec.getByRole('button', { name: 'Approve' }).click();
    await expect(page.locator('.answer table')).toBeVisible({ timeout: 20_000 });

    // the finished conversation with its sources
    await page.locator('.answer a.cite', { hasText: '3' }).first().click();
    await expect(page.getByTestId('right-panel').getByRole('tab', { name: 'Sources' })).toHaveAttribute('aria-selected', 'true');
    await shot(page, `done-sources-${tag}`); await noOverflow(page);
    if (!s.phone) {
      await page.getByTestId('right-panel').getByRole('tab', { name: 'Agents' }).click();
      await shot(page, `done-agents-${tag}`);
    } else await page.getByTestId('right-panel').getByRole('button', { name: 'Close the panel' }).click();
    await page.evaluate(() => document.querySelector('.scroll')?.scrollTo({ top: 0 }));
    await shot(page, `done-top-${tag}`);

    await page.goto('/work/profile/wp_northwind');
    await expect(page.getByRole('heading', { name: 'Northwind research', level: 1 })).toBeVisible();
    await shot(page, `profile-${tag}`); await noOverflow(page);
    await page.goto('/work/p/wpj_heat');
    await expect(page.getByRole('heading', { name: 'Heat pump market 2026', level: 1 })).toBeVisible();
    await shot(page, `project-${tag}`); await noOverflow(page);
    if (s.phone) {
      await page.getByRole('button', { name: 'Show conversations' }).click();
      await shot(page, `sidebar-sheet-${tag}`);
    }
    expect(problems, problems.join('\n')).toEqual([]);
    await c.close();
  });
}
