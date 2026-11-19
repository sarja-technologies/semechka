// OpenJutsu Studio history + prompt composer + iPhone Photo as a model, and the separate Video Editor. Real Chrome, the real Semechka server, database,
// disk and ffmpeg; only the inference engine is a double. What is checked is what the SERVER recorded and what the files really contain.
//
//   MEDIA_E2E_ENGINE_PORT=8961 MEDIA_E2E_APP_PORT=8962 MEDIA_E2E_TMP=.e2e-ojs-tmp npx playwright test -c playwright.media.config.ts zz-oj-studio
import { test, expect, type Page } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { mkdirSync } from 'node:fs';
import path from 'node:path';
import { TMP } from '../playwright.media.config';
import { fixtures } from './helpers';

const F = fixtures();
const SHOTS = path.join(path.dirname(new URL(import.meta.url).pathname), 'screens');
test.use({ storageState: path.join(TMP, 'auth', 'owner.json'), actionTimeout: 15_000 });
test.describe.configure({ mode: 'serial' });
const shot = async (page: Page, name: string) => { await page.waitForTimeout(300); mkdirSync(SHOTS, { recursive: true }); return page.screenshot({ path: path.join(SHOTS, `ojs-${name}.png`) }); };
const rows = (page: Page) => page.getByTestId('history-row');
const prompt = (page: Page) => page.getByTestId('prompt');
const chooser = (page: Page) => page.getByRole('button', { name: /Picture model/ });
const LONG = ['Scene one: a harbour at dawn, low mist over the water, a red fishing boat tied to the quay.', '', 'Camera: slow push-in at eye level, 35mm, shallow focus on the rope in the foreground.', '  Light: cold blue shadows, one warm window far back.', '', 'Do not add people. Keep the water calm.'].join('\n');

test('the Studio opens on pictures and names itself OpenJutsu Studio', async ({ page }) => {
  await page.goto('/openjutsu');
  await expect(page.getByRole('heading', { name: 'OpenJutsu Studio', level: 1 })).toBeVisible();
  await expect(page.getByRole('tab', { name: 'Pictures' })).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByRole('heading', { name: 'Generation history' })).toBeVisible();
  await expect(page.getByRole('navigation', { name: 'Main' }).getByRole('link')).toHaveText(['Chat', 'Experiments']);
  await expect(page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Experiments' })).toHaveAttribute('aria-current', 'page');
  await expect(page.getByText('Video editor', { exact: true })).toHaveCount(0);
  await shot(page, '01-empty');
});

test('a generation is listed, finishes, and is still there after a reload and in a second browser tab', async ({ page, context }) => {
  await page.goto('/openjutsu');
  await prompt(page).fill('A lighthouse on a cliff at dusk');
  await page.getByTestId('generate').click();
  await expect(rows(page).first()).toHaveAttribute('data-status', /queued|running|completed/);
  await expect(rows(page).first()).toHaveAttribute('data-status', 'completed', { timeout: 90_000 });
  const id = await rows(page).first().getByRole('button', { name: /^Show result/ }).count();
  expect(id).toBe(1);
  await page.reload();
  const mine = () => rows(page).filter({ hasText: 'A lighthouse on a cliff at dusk' });
  await expect(mine()).toHaveCount(1);
  const other = await context.newPage();
  await other.goto('/openjutsu');
  await expect(rows(other).filter({ hasText: 'A lighthouse on a cliff at dusk' })).toHaveCount(1);
  await other.close();
  const api = await page.request.get('/api/history');
  const body = await api.json();
  expect(body.items.filter((i: any) => i.prompt === 'A lighthouse on a cliff at dusk')).toHaveLength(1);
  expect(JSON.stringify(body)).not.toMatch(/\/home\/|remote_id|data_dir/);
  await shot(page, '02-history');
});

test('a row opens to the full prompt, settings and results, and can be reused', async ({ page }) => {
  await page.goto('/openjutsu');
  const row = rows(page).first();
  await row.getByRole('button', { expanded: false }).first().click();
  await expect(row.getByText('A lighthouse on a cliff at dusk').nth(1)).toBeVisible();
  await expect(row.getByRole('link', { name: 'Download' }).first()).toHaveAttribute('href', /\/api\/media\/assets\/ma_[^/]+\/content\?download=true/);
  await prompt(page).fill('something else');
  await row.getByTestId('history-reuse').click();
  await expect(prompt(page)).toHaveValue('A lighthouse on a cliff at dusk');
  await shot(page, '03-expanded');
});

