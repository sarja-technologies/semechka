// Pictures and videos are separate pipelines. This spec proves it in real Chrome against the real Semechka server, database, disk and ffmpeg, with the engine double:
//   * the Images screen has no Quality, Aspect ratio, "Enhance to 2K", length, frame-rate or motion control; its shapes and sizes are the model's own;
//   * the request it sends carries only the picture's own fields (size, seed and the settings the model publishes), never a video or post-processing field;
//   * the settings offered follow the chosen model;
//   * the stored picture is byte for byte the file the engine returned, with no Original/2K switch and no stages;
//   * making it larger is a separate, manual action that saves a NEW picture and leaves the original alone, with sharpening off unless switched on;
//   * the Videos screen, the Chat composer's picture mode and Imajutsu behave as described.
//   MEDIA_E2E_ENGINE_PORT=8971 MEDIA_E2E_APP_PORT=8972 MEDIA_E2E_TMP=.e2e-img-tmp npx playwright test -c playwright.media.config.ts image-pipeline
import { test, expect, type Page, type Request } from '@playwright/test';
import path from 'node:path';
import { createHash } from 'node:crypto';
import { MP, TMP } from '../playwright.media.config';
import { fixtures, shot } from './helpers';

const F = fixtures();

test.use({ storageState: path.join(TMP, 'auth', 'owner.json') });

const ENGINE = `http://127.0.0.1:${MP.engine}`;
const FOREIGN = ['quality', 'aspect', 'enhance_2k', 'seconds', 'frames', 'fps', 'output_fps', 'prompt_override', 'media_attachments', 'upscale', 'sharpen', 'finish'];
const sha = (b: Buffer) => createHash('sha256').update(b).digest('hex');
const sha256Of = async (page: Page, id: string) => sha(Buffer.from(await (await page.request.get(`/api/media/assets/${id}/content`)).body()));

async function model(page: Page, name: RegExp) {
  await page.getByRole('button', { name: /^(Video |Picture )?[Mm]odel: / }).click();
  await page.getByRole('listbox').getByRole('option', { name }).first().click();
}
const options = async (page: Page) => (await (await page.request.get('/api/media/options?kind=image')).json()) as { resolution: unknown; models: any[] };
const optionsOf = async (page: Page, alias: RegExp) => (await options(page)).models.find((m) => alias.test(m.display_name ?? m.alias));
const form = (page: Page) => page.getByRole('form', { name: 'Make a picture' });
const result = (page: Page) => page.getByRole('region', { name: 'Result' });
const engineState = async (page: Page) => (await page.request.get(`${ENGINE}/__state`)).json();
const lastPlain = async (page: Page) => { const s = await engineState(page); return s.plain_images[s.plain_images.length - 1]; };
const overflow = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
const jobs = async (page: Page) => (await (await page.request.get('/api/media/jobs?kind=image')).json()) as any[];
function posted(page: Page, url: RegExp) {
  const out: Request[] = [];
  page.on('request', (r) => { if (r.method() === 'POST' && url.test(r.url())) out.push(r); });
  return out;
}

// the engine double is not reset between tests: a reset restarts its job numbers while Semechka still follows earlier jobs, and the old ids would collide with the new ones
test.beforeEach(async ({ page }) => { await page.setViewportSize({ width: 1440, height: 900 }); });

