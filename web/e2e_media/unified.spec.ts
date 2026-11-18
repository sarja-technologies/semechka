// One conversation, one composer (0.13.1). Real Chrome, the real Semechka server and database, the engine double with the image and video models' real
// capabilities. The Work Mode API is answered by the browser (a ready session), so the Work half of these tests proves that SWITCHING keeps everything
// (a draft, an attached file, the thread, a running reply), not that an agent runs: the live agent is exercised on the real instances.
//
//   MEDIA_E2E_ENGINE_PORT=8941 MEDIA_E2E_APP_PORT=8942 npx playwright test -c playwright.media.config.ts unified
import { test, expect, type Page } from '@playwright/test';
import { mkdirSync } from 'node:fs';
import path from 'node:path';
import { TMP } from '../playwright.media.config';
import { cards, composer, fixtures, resetEngine, tray } from './helpers';

const F = fixtures();
const SCREENS = path.join(path.dirname(new URL(import.meta.url).pathname), 'screens');
test.use({ storageState: path.join(TMP, 'auth', 'owner.json'), actionTimeout: 15_000 });
test.describe.configure({ mode: 'serial' });
const shot = async (page: Page, name: string) => { await page.waitForTimeout(350); mkdirSync(SCREENS, { recursive: true }); return page.screenshot({ path: path.join(SCREENS, `unified-${name}.png`) }); };
const msg = (page: Page) => page.getByLabel('Message', { exact: true });
async function noEnhance(page: Page) {
  const set = page.getByRole('button', { name: 'Settings', exact: true });
  if (await page.locator('#media-settings').count() === 0) await set.click();
  const e = page.getByLabel('Enhance to 2K');
  if (await e.isChecked()) await e.uncheck();
  await set.click();
}

test.beforeEach(async ({ page }) => {
  await resetEngine(page);
  await page.emulateMedia({ colorScheme: 'light' });
  await page.setViewportSize({ width: 1440, height: 900 });
  // a Work Mode that is ready; the session is a stub (see the header comment)
  await page.route('**/api/work/goose/**', (route) => {
    const p = new URL(route.request().url()).pathname.replace('/api/work/goose', ''), m = route.request().method();
    const j = (b: any, status = 200) => route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(b) });
    if (p === '/status') return j({ enabled: true, ready: true, problems: [], models: [{ id: 'qwen3.8-27b', label: 'Qwen3.8 27B', state: 'loaded', default: true }], autonomy: [{ id: 'ask', label: 'Ask before every action', default: true }] });
    if (p.endsWith('/session') && m === 'GET') return j({ detail: { code: 'no_session', message: 'none' } }, 404);
    if (p.endsWith('/events')) return route.fulfill({ status: 200, contentType: 'text/event-stream', body: '' });
    return j({ items: [], last_seq: 0 });
  });
});

test('1 one conversation, one composer: a single message box carries text, attachments, pictures and videos; Chat | Work sits above it', async ({ page }) => {
  await page.goto('/chat?new=' + Date.now());
  await expect(msg(page)).toHaveCount(1);
  await expect(page.locator('.composer')).toHaveCount(1);
  await expect(page.getByRole('radiogroup', { name: 'What to make' }).getByRole('radio')).toHaveText([/Text/, /Picture/, /Video/]);
  await expect(page.getByRole('button', { name: 'Add pictures, videos or files' })).toBeVisible();
  const sw = page.getByRole('radiogroup', { name: 'Mode of this conversation' });
  await expect(sw.getByRole('radio')).toHaveText([/Chat/, /Work/]);
  await expect(sw.getByRole('radio', { name: 'Chat' })).toHaveAttribute('aria-checked', 'true');
  // the switch is above the composer, and neither the main navigation nor the page offers a second composer
  const a = await sw.boundingBox(), b = await composer(page).boundingBox();
  expect(a!.y + a!.height).toBeLessThan(b!.y);
  await expect(page.getByRole('navigation', { name: 'Main' }).first().getByRole('link')).toHaveText(['Chat', 'OpenJutsu Studio', 'Video Editor', 'Experiments']);
  await shot(page, '1-desktop-chat');
  await page.getByRole('radio', { name: 'Picture' }).click();
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  await shot(page, '2-desktop-picture-settings');
});

