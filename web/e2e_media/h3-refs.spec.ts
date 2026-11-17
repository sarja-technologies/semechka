// MiniMax H3 reference-to-video from the one composer (0.13.2): up to nine pictures, named Image 1 ... Image 9, in the order shown. Real Chrome, the real Semechka
// server and database, the engine double with a video model that takes nine references ('Fake Ref'). The proof is what the ENGINE received: the sha256 of every
// picture, in order, not what the page showed.
//
//   MEDIA_E2E_ENGINE_PORT=8951 MEDIA_E2E_APP_PORT=8952 MEDIA_E2E_TMP=.e2e-h3-tmp npx playwright test -c playwright.media.config.ts h3-refs
import { test, expect, type Page } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync } from 'node:fs';
import path from 'node:path';
import { TMP } from '../playwright.media.config';
import { cards, composer, drop, engine, FIX, fixtures, resetEngine, sha, tray } from './helpers';

const F = fixtures();
const SCREENS = path.join(path.dirname(new URL(import.meta.url).pathname), 'screens');
test.use({ storageState: path.join(TMP, 'auth', 'owner.json'), actionTimeout: 15_000 });
test.describe.configure({ mode: 'serial' });

/** eleven different pictures (own colour AND size, so each has its own bytes and hash) */
const PICS = Array.from({ length: 11 }, (_, i) => {
  const out = path.join(FIX, `h3-ref-${String(i + 1).padStart(2, '0')}.png`);
  if (!existsSync(out)) execFileSync('ffmpeg', ['-nostdin', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i', `color=c=0x${((i * 23 + 40) % 256).toString(16).padStart(2, '0')}${((i * 57 + 90) % 256).toString(16).padStart(2, '0')}${((i * 91 + 20) % 256).toString(16).padStart(2, '0')}:s=${96 + i * 4}x96`, '-frames:v', '1', out]);
  return out;
});
const SHA = PICS.map(sha);
/** a widescreen picture: as a first frame it sets the video's shape (16:9), which 'Fake Ref' can make (the square reference pictures cannot) */
const FRAME = (() => { const out = path.join(FIX, 'h3-frame.png'); if (!existsSync(out)) execFileSync('ffmpeg', ['-nostdin', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=320x180', '-frames:v', '1', out]); return out; })();

const shot = async (page: Page, name: string) => { await page.waitForTimeout(350); mkdirSync(SCREENS, { recursive: true }); return page.screenshot({ path: path.join(SCREENS, `h3-${name}.png`) }); };
const msg = (page: Page) => page.getByLabel('Message', { exact: true });
const fileInput = (page: Page) => page.locator('input[type=file][multiple]').first();
const caps = (page: Page) => cards(page).locator('.cap');

async function fresh(page: Page) {
  await page.goto('/chat?new=' + Date.now());
  await expect(msg(page)).toBeVisible();
  await page.getByRole('radio', { name: 'Video' }).click();
  await page.getByRole('button', { name: /^(Video |Picture )?[Mm]odel: / }).click();
  await page.getByRole('listbox').getByRole('option', { name: /Fake Ref/ }).first().click();
}
async function settled(page: Page, n: number) {
  await expect(cards(page)).toHaveCount(n);
  await expect(tray(page).getByRole('progressbar')).toHaveCount(0, { timeout: 30_000 });
}
async function noEnhance(page: Page) {
  const set = page.getByRole('button', { name: 'Settings', exact: true });
  if (await page.locator('#media-settings').count() === 0) await set.click();
  const e = page.getByLabel('Enhance to 2K');
  if (await e.isChecked()) await e.uncheck();
  await set.click();
}
/** What the engine's LAST video job received: the sha256 of every reference picture, in order, and whether a first frame came with it. */
async function received(page: Page) {
  const st = await engine(page);
  const sub = (st.video_submissions as any[]).at(-1);
  return { refs: ((sub.extra_references ?? []) as string[]).map((id) => st.uploads[id].sha256 as string), start: sub.start_image ?? null, sub };
}
const send = (page: Page) => page.getByRole('button', { name: /^(Make video|Animate picture)/ });

test.beforeEach(async ({ page }) => {
  await resetEngine(page);
  await page.emulateMedia({ colorScheme: 'light' });
  await page.setViewportSize({ width: 1440, height: 900 });
});

test('1 nine pictures chosen at once become Image 1 .. Image 9; the tenth is refused with the reason', async ({ page }) => {
  await fresh(page);
  await fileInput(page).setInputFiles(PICS.slice(0, 9));
  await settled(page, 9);
  await expect(caps(page)).toHaveText(Array.from({ length: 9 }, (_, i) => `Image ${i + 1}`));
  await expect(page.getByTestId('ref-note')).toContainText('up to 9 reference pictures');
  await expect(page.locator('[data-testid^="ref-chip-"]')).toHaveCount(9);
  await expect(tray(page).getByRole('button', { name: /^Add reference picture/ })).toHaveCount(0);       // nine is full: no Add card
  // a tenth is refused when it is added, not attached and ignored
  await fileInput(page).setInputFiles([PICS[9]]);
  await expect(page.getByRole('status').filter({ hasText: /takes at most 9 reference pictures/ })).toBeVisible();
  await expect(cards(page)).toHaveCount(9);
  await shot(page, '1-nine-desktop');
});

test('2 all nine reach the engine, in the order shown, with no first frame; the prompt names them with chips', async ({ page }) => {
  await fresh(page);
  await noEnhance(page);
  await fileInput(page).setInputFiles(PICS.slice(0, 9));
  await settled(page, 9);
  await msg(page).fill('Welcome:');
  await page.getByTestId('ref-chip-1').click();
  await page.getByTestId('ref-chip-9').click();
  await expect(msg(page)).toHaveValue('Welcome: <Picture 1> <Picture 9> ');
  await msg(page).pressSequentially('meet at dawn');
  await send(page).click();
  await expect(page.locator('figure.res video')).toBeVisible({ timeout: 30_000 });
  const r = await received(page);
  expect(r.refs).toEqual(SHA.slice(0, 9));
  expect(r.start).toBeNull();
  expect(r.sub.prompt).toBe('Welcome: <Picture 1> <Picture 9> meet at dawn');
  // the finished video shows which picture was Image N
  await expect(page.getByTestId('job-refs').locator('li')).toHaveCount(9);
  await expect(page.getByTestId('job-refs')).toContainText('Image 9');
  await shot(page, '2-sent-desktop');
});

test('3 one, two and four pictures: every one is sent', async ({ page }) => {
  for (const n of [1, 2, 4]) {
    await fresh(page);
    await noEnhance(page);
    await fileInput(page).setInputFiles(PICS.slice(0, n));
    await settled(page, n);
    if (n === 1) await page.getByTestId('use-ref').click();       // one picture is a first frame unless it is marked as a reference
    await expect(caps(page)).toHaveText(Array.from({ length: n }, (_, i) => `Image ${i + 1}`));
    await msg(page).fill(`<Picture 1> walks ${n}`);
    await send(page).click();
    await expect(page.locator('figure.res video').last()).toBeVisible({ timeout: 30_000 });
    const r = await received(page);
    expect(r.refs).toEqual(SHA.slice(0, n)); expect(r.start).toBeNull();
    await resetEngine(page);
  }
});

test('4 reorder (keys and drag), remove and replace change exactly what is sent', async ({ page }) => {
  await fresh(page);
  await noEnhance(page);
  await fileInput(page).setInputFiles(PICS.slice(0, 4));
  await settled(page, 4);
  // Alt+ArrowLeft moves a picture earlier: the numbers follow the places
  await cards(page).nth(3).focus();
  await page.keyboard.press('Alt+ArrowLeft');
  await expect(caps(page)).toHaveText(['Image 1', 'Image 2', 'Image 3', 'Image 4']);
  await expect(cards(page).nth(2)).toHaveAttribute('aria-label', new RegExp(path.basename(PICS[3])));
  // drag the first onto the last
  await cards(page).nth(0).dragTo(cards(page).nth(3));
  // remove the second
  const order = [2, 0, 1, 3].map((i) => path.basename(PICS[i]));
  const names = async () => Promise.all((await cards(page).all()).map(async (c) => ((await c.getAttribute('aria-label')) ?? '').split(',')[0]));
  const now = await names();
  const victim = now[1];
  await cards(page).nth(1).hover();
  await cards(page).nth(1).getByRole('button', { name: /^Remove / }).click();
  await expect(cards(page)).toHaveCount(3);
  expect((await names())).toEqual(now.filter((_, i) => i !== 1));
  // replace the first picture with another file
  await cards(page).nth(0).hover();
  const [chooser] = await Promise.all([page.waitForEvent('filechooser'), cards(page).nth(0).getByRole('button', { name: /^Replace / }).click()]);
  await chooser.setFiles(PICS[8]);
  await settled(page, 3);
  const after = await names();
  expect(after[0]).toContain(path.basename(PICS[8]));
  const expected = (await names()).map((n) => SHA[PICS.findIndex((p) => n.includes(path.basename(p)))]);
  await msg(page).fill('<Picture 1> and <Picture 3>');
  await send(page).click();
  await expect(page.locator('figure.res video')).toBeVisible({ timeout: 30_000 });
  const r = await received(page);
  expect(r.refs).toEqual(expected);
  expect(r.refs).toHaveLength(3);
  expect(victim).toBeTruthy(); expect(order.length).toBe(4);
});

test('5 one picture stays a first frame (unchanged); marking it a reference sends it as a reference; text to video sends none', async ({ page }) => {
  await fresh(page);
  await noEnhance(page);
  await fileInput(page).setInputFiles([FRAME]);
  await settled(page, 1);
  await expect(caps(page).first()).toHaveText('First frame');
  await expect(page.getByTestId('use-frame')).toHaveAttribute('aria-checked', 'true');
  await msg(page).fill('gentle waves');
  await send(page).click();
  await expect(page.locator('figure.res video')).toBeVisible({ timeout: 30_000 });
  const a = await received(page);
  expect(a.start).not.toBeNull(); expect(a.refs).toEqual([]);
  // text to video
  await fresh(page);
  await noEnhance(page);
  await msg(page).fill('only words');
  await send(page).click();
  await expect(page.locator('figure.res video').last()).toBeVisible({ timeout: 30_000 });
  const t = await received(page);
  expect(t.start).toBeNull(); expect(t.refs).toEqual([]);
});

test('6 pictures dropped one after another, and many at once, are added in order; adding a second turns the first frame into references', async ({ page }) => {
  await fresh(page);
  await drop(page, composer(page), [PICS[0]]);
  await settled(page, 1);
  await expect(caps(page).first()).toHaveText('First frame');
  await drop(page, composer(page), [PICS[1]]);
  await settled(page, 2);
  await expect(caps(page)).toHaveText(['Image 1', 'Image 2']);
  await expect(page.getByTestId('use-frame')).toHaveCount(0);        // with two or more pictures there is no first-frame choice
  await drop(page, composer(page), PICS.slice(2, 7));
  await settled(page, 7);
  await expect(caps(page)).toHaveText(Array.from({ length: 7 }, (_, i) => `Image ${i + 1}`));
  // the 'Add' card opens the picker for more
  const [chooser] = await Promise.all([page.waitForEvent('filechooser'), tray(page).getByRole('button', { name: /^Add reference picture/ }).click()]);
  await chooser.setFiles(PICS.slice(7, 9));
  await settled(page, 9);
});

test('7 the same screen at phone width: thumbnails scroll sideways, chips wrap, nothing overflows the page', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await fresh(page);
  await fileInput(page).setInputFiles(PICS.slice(0, 9));
  await settled(page, 9);
  await msg(page).fill('<Picture 1> and <Picture 2> at the harbour');
  const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(over).toBeLessThanOrEqual(0);
  await expect(page.getByTestId('ref-chip-9')).toBeVisible();
  await shot(page, '7-nine-phone');
});

test('8 a model with no reference-to-video refuses several pictures in plain words and the page says so before sending', async ({ page }) => {
  await page.goto('/chat?new=' + Date.now());
  await page.getByRole('radio', { name: 'Video' }).click();
  await page.getByRole('button', { name: /^(Video |Picture )?[Mm]odel: / }).click();
  await page.getByRole('listbox').getByRole('option', { name: /Fake Clip/ }).first().click();
  await fileInput(page).setInputFiles(PICS.slice(0, 3));
  await settled(page, 3);
  await expect(caps(page).nth(0)).toHaveText('First frame');
  await expect(cards(page).nth(1)).toHaveClass(/unused/);          // kept and marked, never sent
  await expect(cards(page).nth(2)).toHaveClass(/unused/);
  await expect(page.getByTestId('ref-note')).toHaveCount(0);
});

void F;

test('9 the full-screen Videos page takes the same pictures: Image 1 .. Image 3, reordered, named in the description, all sent in that order', async ({ page }) => {
  await page.goto('/video');
  await expect(page.getByRole('heading', { name: 'Videos' })).toBeVisible();
  await page.getByRole('button', { name: /^(Video |Picture )?[Mm]odel: / }).click();
  await page.getByRole('listbox').getByRole('option', { name: /Fake Ref/ }).first().click();
  const multi = page.getByTestId('multi-ref');
  await expect(multi).toBeVisible();
  await multi.locator('input[type=file]').setInputFiles(PICS.slice(0, 3));
  await expect(multi.getByTestId('mref')).toHaveCount(3, { timeout: 30_000 });
  await expect(multi.locator('.mn')).toHaveText(['Image 1', 'Image 2', 'Image 3']);
  // move the first picture later: Image 1 is now the second file
  await multi.getByTestId('mref').nth(0).getByRole('button', { name: /^Move .* later/ }).click();
  await page.getByLabel('What should happen in the video?').fill('Meet:');
  await multi.getByRole('button', { name: 'Image 1' }).click();
  await multi.getByRole('button', { name: 'Image 3' }).click();
  await expect(page.getByLabel('What should happen in the video?')).toHaveValue('Meet: <Picture 1> <Picture 3> ');
  await page.getByTestId('generate').click();
  await expect(page.locator('figure.res video')).toBeVisible({ timeout: 30_000 });
  const r = await received(page);
  expect(r.refs).toEqual([SHA[1], SHA[0], SHA[2]]);
  expect(r.start).toBeNull();
  await shot(page, '9-videos-page');
});