test('1 Images: no quality, aspect ratio, 2K, length, frame rate or motion control; the shapes and sizes are the model\'s own', async ({ page }) => {
  const o = await options(page);
  expect(o.resolution).toBeNull();                                                       // the server publishes no quality tiers for pictures
  for (const m of o.models) { expect(m.resolution).toBeNull(); expect(m.duration).toBeUndefined(); }
  await page.goto('/image');
  await model(page, /Fake Turbo/);
  const f = form(page);
  await expect(f.getByLabel('What should the picture show?')).toBeVisible();
  await expect(page.getByTestId('resolution')).toHaveCount(0);
  for (const id of ['res-quality', 'res-aspect', 'res-2k', 'video-settings-toggle', 'duration-input']) await expect(page.getByTestId(id)).toHaveCount(0);
  await expect(page.getByText('Enhance to 2K')).toHaveCount(0);
  expect((await f.innerText())).not.toMatch(/\b(FPS|frame rate|duration|length|motion|interpolat|enhance|upscal|2K)\b/i);
  // the shapes are exactly the shapes the model publishes, in order, each with its real size
  const fake = await optionsOf(page, /Fake Turbo/);
  const sizes = fake.image.sizes.sizes as { w: number; h: number; ratio: string; tier: string }[];
  const ratios = [...new Set(sizes.map((s) => s.ratio))];
  const radios = page.getByTestId('image-size').getByRole('radio');
  expect(await radios.allTextContents()).toEqual(ratios);
  const first = ratios[0];
  const same = sizes.filter((s) => s.ratio === first);
  if (same.length > 1) expect(await page.getByTestId('image-size').getByLabel('Size').locator('option').allTextContents()).toEqual(same.map((s) => `${s.w} × ${s.h}${s.tier === 'large' ? ' (larger)' : ''}`));
  else await expect(page.getByTestId('image-size-note')).toContainText(`${same[0].w} × ${same[0].h}`);
  await shot(page, 'ip-1-image-1440');
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  const small: string[] = [];
  for (const b of await page.locator('[data-testid=image-size] button, [data-testid=image-size] select, [data-testid=image-settings] summary, [data-testid=generate]').all()) {
    const bb = await b.boundingBox(); if (bb && bb.height < 43.5) small.push(`${(await b.innerText()).slice(0, 20)} ${Math.round(bb.height)}`);
  }
  expect(small, 'targets below 44 px').toEqual([]);
  await shot(page, 'ip-1-image-390');
});

test('2 the request carries only the picture\'s own fields: prompt, model, size, seed and settings the model publishes', async ({ page }) => {
  await page.goto('/image');
  await model(page, /Fake Turbo/);
  const fake = await optionsOf(page, /Fake Turbo/);
  const sizes = fake.image.sizes.sizes as { w: number; h: number; ratio: string }[];
  const target = sizes.find((s) => s.ratio === '4:3') ?? sizes[1];
  await page.getByTestId('image-size').getByRole('radio', { name: target.ratio, exact: true }).click();
  await page.getByLabel('What should the picture show?').fill('an out-of-focus street at night, heavy film grain, motion blur');
  await page.getByTestId('image-settings').locator('summary').click();
  await page.getByLabel('Seed').fill('7');
  const req = page.waitForRequest((r) => r.url().endsWith('/api/media/jobs') && r.method() === 'POST');
  await page.getByTestId('generate').click();
  const body = (await req).postDataJSON();
  expect(body).toMatchObject({ kind: 'image', model_id: fake.id, prompt: 'an out-of-focus street at night, heavy film grain, motion blur', seed: 7 });
  expect(body.width).toBeGreaterThan(0);
  expect(body.width / body.height).toBeCloseTo(4 / 3, 1);
  for (const k of FOREIGN) expect(body, `${k} must not be sent for a picture`).not.toHaveProperty(k);
  const allowed = new Set(['kind', 'model_id', 'prompt', 'save', 'width', 'height', 'seed', 'negative_prompt', 'steps', 'guidance', 'scheduler', 'speed']);
  expect(Object.keys(body).filter((k) => !allowed.has(k))).toEqual([]);
  await expect(result(page).locator('figure.res').first()).toBeVisible({ timeout: 90_000 });
  // what the engine was asked for is the same, word for word, with no invented negative prompt
  const sub = await lastPlain(page);
  expect(sub.simple).toMatchObject({ width: body.width, height: body.height, seed: 7, prompt: 'an out-of-focus street at night, heavy film grain, motion blur' });
  expect(sub.simple.negative_prompt ?? '').toBe('');
  for (const k of FOREIGN) expect(sub.simple).not.toHaveProperty(k);
});