test('iPhone Photo is a model in the list, not a switch, and the request carries the preset on a real model', async ({ page }) => {
  await page.goto('/openjutsu');
  await expect(page.getByRole('button', { name: /iPhone Photo/ })).toHaveCount(0);       // no stand-alone toggle button
  await chooser(page).click();
  const list = page.getByRole('listbox', { name: 'Models' });
  await expect(list.getByRole('option', { name: /Qwen/i }).first()).toBeVisible();
  await expect(list.getByRole('option', { name: /iPhone Photo/ })).toBeVisible();
  await expect(list.getByRole('option', { name: /iPhone Photo/ })).toContainText(/smartphone/i);
  await list.getByRole('option', { name: /iPhone Photo/ }).click();
  await expect(chooser(page)).toContainText('iPhone Photo');
  await expect(page.getByRole('group', { name: 'iPhone Photo options' })).toBeVisible();
  await prompt(page).fill('My friend laughing at a street market');
  const req = page.waitForRequest((r) => r.url().endsWith('/api/media/jobs') && r.method() === 'POST');
  await page.getByTestId('generate').click();
  const body = (await req).postDataJSON();
  expect(body.preset).toBe('iphone_photo');
  expect(body.kind).toBe('image');
  expect(body.width / body.height).toBeCloseTo(9 / 16, 2);
  const first = rows(page).first();
  await expect(first).toContainText('iPhone Photo');
  await expect(first).toHaveAttribute('data-status', 'completed', { timeout: 90_000 });
  const h = await (await page.request.get('/api/history')).json();
  const mine = h.items.find((i: any) => i.preset?.id === 'iphone_photo');
  expect(mine.model_id).toBe(body.model_id);
  await first.getByRole('button', { expanded: false }).first().click();
  await expect(first.getByText('Runs on')).toBeVisible();
  // reload: the history row keeps its iPhone Photo identity; reuse brings the model entry back
  await page.reload();
  await rows(page).first().getByRole('button', { expanded: false }).first().click();
  await rows(page).first().getByTestId('history-reuse').click();
  await expect(chooser(page)).toContainText('iPhone Photo');
  await expect(prompt(page)).toHaveValue('My friend laughing at a street market');
  await shot(page, '04-iphone');
});

test('a long structured prompt stays whole, readable, editable and is sent exactly', async ({ page }) => {
  await page.goto('/openjutsu');
  await chooser(page).click();
  await page.getByRole('listbox', { name: 'Models' }).getByRole('option').filter({ hasNotText: 'iPhone Photo' }).first().click();
  await prompt(page).fill(LONG);
  await expect(prompt(page)).toHaveValue(LONG);
  const m = await prompt(page).evaluate((el: HTMLTextAreaElement) => ({ h: el.offsetHeight, white: getComputedStyle(el).whiteSpace, resize: getComputedStyle(el).resize, fs: parseFloat(getComputedStyle(el).fontSize) }));
  expect(m.h).toBeGreaterThan(150); expect(m.white).toBe('pre-wrap'); expect(m.resize).toBe('vertical'); expect(m.fs).toBeGreaterThanOrEqual(15);
  await prompt(page).fill(Array.from({ length: 60 }, (_, i) => `Line ${i + 1}: ${'detail '.repeat(8)}`).join('\n'));
  const big = await prompt(page).evaluate((el: HTMLTextAreaElement) => ({ h: el.offsetHeight, scrolls: el.scrollHeight > el.clientHeight + 4, vh: innerHeight }));
  expect(big.h).toBeLessThanOrEqual(big.vh * 0.6); expect(big.scrolls).toBe(true);   // grows to a limit, then scrolls inside itself
  await expect(page.getByTestId('generate')).toBeVisible();
  await prompt(page).fill(LONG);
  await page.getByRole('button', { name: 'Edit the prompt in a larger window' }).click();
  const dlg = page.getByRole('dialog');
  await expect(dlg.getByRole('textbox').first()).toHaveValue(LONG);
  await dlg.getByRole('textbox').first().press('Control+End');
  await dlg.getByRole('textbox').first().type('\nEnd.');
  await shot(page, '05-expanded-editor');
  await dlg.getByRole('button', { name: 'Done' }).click();
  await expect(prompt(page)).toHaveValue(LONG + '\nEnd.');
  const req = page.waitForRequest((r) => r.url().endsWith('/api/media/jobs') && r.method() === 'POST');
  await page.getByTestId('generate').click();
  expect((await req).postDataJSON().prompt).toBe((LONG + '\nEnd.').trim());
  await expect(rows(page).first()).toHaveAttribute('data-status', 'completed', { timeout: 90_000 });
  await shot(page, '06-long-prompt');
});

