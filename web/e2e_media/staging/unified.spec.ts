// One conversation, one composer, on a REAL instance with the real models and GPU: a text answer with the model's own reasoning, a picture, a video and a Work Mode
// task with a real command, all in the same conversation; then a reload. Safe and small: one short sentence, one picture, one 2 s clip, one `echo`.
//   STAGING_URL=http://192.168.20.193:8790 STAGING_EMAIL=... STAGING_PW=... STAGING_OUT=~/out \
//     STAGING_CHAT_MODEL='huihui-qwen3.8' npx playwright test -c playwright.staging.config.ts staging/unified
import { test, expect, type Page } from '@playwright/test';
import path from 'node:path';

const OUT = process.env.STAGING_OUT ?? '.';
const CHAT = new RegExp(process.env.STAGING_CHAT_MODEL ?? 'qwen3');
const IMAGE = new RegExp(process.env.STAGING_IMAGE_MODEL ?? 'FLUX\\.2 \\[?klein|flux2-klein');
const VIDEO = new RegExp(process.env.STAGING_VIDEO_MODEL ?? '^Clip|Wan 2\\.2 TI2V|wan2\\.2-ti2v');
test.use({ storageState: path.join(OUT, 'staging-owner.json') });
test.describe.configure({ mode: 'serial' });
const shot = async (page: Page, n: string) => { await page.waitForTimeout(500); return page.screenshot({ path: path.join(OUT, `unified-${n}.png`) }); };
const msg = (page: Page) => page.getByLabel('Message', { exact: true });
async function chooseModel(page: Page, kind: RegExp, pick: RegExp) {
  await page.getByRole('button', { name: kind }).click();
  const opt = page.getByRole('listbox').getByRole('option', { name: pick }).first();
  await expect(opt, `no model matching ${pick}`).toBeVisible();
  await opt.click();
}
const facts: Record<string, unknown> = {};

test('1 layout: Chat and Experiments, one composer, no Chat | Work switch, Text | Picture | Video inside it', async ({ page }) => {
  await page.goto('/chat?new=' + Date.now());
  await expect(msg(page)).toHaveCount(1);
  await expect(page.getByRole('navigation', { name: 'Main' }).first().getByRole('link')).toHaveText(['Chat', 'Experiments']);
  await expect(page.getByRole('radiogroup', { name: 'Mode of this conversation' })).toHaveCount(0);   // 0.22.0: Work is its own page
  await expect(page.getByRole('radiogroup', { name: 'What to make' }).getByRole('radio')).toHaveText([/Text/, /Picture/, /Video/]);
  await expect(page.getByRole('button', { name: 'Add pictures, videos or files' })).toBeVisible();
  await shot(page, '1-layout');
  await page.getByRole('link', { name: 'Experiments' }).first().click();
  for (const name of [/^Picture studio/, /^Images/, /^Videos/])   /* tools this person is not offered (e.g. the video editor) are correctly not listed */ await expect(page.getByRole('link', { name }).first(), String(name)).toBeVisible();
  await expect(page.getByRole('link', { name: /Conversation studio/ })).toHaveCount(0);
  await shot(page, '2-experiments');
});

test('2 text: a real answer, with the model\'s own reasoning above it when it exposes one', async ({ page }) => {
  await page.goto('/chat?new=' + Date.now());
  await chooseModel(page, /^Model: /, CHAT);
  await msg(page).fill('What is 17 times 23? Answer in one short sentence.');
  await msg(page).press('Enter');
  await expect(page.getByText(/391/).first()).toBeVisible({ timeout: 300_000 });
  await expect(page.locator('article.msg.assistant[data-msg]')).toHaveCount(1, { timeout: 60_000 });
  const t = page.getByTestId('thinking');
  facts.reasoningShown = (await t.count()) > 0;
  if (facts.reasoningShown) {
    expect(await t.locator('.tx').evaluate((e) => getComputedStyle(e).fontStyle)).toBe('italic');
    await expect(page.locator('details.think')).toHaveCount(0);
  }
  console.log('REASONING-SHOWN', facts.reasoningShown);
  await shot(page, '3-text');
  // the conversation is saved: remember it for the next tests
  facts.url = page.url();
  expect(facts.url).toMatch(/\/chat\/[^/]+$/);
});