test('3 the picture is stored exactly as the engine returned it: same bytes, same size, no Original/2K switch, no stages', async ({ page }) => {
  await page.goto('/image');
  await model(page, /Fake Turbo/);
  await page.getByLabel('What should the picture show?').fill('a red bicycle, slightly out of focus');
  await page.getByTestId('generate').click();
  const card = result(page).locator('.mcard');
  await expect(card.locator('figure.res').first()).toBeVisible({ timeout: 90_000 });
  await expect(card.getByRole('radiogroup', { name: 'Which file' })).toHaveCount(0);
  await expect(card.locator('.stages')).toHaveCount(0);
  await expect(card.getByTestId('how-made')).toHaveCount(0);
  await expect(card.locator('figure.res')).toHaveCount(1);
  const j = (await jobs(page))[0];
  expect(j.status).toBe('completed');
  expect(j.params?.res).toBeUndefined();
  expect(j.stage ?? null).toBeNull();
  expect(j.assets).toHaveLength(1);
  const a = j.assets[0];
  expect(a.params?.res).toBeUndefined();
  const eng = await lastPlain(page);
  expect([a.width, a.height]).toEqual([eng.simple.width, eng.simple.height]);
  expect(await sha256Of(page, a.id)).toBe(eng.file_sha256);                           // byte for byte
  await expect(card.locator('img').first()).toHaveAttribute('width', String(a.width));
  await shot(page, 'ip-3-result-1440');
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await shot(page, 'ip-3-result-390');
});