test('the draft survives leaving the page and switching models', async ({ page }) => {
  await page.goto('/openjutsu');
  await prompt(page).fill('half written idea\nsecond line');
  await page.waitForTimeout(700);
  await page.goto('/library');
  await page.goto('/openjutsu');
  await expect(prompt(page)).toHaveValue('half written idea\nsecond line');
  await chooser(page).click();
  await page.getByRole('listbox', { name: 'Models' }).getByRole('option', { name: /iPhone Photo/ }).click();
  await expect(prompt(page)).toHaveValue('half written idea\nsecond line');
  await prompt(page).fill('');
  await page.waitForTimeout(700);
});

test('history pages: older jobs load on request without duplicates', async ({ page }) => {
  const mid = (await (await page.request.get('/api/media/options?kind=image')).json()).models.find((m: any) => /klein/i.test(m.alias + m.id)).id;
  const me = await (await page.request.get('/api/me')).json();
  for (let i = 0; i < 18; i++) {
    const r = await page.request.post('/api/media/jobs', { data: { kind: 'image', model_id: mid, prompt: `bulk ${i}`, width: 256, height: 256, steps: 2, save: true }, headers: { 'x-csrf-token': me.csrf } });
    expect(r.ok()).toBeTruthy();
  }
  await page.goto('/openjutsu');
  await expect(rows(page)).toHaveCount(15);
  await page.getByTestId('history-more').click();
  await expect.poll(async () => rows(page).count()).toBeGreaterThan(15);
  const ids = await page.evaluate(() => [...document.querySelectorAll('[data-testid=history-row]')].length);
  const api = await (await page.request.get('/api/history?limit=50')).json();
  expect(new Set(api.items.map((i: any) => i.id)).size).toBe(api.items.length);
  expect(ids).toBeGreaterThan(15);
  await shot(page, '07-history-many');
});

// ---- the Video Editor ---------------------------------------------------------------------------------------
const probe = (file: string) => JSON.parse(execFileSync('ffprobe', ['-v', 'error', '-print_format', 'json', '-show_streams', '-show_format', file]).toString());

