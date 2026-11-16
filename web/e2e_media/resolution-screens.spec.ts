// Quality + Aspect ratio + Enhance to 2K on the Images and Videos screens, the conversation studio's composer and the result card, in real Chrome against the real Semechka server,
// the real database and disk, real ffmpeg (the pipeline in backend/semechka/media_post.py runs for real) and the engine double (fake_engine.py: a widescreen video model and a SeedVR2 profile).
//   MEDIA_E2E_ENGINE_PORT=8891 MEDIA_E2E_APP_PORT=8892 MEDIA_E2E_TMP=.e2e-resscr-tmp npx playwright test -c playwright.media.config.ts resolution-screens
import { test, expect, type Page } from '@playwright/test';
import path from 'node:path';
import { MP, TMP } from '../playwright.media.config';
import { fixtures, shot } from './helpers';

const F = fixtures();

test.use({ storageState: path.join(TMP, 'auth', 'owner.json') });
test.describe.configure({ mode: 'serial' });

const ENGINE = `http://127.0.0.1:${MP.engine}`;
async function model(page: Page, name: RegExp) {
  await page.getByRole('button', { name: /^(Video |Picture )?[Mm]odel: / }).click();
  await page.getByRole('listbox').getByRole('option', { name }).first().click();
}
const hold = (page: Page, on: boolean) => page.request.post(`${ENGINE}/__control/hold_upscale?on=${on ? 1 : 0}`);
const res = (page: Page) => page.getByTestId('resolution').first();
const note = (page: Page) => res(page).getByTestId('res-note');
const result = (page: Page) => page.getByRole('region', { name: 'Result' });
const both = async (page: Page, name: string, fn?: () => Promise<void>) => {
  for (const [w, h] of [[1440, 900], [390, 844]] as const) {
    await page.setViewportSize({ width: w, height: h });
    if (fn) await fn();
    await shot(page, `${name}-${w}`);
  }
};
async function noOverflow(page: Page) {
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
}

test('1 Images: Quality 1080p and Aspect ratio 16:9 are the defaults, 2K is off, and the sentence under them says honestly what is made and changes with every choice', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/image');
  await model(page, /Fake Turbo/);                                              // makes 768 px at most: 1080p is an enlargement and must say so
  const q = res(page).getByTestId('res-quality'), a = res(page).getByTestId('res-aspect');
  await expect(q).toHaveValue('1080p');
  await expect(a).toHaveValue('16:9');
  await expect(res(page).getByTestId('res-2k')).not.toBeChecked();
  expect(await q.locator('option').allTextContents()).toEqual(['768p', '1080p']);
  expect(await a.locator('option').allTextContents()).toEqual(['16:9 · Landscape', '9:16 · Portrait', '4:3 · Classic', '1:1 · Square']);
  await expect(note(page)).toContainText('1920×1080');
  await expect(note(page)).toContainText('AI upscaling');
  await expect(note(page)).not.toContainText('natively');
  const first = await note(page).textContent();
  await a.selectOption('1:1');
  await q.selectOption('768p');
  await expect(note(page)).toContainText('Made natively at 768×768');            // a size this model makes as it is
  await a.selectOption('4:3');
  await q.selectOption('1080p');
  await expect(note(page)).toContainText('1440×1080');
  await expect(note(page)).not.toContainText('natively');
  await res(page).getByTestId('res-2k').check();
  await expect(note(page)).toContainText('2K');
  await expect(note(page)).toContainText('1920×1440');
  expect(await note(page).textContent()).not.toBe(first);
  await res(page).getByTestId('res-2k').uncheck();
  await a.selectOption('16:9');
  await both(page, 'rs-1-image', async () => { await noOverflow(page); });
});

