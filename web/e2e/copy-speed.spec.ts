// Copy buttons and tokens per second under replies, and scrolling, in Chat. They use Chat's fixtures and fake model, so they
// run with Chat's own config. Work's Copy and speed checks are in e2e_work2 (artifact-link, look-10, run).
import type { Page } from '@playwright/test';
import { test, expect } from './support/fixtures';
import { shot } from './support/shots';

const send = async (page: Page, text: string) => {
  await page.getByLabel('Message', { exact: true }).fill(text);
  await page.getByRole('button', { name: /^Send/ }).click();
};
// a finished reply: one still being written has no data-role, and no speed yet
const lastReply = (page: Page) => page.locator('article.msg.assistant[data-role="assistant"]').last();
const copyBtn = (scope: import('@playwright/test').Locator) => scope.getByRole('button', { name: /^Copy (message|reply)$/ });
const tps = (scope: import('@playwright/test').Locator) => scope.getByTestId('tok-per-s');

// Remove the clipboard API the way plain http does: the fallback has to do the copy.
const noClipboardApi = (page: Page) => page.addInitScript(() => {
  Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true });
});

for (const [name, width] of [['1440', 1440], ['390', 390]] as const) {
  test.describe(`copy and speed in Chat at ${name}`, () => {
    test.use({ viewport: { width, height: name === '1440' ? 900 : 844 }, hasTouch: name === '390' });

    test('a sent message and a reply each have a Copy button that copies the exact text', async ({ as }) => {
      const page = await as('member');   // its own browser context: the clipboard is allowed there
      await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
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

    test('a reply shows the speed its model measured, and it stays after a reload; a sent message has none', async ({ as }) => {
      const page = await as('member');
      await page.goto('/chat');
      await send(page, 'speed check');
      await expect(lastReply(page)).toContainText('Hello from the fake model');
      const sentUser = page.locator('article.msg.user').last();
      await expect(tps(sentUser)).toHaveCount(0);       // a message the person sent has no speed
      // the fake model reports 123.4 tokens per second (backend/tests/fakebackend.py)
      await expect(tps(lastReply(page)).locator('[aria-hidden="true"]')).toHaveText('123.4 tok/s');
      await expect(page).toHaveURL(/\/chat\/[\w-]+$/);
      await page.reload();
      await expect(lastReply(page)).toContainText('Hello from the fake model');
      await expect(tps(lastReply(page)).locator('[aria-hidden="true"]')).toHaveText('123.4 tok/s');
    });

    test('a saved reply shows exactly the speed the server sent, and none when it sent none', async ({ as }) => {
      const page = await as('member');
      await page.goto('/chat');
      await send(page, 'exact speed check');
      await expect(lastReply(page)).toContainText('Hello from the fake model');
      await expect(page).toHaveURL(/\/chat\/[\w-]+$/);
      // the real response, with only the speed changed
      let speed: number | null = 42.5, changed = 0;
      await page.route(/\/api\/chat\/conversations\/[^/]+\/thread(\?.*)?$/, async (route) => {
        const res = await route.fetch();
        const j = await res.json();
        for (const m of j.messages) if (m.role === 'assistant') { m.tps = speed; changed++; }
        await route.fulfill({ response: res, json: j });
      });
      await page.reload();
      await expect(tps(lastReply(page)).locator('[aria-hidden="true"]')).toHaveText('42.5 tok/s');
      const withSpeed = changed;
      expect(withSpeed, 'the speed was put into the response').toBeGreaterThan(0);
      speed = null;
      await page.reload();
      await expect(lastReply(page)).toContainText('Hello from the fake model');
      await expect(tps(lastReply(page))).toHaveCount(0);
      expect(changed, 'the speed was taken out of the response').toBeGreaterThan(withSpeed);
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