test('4 the settings offered follow the chosen model', async ({ page }) => {
  const turbo = await optionsOf(page, /Fake Turbo/), other = await optionsOf(page, /FLUX\.2 klein/);
  expect(turbo.image.controls.negative_prompt).toBe(true);
  expect(turbo.image.controls.schedulers.length).toBeGreaterThan(0);
  expect(other.image.controls.negative_prompt).toBe(false);
  expect(other.image.controls.schedulers).toEqual([]);
  await page.goto('/image');
  const settings = page.getByTestId('image-settings');
  for (const [name, m] of [[/Fake Turbo/, turbo], [/FLUX\.2 klein/, other]] as const) {
    await model(page, name);
    const c = m.image.controls;
    await expect(page.getByTestId('neg-open')).toHaveCount(c.negative_prompt ? 1 : 0);
    if (await settings.count()) {
      if (!(await settings.evaluate((d: HTMLDetailsElement) => d.open))) await settings.locator('summary').click();
      await expect(settings.getByLabel('Scheduler')).toHaveCount(c.schedulers.length ? 1 : 0);
      await expect(settings.getByLabel('Guidance')).toHaveCount(c.guidance ? 1 : 0);
      await expect(settings.getByLabel('Seed')).toHaveCount(1);
    }
  }
  // a model that is only for editing keeps the shape of the picture it is given: no size is offered at all
  await model(page, /Qwen-Image-Edit/);
  await expect(page.getByTestId('image-size')).toHaveCount(0);
  await expect(page.getByText(/keeps that picture's shape/)).toBeVisible();
  await expect(page.getByText('Reference picture')).toBeVisible();
});

test('5 making it larger is a separate manual action: nothing happens until it is pressed; it saves a NEW picture and the original stays as it was; sharpening is off unless switched on', async ({ page }) => {
  const ups = posted(page, /\/api\/imajutsu\/assets\/[^/]+\/upscale$/);
  await page.goto('/image');
  await model(page, /Fake Turbo/);
  await page.getByLabel('What should the picture show?').fill('a harbour at dawn');
  await page.getByTestId('generate').click();
  const card = result(page).locator('.mcard');
  await expect(card.locator('figure.res').first()).toBeVisible({ timeout: 90_000 });
  await page.waitForTimeout(1500);
  expect(ups).toHaveLength(0);                                                          // generation never starts an upscale
  const before = (await jobs(page))[0];
  expect(before.assets).toHaveLength(1);
  const orig = before.assets[0];
  const origHash = await sha256Of(page, orig.id);
  await expect(page.getByTestId('image-upscale')).toHaveCount(0);
  await card.getByTestId('image-upscale-open').click();
  const panel = page.getByTestId('image-upscale');
  await expect(panel).toBeVisible();
  await shot(page, 'ip-5-upscale-open-1440');
  await page.waitForTimeout(1000);
  expect(ups).toHaveLength(0);                                                          // opening the panel does nothing either
  await panel.getByRole('radio', { name: /Plain scaling/ }).click();
  await panel.getByRole('radio', { name: /^2×/ }).click();
  await expect(panel.getByRole('checkbox', { name: /Sharpen/ })).not.toBeChecked();
  await page.getByTestId('image-upscale-go').click();
  await expect(page.getByTestId('image-upscale-result')).toBeVisible({ timeout: 60_000 });
  expect(ups).toHaveLength(1);
  const b1 = ups[0].postDataJSON();
  expect(b1).toMatchObject({ width: orig.width * 2, height: orig.height * 2, engine: 'lanczos' });
  expect(b1).not.toHaveProperty('sharpen');
  // the original is untouched and the job still has exactly the one picture; the larger one is a different, new asset
  const after = (await jobs(page))[0];
  expect(after.assets).toHaveLength(1);
  expect(await sha256Of(page, orig.id)).toBe(origHash);
  const lib = (await (await page.request.get('/api/media/assets?kind=image&limit=10')).json()) as any[];
  const big = lib.find((x) => x.width === orig.width * 2 && x.height === orig.height * 2 && x.id !== orig.id);
  expect(big, 'the larger copy is a new Library picture').toBeTruthy();
  expect(await sha256Of(page, big.id)).not.toBe(origHash);
  // sharpening only when switched on
  await panel.getByRole('checkbox', { name: /Sharpen/ }).check();
  await panel.getByRole('radio', { name: /^3×/ }).click();
  await page.getByTestId('image-upscale-go').click();
  await expect.poll(() => ups.length, { timeout: 30_000 }).toBe(2);
  expect(ups[1].postDataJSON()).toMatchObject({ engine: 'lanczos', sharpen: true });
  await expect(page.getByTestId('image-upscale-result')).toBeVisible({ timeout: 60_000 });
  await shot(page, 'ip-5-upscale-done-1440');
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  const tiny: string[] = [];
  for (const b of await panel.locator('button, label.chk').all()) {
    const bb = await b.boundingBox(); if (bb && bb.height < 43.5) tiny.push(`${(await b.innerText()).slice(0, 20)} ${Math.round(bb.height)}`);
  }
  expect(tiny, 'upscale targets below 44 px').toEqual([]);
  await shot(page, 'ip-5-upscale-done-390');
});

test('6 Videos still have their own settings: quality (up to 2K), aspect ratio, length and resolution', async ({ page }) => {
  await page.goto('/video');
  await model(page, /Fake Wide/);
  await expect(page.getByLabel('What should happen in the video?')).toBeVisible();
  await page.getByTestId('video-settings-toggle').click();
  const panel = page.locator('#studio-video-settings');
  await expect(panel).toBeVisible();
  await expect(panel.getByTestId('res-quality')).toHaveValue('1080p');
  await expect(panel.getByTestId('res-aspect')).toHaveValue('16:9');
  await expect(panel.getByTestId('duration-input')).toBeVisible();
  await panel.getByTestId('video-advanced').locator('summary').click();
  await expect(panel.getByTestId('video-resolution')).toBeVisible();
  expect(await panel.getByTestId('res-quality').locator('option').allTextContents()).toContain('2K');
  await shot(page, 'ip-6-video-1440');
  await page.getByLabel('What should happen in the video?').fill('a boat drifts down a street');
  const req = page.waitForRequest((r) => r.url().endsWith('/api/media/jobs') && r.method() === 'POST');
  // Ctrl+Enter in the prompt: the Add button is a native submit, and the browser refuses the default length (2.04 s is not on this model's frame grid; a known quirk of the Videos form, unrelated to pictures)
  await page.getByLabel('What should happen in the video?').press('Control+Enter');
  const sent = await req;
  const body = sent.postDataJSON();
  expect(body).toMatchObject({ kind: 'video', quality: '1080p', aspect: '16:9' });
  expect(body.seconds ?? body.frames).toBeTruthy();
  await expect(page.getByText(/Video queued|Added to queue/).first()).toBeVisible({ timeout: 30_000 });
  // leave no running video behind: the shared engine double has one video slot, and later specs queue their own
  const made = await (await sent.response())!.json();
  const csrf = (await (await page.request.get('/api/me')).json()).csrf as string;
  await page.request.post(`/api/media/jobs/${made.id}/cancel`, { headers: { 'x-csrf-token': csrf } });
  await expect.poll(async () => (await (await page.request.get(`/api/media/jobs/${made.id}`)).json()).status, { timeout: 60_000 }).toMatch(/cancelled|completed|failed/);
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await shot(page, 'ip-6-video-390');
});

test('7 the Chat composer\'s picture mode offers the model\'s sizes and no quality tier or 2K; the request has no video field', async ({ page }) => {
  await page.goto('/chat?new=' + Date.now());
  await page.getByRole('radio', { name: 'Picture' }).click();
  await model(page, /Fake Turbo/);
  await page.getByRole('button', { name: 'Settings', exact: true }).click();
  const panel = page.locator('#media-settings');
  await expect(panel).toBeVisible();
  await expect(page.getByTestId('resolution')).toHaveCount(0);
  await expect(page.getByText('Enhance to 2K')).toHaveCount(0);
  const fake = await optionsOf(page, /Fake Turbo/);
  const opts = (fake.image.sizes.sizes as any[]).length;
  expect(await panel.getByLabel('Size').locator('option').count()).toBe(opts);
  await page.getByLabel('Message', { exact: true }).fill('a lantern in the fog');
  const req = page.waitForRequest((r) => /\/generate$/.test(r.url()) && r.method() === 'POST');
  await page.getByRole('button', { name: /^Make picture/ }).click();
  const body = (await req).postDataJSON();
  expect(body.operation).toBe('image');
  expect(body.media.width).toBeGreaterThan(0);
  for (const k of FOREIGN) expect(body.media, `${k} must not be sent`).not.toHaveProperty(k);
  await expect(page.locator('.mcard img').first()).toBeVisible({ timeout: 60_000 });
  await shot(page, 'ip-7-chat-picture-1440');
});

test('8 Imajutsu: Generate Image starts on the model\'s own size with no Quality or 2K picker; its result is the picture the model made', async ({ page }) => {
  await page.goto('/imajutsu?new=1');
  await expect(page.getByTestId('start')).toBeVisible();
  await page.getByTestId('modes').getByRole('radio', { name: /^Generate Image/ }).click();
  await expect.poll(() => new URL(page.url()).searchParams.get('project')).toBeTruthy();
  await expect(page.getByTestId('panels')).toBeVisible();
  await expect(page.getByTestId('resolution')).toHaveCount(0);
  await expect(page.getByTestId('other-size')).toHaveCount(0);
  await expect(page.getByText('Enhance to 2K')).toHaveCount(0);
  await expect(page.getByTestId('aspects')).toBeVisible();
  const id = new URL(page.url()).searchParams.get('project')!;
  await expect.poll(async () => ((await (await page.request.get(`/api/imajutsu/projects/${id}`)).json()).spec as any).finish ?? null).toBeNull();
  await page.getByTestId('prompt-input').fill('A fishing boat at dawn');
  await expect(page.getByTestId('save-state')).toHaveText('All changes saved', { timeout: 10_000 });
  await expect(page.getByTestId('pipe-native')).toBeVisible({ timeout: 10_000 });
  const native = await page.getByTestId('pipe-native').innerText();
  await page.getByTestId('generate').click();
  await expect(page.getByTestId('run-card')).toHaveAttribute('data-status', 'completed', { timeout: 60_000 });
  const rows = (await (await page.request.get('/api/imajutsu/jobs')).json()) as any[];
  const outs = rows[0].outputs as any[];
  expect(outs).toHaveLength(1);                                                         // no 2K copy, no "Original" beside a "final"
  expect(outs[0].res?.variant).toBeUndefined();
  expect(native).toMatch(/\d+\s*[×x]\s*\d+/);
  await shot(page, 'ip-8-imajutsu-1440');
  await page.setViewportSize({ width: 390, height: 844 });
  expect(await overflow(page)).toBeLessThanOrEqual(0);
  await shot(page, 'ip-8-imajutsu-390');
});

test('9 a picture request that still carries a video or post-processing field is refused by name, on every entry point', async ({ page }) => {
  const fake = await optionsOf(page, /Fake Turbo/);
  const csrf = (await (await page.request.get('/api/me')).json()).csrf as string;
  for (const route of ['/api/media/jobs', '/api/media/image-jobs']) {
    for (const extra of [{ quality: '1080p' }, { aspect: '16:9' }, { enhance_2k: true }, { seconds: 5 }, { fps: 24 }, { output_fps: 60 }, { prompt_override: true }]) {
      const r = await page.request.post(route, { data: { kind: 'image', model_id: fake.id, prompt: 'x', width: 512, height: 512, ...extra }, headers: { 'x-csrf-token': csrf } });
      expect(r.status(), `${route} ${JSON.stringify(extra)}`).toBe(422);
      expect(JSON.stringify(await r.json())).toContain(Object.keys(extra)[0]);
    }
  }
});

test('10 a picture to edit goes to the model as it is: the model\'s own size, no quality or aspect field, nothing trimmed or extended', async ({ page }) => {
  await page.goto('/image');
  await model(page, /FLUX\.2 klein/);
  await page.locator('input[type=file]').setInputFiles(F.a);                       // 600×600
  await expect(page.locator('.refcard')).toContainText('portrait-a.png');
  await expect(page.locator('.refcard').getByText(/Uploading|Processing/)).toHaveCount(0, { timeout: 30_000 });
  await expect(page.getByTestId('resolution')).toHaveCount(0);
  await page.getByLabel('What should the picture show?').fill('make it look like a watercolour');
  const req = page.waitForRequest((r) => /\/generate$/.test(r.url()) && r.method() === 'POST');
  await page.getByTestId('generate').click();
  const body = (await req).postDataJSON();
  expect(body.source_id).toMatch(/^(ma|at)_/);
  expect(body.media.width).toBeGreaterThan(0);
  for (const k of FOREIGN) expect(body.media, `${k} must not be sent`).not.toHaveProperty(k);
  await expect(result(page).locator('figure.res').first()).toBeVisible({ timeout: 90_000 });
});

test('11 accessibility: axe finds nothing on the Images screen with a result and the Upscale panel open, light and dark', async ({ page }) => {
  const { default: AxeBuilder } = await import('@axe-core/playwright');
  await page.goto('/image');
  await model(page, /Fake Turbo/);
  await page.getByLabel('What should the picture show?').fill('a quiet harbour');
  await page.getByTestId('generate').click();
  await expect(result(page).locator('figure.res').first()).toBeVisible({ timeout: 90_000 });
  await result(page).getByTestId('image-upscale-open').click();
  await expect(page.getByTestId('image-upscale')).toBeVisible();
  const found: string[] = [];
  for (const theme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme: theme });
    await page.evaluate((t) => document.documentElement.setAttribute('data-theme', t), theme);
    for (const v of (await new AxeBuilder({ page }).withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'best-practice']).analyze()).violations)
      found.push(`${theme}: ${v.id} (${v.impact}) ${v.nodes.slice(0, 3).map((n) => n.target.join(' ')).join(' | ')}`);
    await shot(page, `ip-11-${theme}-1440`);
  }
  expect(found, 'accessibility violations').toEqual([]);
});