test('2 a shape the model cannot make is greyed out with the reason, and Generate says so instead of sending something else', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/video');
  await model(page, /Fake Clip/);                                                // widescreen sizes only: 16:9 and 9:16 are there, 4:3 and 1:1 are not
  const a = res(page).getByTestId('res-aspect');
  for (const v of ['16:9', '9:16']) await expect(a.locator(`option[value="${v}"]`)).toBeEnabled();
  for (const v of ['4:3', '1:1']) {
    await expect(a.locator(`option[value="${v}"]`)).toBeDisabled();
    expect(await a.locator(`option[value="${v}"]`).getAttribute('title')).toMatch(/cannot make/);
  }
  await model(page, /Fake Narrow/);                                             // 512×320 and 320×512 only: none of the four shapes
  for (const v of ['16:9', '9:16', '4:3', '1:1']) {
    const o = a.locator(`option[value="${v}"]`);
    await expect(o).toBeDisabled();
    expect(await o.getAttribute('title')).toMatch(/cannot make/);
  }
  await page.getByLabel('What should happen in the video?').fill('waves');
  await expect(page.getByTestId('generate')).toBeDisabled();
  await expect(page.locator('#st-why')).toContainText(/cannot make/);
  await shot(page, 'rs-2-video-unsupported-1440');
  await model(page, /Fake Wide/);                                                // every shape is there again
  for (const v of ['16:9', '9:16', '4:3', '1:1']) await expect(a.locator(`option[value="${v}"]`)).toBeEnabled();
  await expect(page.getByTestId('generate')).toBeEnabled();
});

test('3 the request carries quality, aspect and enhance_2k and no raw width or height', async ({ page }) => {
  await page.goto('/image');
  await model(page, /FLUX\.2 klein/);
  await page.getByLabel('What should the picture show?').fill('a lighthouse at dusk');
  await res(page).getByTestId('res-aspect').selectOption('9:16');
  await res(page).getByTestId('res-2k').check();
  const req = page.waitForRequest((r) => r.url().endsWith('/api/media/jobs') && r.method() === 'POST');
  await page.getByTestId('generate').click();
  const body = (await req).postDataJSON();
  expect(body).toMatchObject({ kind: 'image', quality: '1080p', aspect: '9:16', enhance_2k: true });
  expect(body).not.toHaveProperty('width');
  expect(body).not.toHaveProperty('height');
  await expect(result(page).locator('figure.res').first()).toBeVisible({ timeout: 90_000 });
});

test('4 a finished video: the file asked for first, a 2K copy and the original, each with its real size, how it was made and a download', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await hold(page, true);
  await page.goto('/video');
  await model(page, /Fake Wide/);
  await page.getByLabel('What should happen in the video?').fill('a boat drifts down a street');
  await res(page).getByTestId('res-2k').check();
  await page.getByTestId('generate').click();
  const card = result(page).locator('.mcard');
  await expect(card.locator('.stages li.on')).toHaveText('Enhancing resolution', { timeout: 90_000 });
  await expect(card.locator('.stages li')).toHaveText(['Generating', 'Enhancing resolution', 'Finalizing']);
  await expect(card.getByRole('button', { name: 'Stop enhancing' })).toBeVisible();
  await expect(card).toContainText('The original is ready below');
  await expect(card.getByRole('status').first()).toContainText(/Enhancing resolution|Upscaling/);
  await both(page, 'rs-4-video-enhancing');
  await page.setViewportSize({ width: 1440, height: 900 });
  await hold(page, false);
  const radios = card.getByRole('radiogroup', { name: 'Which file' }).getByRole('radio');
  await expect.poll(async () => (await (await page.request.get('/api/media/jobs?kind=video')).json())[0].status, { timeout: 90_000 }).toBe('completed');
  const done = (await (await page.request.get('/api/media/jobs?kind=video')).json())[0];
  await expect(radios).toHaveCount(3, { timeout: 90_000 });
  expect(await radios.allTextContents()).toEqual(['1080p · 1920×1080', '2K · 2560×1440', 'Original · 1376×768']);
  await expect(radios.nth(0)).toHaveAttribute('aria-checked', 'true');
  const how = card.getByTestId('how-made');
  await expect(how).toContainText('Made at 1376×768, then enlarged with SeedVR2 AI upscaling');
  await expect(card.locator('video')).toHaveAttribute('width', '1920');
  await expect(card.getByRole('link', { name: /Download/ })).toHaveAttribute('href', /\/api\/media\/assets\/ma_[0-9a-f]+\/content\?download=true/);
  await shot(page, 'rs-4-video-variants-1440');
  await radios.nth(1).click();
  await expect(radios.nth(1)).toHaveAttribute('aria-checked', 'true');
  await expect(how).toContainText('enlarged with SeedVR2 AI upscaling');
  await expect(card.locator('video')).toHaveAttribute('width', '2560');
  await radios.nth(2).click();
  await expect(how).toContainText("model’s own result");
  await expect(card.locator('video')).toHaveAttribute('width', '1376');
  // the 2K file is a real 2560×1440 video the server made, not a claim
  const j = (await (await page.request.get('/api/media/jobs?kind=video')).json())[0];
  const k = j.assets.find((x: any) => x.params?.res?.variant === 'enhanced_2k');
  expect([k.width, k.height]).toEqual([2560, 1440]);
  await page.setViewportSize({ width: 390, height: 844 });
  await radios.nth(0).click();
  await noOverflow(page);
  await shot(page, 'rs-4-video-variants-390');
});

