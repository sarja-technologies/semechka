// The Images screen on a REAL instance with the real GPU: no video or resolution controls, the request is only the picture's own fields, the picture shown is the file
// the engine made, and Upscale is a separate manual action. Screenshots are the acceptance evidence.
//   STAGING_URL=http://192.168.20.193:8790 STAGING_EMAIL=... STAGING_PW=... STAGING_OUT=~/img-staging-out npx playwright test -c playwright.staging.config.ts staging/image-pipeline
import { test, expect, type Request } from '@playwright/test';
import path from 'node:path';

const OUT = process.env.STAGING_OUT ?? '.';
test.use({ storageState: path.join(OUT, 'staging-owner.json') });
const FOREIGN = ['quality', 'aspect', 'enhance_2k', 'seconds', 'frames', 'fps', 'output_fps', 'prompt_override', 'media_attachments', 'upscale', 'sharpen', 'finish'];

test('Images on the real engine: native picture, only picture fields sent, manual upscale; Videos keeps its own settings', async ({ page }) => {
  for (const [w, h, n] of [[1440, 900, '1440'], [390, 844, '390']] as const) {
    await page.setViewportSize({ width: w, height: h });
    await page.goto('/image');
    await expect(page.getByRole('form', { name: 'Make a picture' })).toBeVisible();
    await page.screenshot({ path: path.join(OUT, `staging-image-${n}.png`), fullPage: true });
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/image');
  const f = page.getByRole('form', { name: 'Make a picture' });
  for (const id of ['res-quality', 'res-aspect', 'res-2k', 'video-settings-toggle']) await expect(page.getByTestId(id)).toHaveCount(0);
  expect(await f.innerText()).not.toMatch(/\b(FPS|frame rate|duration|motion|interpolat|enhance|2K)\b/i);
  // z-image-turbo is fast; pick it by name
  await page.getByRole('button', { name: /^Picture model: / }).click();
  await page.getByRole('listbox').getByRole('option', { name: new RegExp(process.env.STAGING_MODEL ?? 'Z-Image Turbo', 'i') }).first().click();
  await f.getByLabel('What should the picture show?').fill('an out-of-focus photo of a market stall at dusk, heavy noise, soft focus');
  await f.getByRole('radio', { name: '16:9' }).click();
  const posts: Request[] = [];
  page.on('request', (r) => { if (r.method() === 'POST' && /\/api\/media\/(image-)?jobs$/.test(r.url())) posts.push(r); });
  await page.getByTestId('generate').click();
  const res = page.getByRole('region', { name: 'Result' });
  await expect(res.getByRole('img').first()).toBeVisible({ timeout: 300_000 });
  expect(posts.length).toBe(1);
  const body = posts[0].postDataJSON();
  for (const k of FOREIGN) expect(body, k).not.toHaveProperty(k);
  expect(body).toMatchObject({ kind: 'image', prompt: 'an out-of-focus photo of a market stall at dusk, heavy noise, soft focus' });
  expect(body.width / body.height).toBeCloseTo(16 / 9, 1);
  expect(await res.innerText()).not.toMatch(/Original|2K|Enhancing|Interpolating|Encoding/);
  await page.screenshot({ path: path.join(OUT, 'staging-image-result-1440.png'), fullPage: true });
  const j = (await (await page.request.get('/api/media/jobs?kind=image')).json())[0];
  expect(j.assets.length).toBe(1);
  expect(j.params?.res).toBeUndefined();
  // upscaling: nothing happened by itself; pressing it makes a NEW larger copy
  const before = (await (await page.request.get('/api/media/jobs?kind=image')).json()).length;
  await page.getByTestId('image-upscale-open').click();
  await page.getByRole('radio', { name: /^2×/ }).click();
  await page.screenshot({ path: path.join(OUT, 'staging-image-upscale-1440.png'), fullPage: true });
  await page.getByTestId('image-upscale-go').click();
  await expect(page.getByTestId('image-upscale-result')).toBeVisible({ timeout: 120_000 });
  expect((await (await page.request.get('/api/media/jobs?kind=image')).json()).length).toBe(before);
  const posted = await page.evaluate(() => performance.getEntriesByType('resource').map((e) => e.name).filter((n) => /upscale/.test(n)));
  expect(posted.length).toBeGreaterThanOrEqual(1);
  const thumb = page.getByTestId('image-upscale-result').getByRole('img');
  await expect.poll(() => thumb.evaluate((i: HTMLImageElement) => i.complete && i.naturalWidth), { timeout: 60_000 }).toBe(2720);    // the larger copy really loads, at the size asked for
  await expect.poll(() => page.getByRole('region', { name: 'Result' }).getByRole('img').first().evaluate((i: HTMLImageElement) => i.complete && i.naturalWidth)).toBe(1360);   // and the original is the size the model made
  await page.screenshot({ path: path.join(OUT, 'staging-image-upscaled-1440.png'), fullPage: true });
  // Videos keep their own settings
  await page.goto('/video');
  await expect(page.getByRole('form', { name: 'Make a video' })).toBeVisible();
  await page.getByTestId('video-settings-toggle').click();
  await expect(page.getByTestId('res-quality')).toBeVisible();
  await page.screenshot({ path: path.join(OUT, 'staging-video-1440.png'), fullPage: true });
});