test('Video Editor: add two videos, split, trim, preview, save, reopen, export a real file', async ({ page }) => {
  await page.setViewportSize({ width: 1360, height: 900 });
  await page.goto('/editor');
  await expect(page.getByRole('heading', { name: 'Video Editor' })).toBeVisible();
  await page.getByTestId('new-project').click();
  await expect(page).toHaveURL(/\/editor\?project=ep_/);
  await page.getByLabel('Choose video files').setInputFiles([F.clip, F.mov]);
  await expect(page.getByTestId('clip')).toHaveCount(2, { timeout: 60_000 });
  await shot(page, '10-editor-two-clips');

  // the playhead to 3 s of the first clip, then split
  await page.getByTestId('clip').first().click();
  await page.keyboard.press('Home');
  for (let i = 0; i < 3; i++) await page.keyboard.press('Shift+ArrowRight');
  await page.getByTestId('split').click();
  await expect(page.getByTestId('clip')).toHaveCount(3);
  // trim the second piece (3 s .. 6 s of the harbour clip) to end at 5 s
  await page.getByTestId('clip').nth(1).click();
  const out = page.getByTestId('out');
  await out.fill('5'); await out.press('Tab');
  await expect(page.getByTestId('clip').nth(1)).toContainText('2.0 s');

  // play: the time moves, and the picture on the canvas is not blank
  await page.getByTestId('play').click();
  await page.waitForTimeout(1600);
  await page.getByTestId('play').click();
  const t = await page.locator('.time').first().innerText();
  expect(t).not.toMatch(/^0:00\.0 /);
  const painted = await page.getByTestId('preview').evaluate((c: HTMLCanvasElement) => { const d = c.getContext('2d')!.getImageData(0, 0, c.width, c.height).data; let n = 0; for (let i = 0; i < d.length; i += 4 * 97) if (d[i] + d[i + 1] + d[i + 2] > 30) n++; return n; });
  expect(painted).toBeGreaterThan(50);

  // saved on the server, and back after a reload
  await expect(page.getByTestId('save-state')).toHaveText('All changes saved', { timeout: 10_000 });
  await page.reload();
  await expect(page.getByTestId('clip')).toHaveCount(3, { timeout: 20_000 });
  // the first frame is on the preview straight after a reload, without pressing play
  await expect.poll(() => page.getByTestId('preview').evaluate((c: HTMLCanvasElement) => { const d = c.getContext('2d')!.getImageData(0, 0, c.width, c.height).data; let n = 0; for (let i = 0; i < d.length; i += 4 * 97) if (d[i] + d[i + 1] + d[i + 2] > 30) n++; return n; }), { timeout: 15_000 }).toBeGreaterThan(50);
  await expect(page.getByText('cannot be played in the browser')).toHaveCount(0);
  await shot(page, '11-editor-edited');

  // export 360p draft mp4
  await page.getByTestId('export').click();
  const dlg = page.getByRole('dialog', { name: 'Export video' });
  await dlg.getByLabel('Size').selectOption('360');
  await dlg.getByLabel('Quality').selectOption('draft');
  await dlg.getByTestId('export-start').click();
  await expect(dlg.getByTestId('export-done')).toBeVisible({ timeout: 120_000 });
  const href = await dlg.getByRole('link', { name: 'Download' }).getAttribute('href');
  const dl = await page.request.get(href!);
  expect(dl.ok()).toBeTruthy();
  const file = path.join(TMP, 'editor-export.mp4');
  (await import('node:fs')).writeFileSync(file, await dl.body());
  const pr = probe(file);
  const v = pr.streams.find((s: any) => s.codec_type === 'video');
  expect(v.codec_name).toBe('h264'); expect(v.width).toBe(640); expect(v.height).toBe(360);
  expect(pr.streams.some((s: any) => s.codec_type === 'audio')).toBe(true);
  expect(Number(pr.format.duration)).toBeGreaterThan(6.5); expect(Number(pr.format.duration)).toBeLessThan(7.6);   // 3 + 2 + 2 seconds
  await shot(page, '12-editor-exported');
  await dlg.getByRole('button', { name: 'Close' }).first().click().catch(() => {});

  // the exported file is a normal Library item, and OpenJutsu Studio was never involved
  const lib = await (await page.request.get('/api/media/assets?kind=video&limit=20')).json();
  expect(lib.some((a: any) => a.origin === 'export')).toBe(true);
});

test('Video Editor: undo, mute, another project, nothing leaks to other pages', async ({ page }) => {
  await page.goto('/editor');
  await expect(page.getByTestId('projects')).toBeVisible();
  await page.getByTestId('projects').getByRole('link').first().click();
  await expect(page.getByTestId('clip')).toHaveCount(3, { timeout: 20_000 });
  await page.getByTestId('clip').first().click();
  await page.getByTestId('remove').click();
  await expect(page.getByTestId('clip')).toHaveCount(2);
  await page.getByRole('button', { name: 'Undo' }).click();
  await expect(page.getByTestId('clip')).toHaveCount(3);
  await page.getByLabel('Mute this clip').check();
  await expect(page.getByTestId('save-state')).toHaveText('All changes saved', { timeout: 10_000 });
  await page.goto('/openjutsu');
  await expect(page.getByRole('heading', { name: 'Generation history' })).toBeVisible();
});

