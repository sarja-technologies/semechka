// Phase 1 Chat video-generation settings: no permanently visible Duration strip beneath the composer, all settings
// inside the sliders/settings panel beside Video, direct numeric duration input, Quality / Resolution / Aspect ratio /
// Enhance to 2K, collapsed Advanced section (steps, seed, guidance, negative prompt, fps), model-aware switching,
// persistence across navigation, and end-to-end parameter delivery into the real backend job.
//
//   MEDIA_E2E_ENGINE_PORT=8951 MEDIA_E2E_APP_PORT=8952 MEDIA_E2E_TMP=.e2e-vset-tmp npx playwright test -c playwright.media.config.ts video-settings
import { test, expect, type Page } from '@playwright/test';
import path from 'node:path';
import { TMP } from '../playwright.media.config';
import { resetEngine } from './helpers';

test.use({ storageState: path.join(TMP, 'auth', 'owner.json'), actionTimeout: 15_000 });
test.describe.configure({ mode: 'serial' });

const msg = (page: Page) => page.getByLabel('Message', { exact: true });
const settingsBtn = (page: Page) => page.getByRole('button', { name: 'Settings', exact: true });

async function pickVideoModel(page: Page, name: RegExp) {
  await page.getByRole('button', { name: /^Video model: / }).click();
  await page.getByRole('listbox').getByRole('option', { name }).first().click();
}

test.beforeEach(async ({ page }) => {
  await resetEngine(page);
  await page.setViewportSize({ width: 1440, height: 900 });
});

test('1 no permanently visible Duration strip beneath composer; video settings open from the sliders icon with collapsed Advanced', async ({ page }) => {
  await page.goto('/chat?new=' + Date.now());
  await page.getByRole('radio', { name: 'Video' }).click();
  await pickVideoModel(page, /Fake Wide/);

  // Nothing permanently visible beneath the composer: no duration section, no fixed increment buttons
  await expect(page.locator('#media-settings')).toHaveCount(0);
  await expect(page.getByTestId('duration')).toHaveCount(0);
  await expect(page.getByTestId('duration-input')).toHaveCount(0);
  await expect(page.getByRole('radiogroup', { name: /Duration/i })).toHaveCount(0);

  // Open settings via the existing sliders icon beside Video
  await expect(settingsBtn(page)).toBeVisible();
  await settingsBtn(page).click();
  const panel = page.locator('#media-settings');
  await expect(panel).toBeVisible();

  // Direct numeric duration input (no chip buttons, no range slider)
  const dur = panel.getByTestId('duration-input');
  await expect(dur).toBeVisible();
  await expect(dur).toHaveAttribute('type', 'number');
  await expect(panel.getByRole('radiogroup', { name: /Duration/i })).toHaveCount(0);
  await expect(panel.locator('input[type="range"]')).toHaveCount(0);

  // Primary controls: Quality, Aspect ratio, Resolution (Enhance to 2K is inside collapsed Advanced)
  await expect(panel.getByTestId('res-quality')).toHaveValue('1080p');
  await expect(panel.getByTestId('res-aspect')).toHaveValue('16:9');
  await expect(panel.getByTestId('video-resolution')).toBeVisible();

  // Advanced section exists and is collapsed by default
  const adv = panel.getByTestId('video-advanced');
  await expect(adv).toBeVisible();
  await expect(adv).not.toHaveAttribute('open', '');
  await expect(panel.getByTestId('res-2k')).toBeHidden();
  await expect(panel.getByTestId('video-steps')).toBeHidden();
  await expect(panel.getByTestId('video-guidance')).toBeHidden();
  await expect(panel.getByTestId('video-seed')).toBeHidden();

  // Expanding Advanced reveals Enhance to 2K and technical controls supported by Fake Wide
  await adv.locator('summary').click();
  await expect(adv).toHaveAttribute('open', '');
  await expect(panel.getByTestId('res-2k')).toBeVisible();
  await expect(panel.getByTestId('res-2k')).not.toBeChecked();
  await expect(panel.getByTestId('video-steps')).toBeVisible();
  await expect(panel.getByTestId('video-guidance')).toBeVisible();
  await expect(panel.getByTestId('video-seed')).toBeVisible();
  await expect(panel.getByTestId('video-negative')).toHaveCount(0);
  await expect(panel.getByTestId('video-fps')).toHaveCount(0);
});