test('3 picture and video from the same composer, in the same thread', async ({ page }) => {
  test.setTimeout(1_500_000);
  await page.goto(facts.url as string);
  await expect(page.getByText(/391/).first()).toBeVisible();
  await page.getByRole('radio', { name: 'Picture' }).click();
  await chooseModel(page, /^Picture model: /, IMAGE);
  await msg(page).fill('a red bicycle leaning on a brick wall, soft evening light');
  const t0 = Date.now();
  await page.getByRole('button', { name: /^Make picture/ }).click();
  await expect(page.locator('.mcard img').first()).toBeVisible({ timeout: 600_000 });
  console.log(`PICTURE real result in ${Math.round((Date.now() - t0) / 1000)}s`);
  await shot(page, '4-picture');
  await page.getByRole('radio', { name: 'Video' }).click();
  await chooseModel(page, /^Video model: /, VIDEO);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  // the smallest quality the model offers, no 2K enhancement: this is a plumbing check, not a beauty test
  const q = page.getByLabel('Quality');
  if (await q.count()) { const opts = await q.locator('option').allTextContents(); const lowest = opts.map((o) => ({ o, n: parseInt(o) || 9999 })).sort((a, b) => a.n - b.n)[0].o; await q.selectOption({ label: lowest }); }
  const e = page.getByLabel('Enhance to 2K'); if (await e.count() && await e.isChecked()) await e.uncheck();
  await page.getByTestId('duration-input').fill('2');
  await page.getByTestId('duration-input').press('Tab');
  await msg(page).fill('a small brown dog runs along a beach at sunset');
  const t1 = Date.now();
  await page.getByRole('button', { name: /^Make video/ }).click();
  await expect(page.locator('.mcard video').first()).toBeVisible({ timeout: 900_000 });
  console.log(`VIDEO real result in ${Math.round((Date.now() - t1) / 1000)}s`);
  const dur = await page.locator('.mcard video').first().evaluate((v: HTMLVideoElement) => new Promise<number>((res) => { if (v.readyState >= 1) res(v.duration); else v.addEventListener('loadedmetadata', () => res(v.duration)); setTimeout(() => res(-1), 20000); }));
  console.log(`VIDEO duration ${dur}`);
  expect(dur).toBeGreaterThan(0.5);
  await expect(page.locator('.mcard')).toHaveCount(2);
  await expect(page.getByRole('link', { name: 'Download' }).or(page.getByRole('button', { name: 'Download' })).first()).toBeVisible();
  await shot(page, '5-video');
});

test('4 Work Mode in the same conversation runs a real command; switching keeps the thread', async ({ page }) => {
  test.setTimeout(900_000);
  await page.goto(facts.url as string);
  await expect(page.locator('.mcard')).toHaveCount(2, { timeout: 30_000 });
  await page.getByRole('radio', { name: 'Work' }).click();
  const box = page.getByLabel('Message to the agent');
  const off = page.getByTestId('work-unavailable');
  await expect(box.or(off)).toBeVisible({ timeout: 60_000 });
  if (await off.count()) {   // this instance's own configuration has Work Mode off: the pane must say so plainly and Chat must come back unchanged
    console.log('WORK-UNAVAILABLE', (await off.innerText()).replace(/\s+/g, ' ').slice(0, 160));
    await shot(page, '6-work-off');
    await page.getByRole('radio', { name: 'Chat' }).click();
    await expect(page.locator('.mcard')).toHaveCount(2);
    await expect(page.getByText(/391/).first()).toBeVisible();
    return;
  }
  const ask = page.getByRole('combobox', { name: 'When the agent asks first' });
  const values = await ask.locator('option').evaluateAll((o) => o.map((x) => (x as HTMLOptionElement).value));
  if (values.includes('auto')) await ask.selectOption('auto');
  await box.fill('Run the shell command: echo unified-composer-ok   Then tell me exactly what it printed.');
  await box.press('Enter');
  const tool = page.locator('section.tool').filter({ hasText: 'unified-composer-ok' }).first();
  await expect(tool).toBeVisible({ timeout: 600_000 });
  await shot(page, '6-work');
  await expect(page.getByTestId('work-status')).not.toContainText(/Starting|Loading/, { timeout: 300_000 });
  await page.getByRole('radio', { name: 'Chat' }).click();
  await expect(page.locator('.mcard')).toHaveCount(2);
  await expect(page.getByText(/391/).first()).toBeVisible();
  await shot(page, '7-back-in-chat');
});

test('5 a reload keeps the text, the picture and the video', async ({ page }) => {
  await page.goto(facts.url as string);
  await expect(page.getByText(/391/).first()).toBeVisible();
  await expect(page.locator('.mcard')).toHaveCount(2, { timeout: 60_000 });
  await expect(page.locator('.mcard img').first()).toBeVisible();
  await expect(page.locator('.mcard video').first()).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.reload();
  await expect(page.locator('.mcard')).toHaveCount(2, { timeout: 60_000 });
  const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(over).toBeLessThanOrEqual(0);
  await shot(page, '8-mobile-thread');
});
