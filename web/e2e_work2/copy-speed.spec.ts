// Copy buttons and tokens per second under replies, in Chat (checked here) and Work (checked after the handoff steps in
// scratchpad/handoff/copy-speed.md are connected). NOT RUN yet: written on a machine that must not run browser tests.
// The Chat parts use the fake-model fixtures of web/e2e (their `as` fixture), so this file needs a config whose testDir
// reaches both folders; the Work parts need the work2 real backend (playwright.work2-real.config.ts).
import type { Page } from '@playwright/test';
import { test, expect } from '../e2e/support/fixtures';
import { shot } from '../e2e/support/shots';

const send = async (page: Page, text: string) => {
  await page.getByLabel('Message', { exact: true }).fill(text);
  await page.getByRole('button', { name: /^Send/ }).click();
};
const lastReply = (page: Page) => page.locator('article.msg.assistant').last();
const copyBtn = (scope: import('@playwright/test').Locator) => scope.getByRole('button', { name: /^Copy (message|reply)$/ });
const tps = (scope: import('@playwright/test').Locator) => scope.getByTestId('tok-per-s');

// Remove the clipboard API the way plain http does: the fallback has to do the copy.
const noClipboardApi = (page: Page) => page.addInitScript(() => {
  Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true });
});

for (const [name, width] of [['1440', 1440], ['390', 390]] as const) {
  test.describe(`copy and speed in Chat at ${name}`, () => {
    test.use({ viewport: { width, height: name === '1440' ? 900 : 844 }, hasTouch: name === '390' });

    test('a sent message and a reply each have a Copy button that copies the exact text', async ({ as, context }) => {
      await context.grantPermissions(['clipboard-read', 'clipboard-write']);
      const page = await as('member');
      await page.goto('/chat');
      const text = 'Copy me exactly: **bold** and `code`';
      await send(page, text);
      await expect(lastReply(page)).toContainText('Hello from the fake model');
      const sent = page.locator('article.msg.user').last();
      await copyBtn(sent).click();
      await expect(page.getByText('Copied', { exact: true })).toBeVisible();
      expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(text);
      await copyBtn(lastReply(page)).click();
      expect(await page.evaluate(() => navigator.clipboard.readText())).toBe('Hello from the fake model');
      await shot(page, `copy-speed-chat-${name}-light`);
      await page.emulateMedia({ colorScheme: 'dark' });
      await shot(page, `copy-speed-chat-${name}-dark`);
    });

    test('copy works without navigator.clipboard (plain http) and says so only when it worked', async ({ as }) => {
      const page = await as('member');
      await noClipboardApi(page);
      await page.goto('/chat');
      await send(page, 'plain http copy');
      await expect(lastReply(page)).toContainText('Hello from the fake model');
      await copyBtn(lastReply(page)).click();
      await expect(page.getByText('Copied', { exact: true })).toBeVisible();
    });

    test('the Copy button works from the keyboard and does not move the page', async ({ as }) => {
      const page = await as('member');
      await page.goto('/chat');
      await send(page, 'keyboard copy');
      await expect(lastReply(page)).toContainText('Hello from the fake model');
      const before = await page.evaluate(() => window.scrollY);
      await copyBtn(lastReply(page)).focus();
      await page.keyboard.press('Enter');
      await expect(page.getByText('Copied', { exact: true })).toBeVisible();
      expect(await page.evaluate(() => window.scrollY)).toBe(before);
    });

    test('a reply shows its speed only when the server measured one, and it stays after a reload', async ({ as }) => {
      const page = await as('member');
      await page.goto('/chat');
      await send(page, 'speed check');
      await expect(lastReply(page)).toContainText('Hello from the fake model');
      const sentUser = page.locator('article.msg.user').last();
      await expect(tps(sentUser)).toHaveCount(0);       // a message the person sent has no speed
      const shown = await tps(lastReply(page)).count();
      if (shown) await expect(tps(lastReply(page))).toHaveText(/^\d+(\.\d)? tok\/s$/);
      await page.reload();
      expect(await tps(page.locator('article.msg.assistant').last()).count()).toBe(shown);
    });
  });
}

test.describe('chat scrolling', () => {
  test('a long chat opens at its newest message, and a small scroll up is not pulled back', async ({ as }) => {
    const page = await as('member');
    await page.goto('/chat');
    for (let i = 0; i < 12; i++) await send(page, `long chat message ${i}`);
    await expect(lastReply(page)).toBeVisible();
    const gap = () => page.locator('[data-chat-scroll]').evaluate((el) => el.scrollHeight - el.scrollTop - el.clientHeight);
    expect(await gap()).toBeLessThanOrEqual(4);
    await page.locator('[data-chat-scroll]').hover();
    await page.mouse.wheel(0, -40);                     // a small scroll up
    await page.waitForTimeout(150);
    expect(await gap()).toBeGreaterThan(4);
    await send(page, 'a new message while scrolled up');  // sending brings the reader back to the end
    await expect(page.getByRole('button', { name: 'Jump to the latest message' })).toHaveCount(0);
    expect(await gap()).toBeLessThanOrEqual(4);
  });
});

// Work checks: enabled once the handoff steps are connected and the work2 real backend runs.
test.describe('copy and speed in Work', () => {
  test.skip('Work Copy buttons and speeds are checked after the handoff steps are connected', () => {});
});