test('2 a picture and a video are made from the same composer and land in the same thread as the text; settings come with them', async ({ page }) => {
  await page.goto('/chat?new=' + Date.now());
  await msg(page).fill('hello');
  await msg(page).press('Enter');
  await expect(page.locator('article').filter({ hasText: 'hello' }).first()).toBeVisible();
  await page.getByRole('radio', { name: 'Picture' }).click();
  await msg(page).fill('a harbour at dusk');
  await noEnhance(page);   // a combined run leaves Enhance to 2K on for this person (the engine double has no upscaler); this test is about the composer
  await page.getByRole('button', { name: /^Make picture/ }).click();
  await expect(page.locator('.mcard img').first()).toBeVisible({ timeout: 60_000 });
  await page.getByRole('radio', { name: 'Video' }).click();
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  await expect(page.locator('#media-settings')).toBeVisible();
  if (await page.getByLabel('Enhance to 2K').isChecked()) await page.getByLabel('Enhance to 2K').uncheck();
  await msg(page).fill('waves on the harbour');
  await page.getByRole('button', { name: /^Make video/ }).click();
  await expect(page.locator('.mcard video').first()).toBeVisible({ timeout: 90_000 });
  await expect(page.locator('.mcard')).toHaveCount(2);
  await expect(page).toHaveURL(/\/chat\/[^/]+$/);
  await shot(page, '3-desktop-thread-with-media');
  // it is one conversation: reload and everything is still there, in order
  await page.reload();
  await expect(page.locator('.mcard')).toHaveCount(2);
  await expect(page.locator('article').filter({ hasText: 'hello' }).first()).toBeVisible();
});

test('3 switching to Work and back keeps the draft, the attached file, the thread and the chosen operation', async ({ page }) => {
  await page.goto('/chat?new=' + Date.now());
  await msg(page).fill('first');
  await msg(page).press('Enter');
  await expect(page.locator('article').filter({ hasText: 'first' }).first()).toBeVisible();
  await page.getByRole('radio', { name: 'Picture' }).click();
  await page.locator('input[type=file]').first().setInputFiles(F.a);
  await expect(cards(page)).toHaveCount(1);
  await expect(tray(page).getByRole('progressbar')).toHaveCount(0, { timeout: 30_000 });
  await msg(page).fill('an unsent draft');
  await page.getByRole('radio', { name: 'Work' }).click();
  await expect(page.getByLabel('Message to the agent')).toBeVisible();
  await expect(page.getByRole('radio', { name: 'Work' })).toHaveAttribute('aria-checked', 'true');
  await expect(msg(page)).toBeHidden();
  await shot(page, '4-desktop-work');
  await page.getByRole('radio', { name: 'Chat' }).click();
  await expect(msg(page)).toHaveValue('an unsent draft');
  await expect(cards(page)).toHaveCount(1);
  await expect(page.getByRole('radio', { name: 'Picture' })).toHaveAttribute('aria-checked', 'true');
  await expect(page.locator('article').filter({ hasText: 'first' }).first()).toBeVisible();
});

test('4 phone width: one composer, a compact tool switch, nothing scrolls sideways, Work is one tap away', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/chat?new=' + Date.now());
  await expect(msg(page)).toBeVisible();
  const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(over).toBeLessThanOrEqual(0);
  const c = await composer(page).boundingBox();
  expect(c!.x).toBeGreaterThanOrEqual(0); expect(c!.x + c!.width).toBeLessThanOrEqual(390);
  await expect(page.getByRole('radio', { name: 'Work' })).toBeVisible();
  await shot(page, '5-mobile-chat');
  await page.getByRole('radio', { name: 'Video' }).click();
  await shot(page, '6-mobile-video');
  await page.getByRole('radio', { name: 'Work' }).click();
  await shot(page, '7-mobile-work');
});

// ---- inline reasoning (0.13.1) -----------------------------------------------------------------------------------------------------------------------
// The engine double streams reasoning deltas exactly as the real engine does for a reasoning model (`delta` events with a `reasoning` field); a reply
// without them is a model that exposes none. Nothing in the app writes reasoning text.
const LINES = Array.from({ length: 12 }, (_, i) => `Step ${i + 1}: weighing option ${i + 1}.\n`);
async function queue(page: Page, body: Record<string, unknown>) {
  const r = await page.request.post(`http://127.0.0.1:${process.env.MEDIA_E2E_ENGINE_PORT || 8841}/__control/chat_reply`, { data: body });
  expect(r.ok()).toBeTruthy();
}
const think = (page: Page) => page.getByTestId('thinking');
const send = async (page: Page, text: string) => { await msg(page).fill(text); await msg(page).press('Enter'); };