test('5 pictures: AI upscaling that is not set up is said plainly, the size asked for is still made by resizing and labelled so', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/image');
  await model(page, /Fake Turbo/);
  await page.getByLabel('What should the picture show?').fill('a red bicycle');
  await page.getByTestId('generate').click();
  const card = result(page).locator('.mcard');
  await expect(card.locator('figure.res').first()).toBeVisible({ timeout: 90_000 });
  const radios = card.getByRole('radiogroup', { name: 'Which file' }).getByRole('radio');
  await expect(radios).toHaveCount(2, { timeout: 60_000 });
  expect(await radios.allTextContents()).toEqual(['1080p · 1920×1080', 'Original · 768×432']);
  await expect(card.getByTestId('how-made')).toContainText('resized (no new detail)');     // never called AI when it was not
  await expect(card.locator('.warnline')).toContainText('AI enhancement failed');
  await both(page, 'rs-5-image-result', async () => { await noOverflow(page); });
});

test('6 the conversation studio composer: the same picker in the picture and video settings, 44 px targets on a phone, Generate off with the reason on a shape the model lacks', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/experimental/studio?new=' + Date.now());
  await page.getByRole('radio', { name: 'Video' }).click();
  await model(page, /Fake Wide/);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  await expect(res(page)).toBeVisible();
  await expect(res(page).getByTestId('res-quality')).toHaveValue('1080p');
  await expect(res(page).getByTestId('res-aspect')).toHaveValue('16:9');
  await shot(page, 'rs-6-composer-1440');
  await page.getByRole('radio', { name: 'Picture' }).click();
  await model(page, /FLUX\.2 klein/);
  await expect(res(page)).toBeVisible();
  await page.getByRole('radio', { name: 'Video' }).click();
  await model(page, /Fake Narrow/);
  await expect(res(page).locator('option[value="16:9"]')).toBeDisabled();
  await page.getByLabel('Message', { exact: true }).fill('waves');
  await expect(page.getByRole('button', { name: /^Send|Generate|Make/ }).first()).toBeDisabled();
  await page.setViewportSize({ width: 390, height: 844 });
  for (const sel of ['[data-testid=res-quality]', '[data-testid=res-aspect]']) expect((await res(page).locator(sel).boundingBox())!.height).toBeGreaterThanOrEqual(44);
  await noOverflow(page);
  await shot(page, 'rs-6-composer-unsupported-390');
});

test('7 dark theme: the picker and the result card read the same', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.addInitScript(() => { try { localStorage.setItem('sem.theme', 'dark'); } catch { /* storage unavailable */ } });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/video');
  await model(page, /Fake Wide/);
  await res(page).getByTestId('res-2k').check();
  await shot(page, 'rs-7-dark-picker-1440');
  await page.getByLabel('What should happen in the video?').fill('a boat drifts down a street');
  await page.getByTestId('generate').click();
  await expect(result(page).getByRole('radiogroup', { name: 'Which file' })).toBeVisible({ timeout: 120_000 });
  await shot(page, 'rs-7-dark-result-1440');
});

test('8 a picture to edit sets the starting shape to its own, until the person chooses another: nothing is trimmed or extended by surprise', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/image');
  await model(page, /FLUX\.2 klein/);
  const a = res(page).getByTestId('res-aspect');
  await expect(a).toHaveValue('16:9');
  await page.locator('input[type=file]').setInputFiles(F.a);                       // 600×600
  await expect(a).toHaveValue('1:1', { timeout: 30_000 });
  await a.selectOption('4:3');
  await page.locator('input[type=file]').setInputFiles(F.b);                       // 500×700: would be 9:16, but the person chose
  await expect(page.getByText(/portrait-b/).first()).toBeVisible({ timeout: 30_000 });
  await expect(a).toHaveValue('4:3');
});