test('2 settings are model-aware and persist across normal navigation and reload', async ({ page }) => {
  await page.goto('/chat?new=' + Date.now());
  await page.getByRole('radio', { name: 'Video' }).click();
  await pickVideoModel(page, /Fake Wide/);
  await settingsBtn(page).click();

  const panel = page.locator('#media-settings');
  // Set duration, quality, aspect, enhance 2K, and advanced controls on Fake Wide
  await panel.getByTestId('duration-input').fill('3');
  await panel.getByTestId('duration-input').blur();
  await expect(panel.getByTestId('duration-note')).toContainText('Will make 3.04 s');
  await panel.getByTestId('res-quality').selectOption('768p');
  await panel.getByTestId('res-aspect').selectOption('4:3');
  await panel.getByTestId('video-advanced').locator('summary').click();
  await panel.getByTestId('res-2k').check();
  await panel.getByTestId('video-steps').fill('16');
  await panel.getByTestId('video-guidance').fill('3.5');
  await panel.getByTestId('video-seed').fill('4242');
  await expect(panel.getByTestId('video-advanced-count')).toContainText('4 set');

  // Switch to Fake Clip (no 4:3 support; HAS negative_prompt and configurable fps; shorter max duration 3.06 s)
  await pickVideoModel(page, /Fake Clip/);
  await expect(panel.getByTestId('res-aspect')).toHaveValue('16:9');
  await expect(panel.getByTestId('res-aspect').locator('option[value="4:3"]')).toBeDisabled();
  await expect(panel.getByTestId('video-negative')).toBeVisible();
  await expect(panel.getByTestId('video-fps')).toBeVisible();
  await expect(panel.getByTestId('video-seed')).toHaveValue('4242');

  // Switch back to Fake Wide -> its per-model overrides (steps, guidance) return intact
  await pickVideoModel(page, /Fake Wide/);
  await expect(panel.getByTestId('video-steps')).toHaveValue('16');
  await expect(panel.getByTestId('video-guidance')).toHaveValue('3.5');
  await expect(panel.getByTestId('video-negative')).toHaveCount(0);

  // Navigate away to Experiments and come back to Chat: settings persist
  await page.getByRole('link', { name: 'Experiments' }).first().click();
  await expect(page).toHaveURL(/\/experimental/);
  await page.getByRole('link', { name: 'Chat' }).first().click();
  await expect(page).toHaveURL(/\/chat/);
  await page.getByRole('radio', { name: 'Video' }).click();
  await pickVideoModel(page, /Fake Wide/);
  await settingsBtn(page).click();

  await expect(panel.getByTestId('duration-input')).toHaveValue('3.04');
  await expect(panel.getByTestId('res-quality')).toHaveValue('768p');
  await panel.getByTestId('video-advanced').locator('summary').click();
  await expect(panel.getByTestId('res-2k')).toBeChecked();
  await expect(panel.getByTestId('video-steps')).toHaveValue('16');
  await expect(panel.getByTestId('video-guidance')).toHaveValue('3.5');
  await expect(panel.getByTestId('video-seed')).toHaveValue('4242');

  // Reload page: settings still persist
  await page.reload();
  await page.getByRole('radio', { name: 'Video' }).click();
  await pickVideoModel(page, /Fake Wide/);
  await settingsBtn(page).click();
  await expect(panel.getByTestId('res-quality')).toHaveValue('768p');
  await panel.getByTestId('video-advanced').locator('summary').click();
  await expect(panel.getByTestId('res-2k')).toBeChecked();
});

test('3 generation actually sends and applies selected duration, quality, aspect, resolution, steps, guidance and seed', async ({ page }) => {
  await page.goto('/chat?new=' + Date.now());
  await page.getByRole('radio', { name: 'Video' }).click();
  await pickVideoModel(page, /Fake Wide/);
  await settingsBtn(page).click();

  const panel = page.locator('#media-settings');
  await panel.getByTestId('duration-input').fill('2');
  await panel.getByTestId('duration-input').blur();
  await panel.getByTestId('res-quality').selectOption('768p');
  await panel.getByTestId('res-aspect').selectOption('16:9');
  await panel.getByTestId('video-advanced').locator('summary').click();
  if (await panel.getByTestId('res-2k').isChecked()) await panel.getByTestId('res-2k').uncheck();
  await panel.getByTestId('video-steps').fill('12');
  await panel.getByTestId('video-guidance').fill('2.5');
  await panel.getByTestId('video-seed').fill('777');

  const reqPromise = page.waitForRequest((r) => /\/api\/chat\/conversations\/[^/]+\/generate$/.test(r.url()) && r.method() === 'POST');
  await msg(page).fill('ocean waves at golden hour');
  await page.getByRole('button', { name: /^Make video/ }).click();

  const sentBody = (await reqPromise).postDataJSON();
  expect(sentBody.operation).toBe('video');
  expect(sentBody.media).toMatchObject({
    quality: '768p',
    aspect: '16:9',
    seconds: 2.0417,
    steps: 12,
    guidance: 2.5,
    seed: 777
  });
  expect(sentBody.media).not.toHaveProperty('width');
  expect(sentBody.media).not.toHaveProperty('height');

  await expect(page.locator('.mcard video').first()).toBeVisible({ timeout: 90_000 });

  // Verify the backend stored & applied the exact values on the MediaJob
  const jobs = await (await page.request.get('/api/media/jobs?kind=video')).json();
  const latest = jobs[0];
  expect(latest.params.frames).toBe(49);
  expect(latest.params.fps).toBe(24);
  expect(latest.params.steps).toBe(12);
  expect(latest.params.guidance).toBe(2.5);
  expect(latest.params.seed).toBe(777);
  expect(latest.params.res.quality).toBe('768p');
  expect(latest.params.res.aspect).toBe('16:9');

  // Now test explicit native resolution (no upscaling)
  await panel.getByTestId('video-resolution').selectOption('1376x768');
  await expect(panel.getByTestId('res-note')).toContainText('Generated natively at 1376×768');
  const req2Promise = page.waitForRequest((r) => /\/api\/chat\/conversations\/[^/]+\/generate$/.test(r.url()) && r.method() === 'POST');
  await msg(page).fill('calm lake at dawn');
  await page.getByRole('button', { name: /^Make video/ }).click();
  const sentBody2 = (await req2Promise).postDataJSON();
  expect(sentBody2.media).toMatchObject({ width: 1376, height: 768, seconds: 2.0417, steps: 12, guidance: 2.5, seed: 777 });
  expect(sentBody2.media).not.toHaveProperty('quality');
  await expect(page.locator('.mcard video')).toHaveCount(2, { timeout: 90_000 });
});