test('5 reasoning streams in live, in italics and muted, with no Thinking label, arrow or card; the newest lines stay in view; Read more / Show less', async ({ page }) => {
  await queue(page, { reasoning: LINES, content: 'The answer is forty-two.', delay: 0.15 });
  await page.goto('/chat?new=' + Date.now());
  await send(page, 'what should I pick?');
  await expect(think(page)).toBeVisible({ timeout: 20_000 });
  const tx = think(page).locator('.tx');
  expect(await tx.evaluate((e) => getComputedStyle(e).fontStyle)).toBe('italic');
  const [tc, bc] = await page.evaluate(() => [getComputedStyle(document.querySelector('[data-testid=thinking] .tx')!).color, getComputedStyle(document.querySelector('.msg.assistant .body, .msg.assistant')!).color]);
  expect(tc).not.toBe(bc);                                    // muted, not the body colour
  await expect(page.locator('details.think, summary')).toHaveCount(0);   // the old "Thinking" arrow is gone
  await expect(page.getByText(/^Thinking$/)).toHaveCount(0);
  // lines arrive progressively: the newest is in view while earlier ones are clipped
  await expect.poll(async () => (await tx.innerText()).split('\n').filter(Boolean).length, { timeout: 10_000 }).toBeGreaterThan(2);
  await shot(page, '8-desktop-thinking-live');
  await expect(page.locator('article.msg.assistant')).toHaveCount(1);     // one message, not a bubble per line
  await expect(page.getByRole('button', { name: 'Read more' })).toBeVisible({ timeout: 10_000 });
  // the answer arrives under it, and the reasoning stays above it
  await expect(page.getByText('The answer is forty-two.')).toBeVisible({ timeout: 30_000 });
  await expect(page.locator('article.msg.assistant[data-msg]')).toHaveCount(1, { timeout: 15_000 });
  const order = await page.evaluate(() => { const t = document.querySelector('[data-testid=thinking]')!, a = [...document.querySelectorAll('.msg.assistant *')].find((e) => e.textContent?.trim() === 'The answer is forty-two.')!; return t.compareDocumentPosition(a) & Node.DOCUMENT_POSITION_FOLLOWING ? 'thinking-first' : 'answer-first'; });
  expect(order).toBe('thinking-first');
  // compact: only the latest few lines are visible; Read more shows the whole available trace in order, Show less goes back without losing text
  const compactH = (await tx.boundingBox())!.height;
  expect(compactH).toBeLessThan(90);
  await page.getByRole('button', { name: 'Read more' }).click();
  await expect(page.getByRole('button', { name: 'Show less' })).toHaveAttribute('aria-expanded', 'true');
  const full = await tx.innerText();
  for (let i = 1; i <= 12; i++) expect(full).toContain(`Step ${i}: weighing option ${i}.`);
  expect(full.indexOf('Step 1:')).toBeLessThan(full.indexOf('Step 12:'));
  expect((await tx.boundingBox())!.height).toBeGreaterThan(compactH + 40);
  await shot(page, '9-desktop-thinking-expanded');
  await page.getByRole('button', { name: 'Show less' }).click();
  await expect(page.getByRole('button', { name: 'Read more' })).toBeVisible();
  expect((await tx.boundingBox())!.height).toBeLessThan(90);
  expect(await tx.innerText()).toContain('Step 1:');                      // collapsed, not deleted
});

test('6 a model that exposes no reasoning gets no thinking section at all', async ({ page }) => {
  await queue(page, { content: 'Plain answer.' });
  await page.goto('/chat?new=' + Date.now());
  await send(page, 'hello there');
  await expect(page.getByText('Plain answer.')).toBeVisible({ timeout: 20_000 });
  await expect(think(page)).toHaveCount(0);
  await expect(page.getByRole('button', { name: /Read more|Show less/ })).toHaveCount(0);
});