for (const [label, size] of [['phone', { width: 390, height: 844 }], ['laptop', { width: 1280, height: 720 }], ['desktop', { width: 1680, height: 1000 }]] as const) {
  test(`${label} width: Studio, history and Video Editor fit without sideways scrolling`, async ({ page }) => {
    await page.setViewportSize(size);
    const over = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    await page.goto('/openjutsu');
    await expect(rows(page).first()).toBeVisible();
    expect(await over()).toBeLessThanOrEqual(1);
    await rows(page).first().getByRole('button', { expanded: false }).first().click();
    expect(await over()).toBeLessThanOrEqual(1);
    await rows(page).first().scrollIntoViewIfNeeded();
    await shot(page, `20-${label}-studio`);
    await page.goto('/editor');
    await page.getByTestId('projects').getByRole('link').first().click();
    await expect(page.getByTestId('clip').first()).toBeVisible({ timeout: 20_000 });
    expect(await over()).toBeLessThanOrEqual(1);
    await shot(page, `21-${label}-editor`);
    await page.getByTestId('export').click();
    await expect(page.getByRole('dialog', { name: 'Export video' })).toBeVisible();
    expect(await over()).toBeLessThanOrEqual(1);
    await shot(page, `22-${label}-export`);
  });
}

test('Library: a video opens in the Video Editor from its own button', async ({ page }) => {
  const lib = await (await page.request.get('/api/media/assets?kind=video&limit=20')).json();
  const a = lib.find((x: any) => x.origin === 'export') ?? lib[0];
  await page.goto(`/editor?add=${a.id}`);
  await expect(page).toHaveURL(/\/editor\?project=ep_/, { timeout: 20_000 });
  await expect(page.getByTestId('clip')).toHaveCount(1, { timeout: 20_000 });
});

test('reusing a video from the Pictures tab switches to Videos and fills the form', async ({ page }) => {
  const me = await (await page.request.get('/api/me')).json();
  const vm = (await (await page.request.get('/api/media/options?kind=video')).json()).models.find((m: any) => m.alias === 'Fake Clip' || /fake-clip/.test(m.id + m.alias));
  const r = await page.request.post('/api/media/jobs', { data: { kind: 'video', model_id: vm.id, prompt: 'waves rolling onto a beach, slow pan', seconds: 2, save: true }, headers: { 'x-csrf-token': me.csrf } });
  expect(r.ok(), await r.text()).toBeTruthy();
  await page.goto('/openjutsu?mode=picture');
  await expect(page.getByRole('tab', { name: 'Pictures' })).toHaveAttribute('aria-selected', 'true');
  const row = rows(page).filter({ hasText: 'waves rolling onto a beach' }).first();
  await expect(row).toBeVisible();
  await row.getByRole('button', { expanded: false }).first().click();
  await row.getByTestId('history-reuse').click();
  await expect(page.getByRole('tab', { name: 'Videos' })).toHaveAttribute('aria-selected', 'true');
  await expect(prompt(page)).toHaveValue('waves rolling onto a beach, slow pan');
  await expect(rows(page).first()).toBeVisible();     // the history did not reset when the tab changed
});

test('Replace in a video is still there and keeps its own address', async ({ page }) => {
  await page.goto('/openjutsu?new=1');
  await expect(page.getByRole('tab', { name: 'Replace in a video' })).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByTestId('start').or(page.getByTestId('panel')).first()).toBeVisible({ timeout: 20_000 });
  await expect(page).toHaveURL(/mode=replace/);
});

test('deleting a finished job removes it and its results, after a confirmation', async ({ page }) => {
  await page.goto('/openjutsu');
  const target = rows(page).filter({ hasText: 'bulk 17' }).first();
  await expect(target).toBeVisible();
  await target.getByRole('button', { expanded: false }).first().click();
  await target.getByRole('button', { name: 'Delete', exact: true }).click();
  await expect(target.getByRole('button', { name: 'Delete it and its results' })).toBeVisible();
  await target.getByRole('button', { name: 'Keep' }).click();
  await expect(target).toBeVisible();
  await target.getByRole('button', { name: 'Delete', exact: true }).click();
  await target.getByRole('button', { name: 'Delete it and its results' }).click();
  await expect(rows(page).filter({ hasText: 'bulk 17' })).toHaveCount(0);
  const h = await (await page.request.get('/api/history?limit=50')).json();
  expect(h.items.some((i: any) => i.prompt === 'bulk 17')).toBe(false);
});
