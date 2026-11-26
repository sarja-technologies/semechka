// Quality + Aspect ratio + Enhance to 2K on the VIDEOS screen, the conversation studio's composer (video mode) and the video result card (pictures have none of this: see image-pipeline.spec.ts), in real Chrome against the real Semechka server,
// the real database and disk, real ffmpeg (the pipeline in backend/semechka/media_post.py runs for real) and the engine double (fake_engine.py: a widescreen video model and a SeedVR2 profile).
//   MEDIA_E2E_ENGINE_PORT=8891 MEDIA_E2E_APP_PORT=8892 MEDIA_E2E_TMP=.e2e-resscr-tmp npx playwright test -c playwright.media.config.ts resolution-screens
import { test, expect, type Page } from '@playwright/test';
import path from 'node:path';
import { MP, TMP } from '../playwright.media.config';
import { shot } from './helpers';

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
  await expect(how).toContainText('Made at 1376×768, then enlarged with AI upscaling');
  await expect(card.locator('video')).toHaveAttribute('width', '1920');
  await expect(card.getByRole('link', { name: /Download/ })).toHaveAttribute('href', /\/api\/media\/assets\/ma_[0-9a-f]+\/content\?download=true/);
  await shot(page, 'rs-4-video-variants-1440');
  await radios.nth(1).click();
  await expect(radios.nth(1)).toHaveAttribute('aria-checked', 'true');
  await expect(how).toContainText('enlarged with AI upscaling');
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

test('6 the conversation studio composer: the picker in the video settings (none for pictures), 44 px targets on a phone, Generate off with the reason on a shape the model lacks', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/chat?new=' + Date.now());
  await page.getByRole('radio', { name: 'Video' }).click();
  await model(page, /Fake Wide/);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  await expect(res(page)).toBeVisible();
  await expect(res(page).getByTestId('res-quality')).toHaveValue('1080p');
  await expect(res(page).getByTestId('res-aspect')).toHaveValue('16:9');
  await shot(page, 'rs-6-composer-1440');
  await page.getByRole('radio', { name: 'Picture' }).click();
  await model(page, /FLUX\.2 klein/);
  await expect(res(page)).toHaveCount(0);                                        // pictures have no quality tier: the sizes are the model's own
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