test('7 a very long trace is scrollable once opened, and it follows its newest line while streaming unless you scroll away', async ({ page }) => {
  const long = Array.from({ length: 80 }, (_, i) => `Consideration ${i + 1}: a longer line of reasoning that goes on for a while so that it wraps on narrow screens as well.\n`);
  await queue(page, { reasoning: long, content: 'Done thinking.', delay: 0.05 });
  await page.goto('/chat?new=' + Date.now());
  await send(page, 'think hard');
  await expect(page.getByRole('button', { name: 'Read more' })).toBeVisible({ timeout: 20_000 });
  await page.getByRole('button', { name: 'Read more' }).click();
  const tx = think(page).locator('.tx');
  await expect.poll(() => tx.evaluate((e) => e.scrollHeight > e.clientHeight), { timeout: 10_000 }).toBe(true);
  // following the newest line while it streams
  await expect.poll(() => tx.evaluate((e) => e.scrollHeight - e.scrollTop - e.clientHeight < 30), { timeout: 5_000 }).toBe(true);
  // scrolling away stops the following
  await tx.evaluate((e) => { e.scrollTop = 0; e.dispatchEvent(new Event('scroll')); });
  await page.waitForTimeout(800);
  expect(await tx.evaluate((e) => e.scrollTop)).toBeLessThan(40);
  await expect(page.getByText('Done thinking.')).toBeVisible({ timeout: 30_000 });
  const t = await tx.innerText();
  expect(t).toContain('Consideration 1:'); expect(t).toContain('Consideration 80:');
});

test('8 stopping while it reasons keeps what was exposed, says Stopped, and nothing is invented', async ({ page }) => {
  await queue(page, { reasoning: LINES, content: 'never reached', delay: 0.4 });
  await page.goto('/chat?new=' + Date.now());
  await send(page, 'a slow one');
  await expect(think(page).locator('.tx')).toContainText('Step 2', { timeout: 20_000 });
  await page.getByRole('button', { name: /^Stop/ }).click();
  await expect(page.locator('.chip.warn', { hasText: 'Stopped' })).toBeVisible({ timeout: 20_000 });
  await expect(think(page)).toBeVisible();
  const kept = await think(page).locator('.tx').innerText();
  expect(kept).toContain('Step 1');
  expect(kept).not.toContain('Step 12');
  await expect(page.getByText('never reached')).toHaveCount(0);
});

test('9 Chat | Work keeps the reasoning, saved reloads show the answer only (reasoning is never stored), a no-save chat shows it too', async ({ page }) => {
  await queue(page, { reasoning: LINES.slice(0, 5), content: 'Kept answer.', delay: 0.05 });
  await page.goto('/chat?new=' + Date.now());
  await send(page, 'remember this');
  await expect(page.getByText('Kept answer.')).toBeVisible({ timeout: 20_000 });
  await expect(page.getByRole('button', { name: 'Read more' })).toBeVisible();
  await page.getByRole('button', { name: 'Read more' }).click();
  await page.getByRole('radio', { name: 'Work' }).click();
  await page.getByRole('radio', { name: 'Chat' }).click();
  await expect(page.getByRole('button', { name: 'Show less' })).toBeVisible();        // still open, still there
  expect(await think(page).locator('.tx').innerText()).toContain('Step 5');
  await page.reload();
  await expect(page.getByText('Kept answer.')).toBeVisible();
  await expect(think(page)).toHaveCount(0);                                              // not stored: no empty section either
  // no-save conversation: shown while this tab holds the conversation
  await queue(page, { reasoning: LINES.slice(0, 4), content: 'Private answer.', delay: 0.05 });
  await page.goto('/chat?new=' + Date.now() + '&nosave=1');
  await send(page, 'private question');
  await expect(page.getByText('Private answer.')).toBeVisible({ timeout: 20_000 });
  await expect(think(page).locator('.tx')).toContainText('Step 4');
});

test('10 phone width: the reasoning fits, wraps, and Read more is a comfortable target', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await queue(page, { reasoning: LINES, content: 'Short answer.', delay: 0.05 });
  await page.goto('/chat?new=' + Date.now());
  await send(page, 'small screen');
  await expect(page.getByText('Short answer.')).toBeVisible({ timeout: 30_000 });
  const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(over).toBeLessThanOrEqual(0);
  const more = page.getByRole('button', { name: 'Read more' });
  await expect(more).toBeVisible();
  await shot(page, '10-mobile-thinking');
  await more.click();
  await shot(page, '11-mobile-thinking-open');
  const b = await think(page).boundingBox();
  expect(b!.x + b!.width).toBeLessThanOrEqual(390);
});
