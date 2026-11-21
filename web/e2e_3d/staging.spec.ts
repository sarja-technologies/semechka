// Staging check of 3D Studio and of what must not have changed: login, the existing pages, history. Real Studio3D on the Spark, real Blender (CPU) jobs only.
import { test, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { STG } from '../playwright.studio3d.staging.config';
import { torus } from './helpers';

test.use({ storageState: STG.auth });
test.describe.configure({ mode: 'serial' });
const OUT = process.env.STAGING_SHOTS ?? 'staging-shots';
const shot = async (page: any, name: string) => { await page.waitForTimeout(500); return page.screenshot({ path: path.join(OUT, `staging-3d-${name}.png`) }); };
const status = (p: any) => p.getByTestId('job-status');

test('existing features still serve on staging: health, pages, history', async ({ page, request }) => {
  const h = await request.get('/api/health');
  expect(h.ok()).toBeTruthy();
  console.log('health:', await h.text());
  for (const [url, heading] of [['/chat', null], ['/openjutsu', 'OpenJutsu Studio'], ['/image', null], ['/video', null], ['/editor', null], ['/experimental', 'Experiments']] as const) {
    const r = await page.goto(url);
    expect(r?.status(), url).toBe(200);
    await expect(page.locator('#main')).toBeVisible();
    if (heading) await expect(page.getByRole('heading', { name: heading, level: 1 })).toBeVisible();
    await expect(page.getByText(/Cannot reach the server|Something unexpected happened/)).toHaveCount(0);
  }
  const hist = await request.get('/api/history?limit=3');
  expect(hist.ok()).toBeTruthy();
  console.log('history items:', (await hist.json()).items.length);
  const me = await (await request.get('/api/me')).json();
  console.log('version/operations:', me.version ?? '', JSON.stringify(me.ui.operations.studio3d));
  expect(me.ui.operations.studio3d.enabled).toBe(true);
});

test('3D Studio is under Experiments and shows what the real Spark reports', async ({ page }) => {
  await page.goto('/experimental');
  await shot(page, '00-experiments');
  await page.getByRole('link', { name: /3D Studio/ }).click();
  await expect(page.getByRole('heading', { name: '3D Studio', level: 1 })).toBeVisible();
  await expect(page.getByTestId('spark-status')).toContainText('GiB of memory available');
  await expect(page.getByTestId('service-down')).toHaveCount(0);
  console.log('Spark line:', await page.getByTestId('spark-status').textContent());
  for (const id of ['trellis2', 'hunyuan21', 'hunyuan2mv']) console.log('model', id, 'disabled:', await page.getByTestId(`model-${id}`).isDisabled());
  await shot(page, '01-studio');
  await page.getByTestId('tab-analyse').click();
  await shot(page, '02-analyse');
  await page.getByTestId('tab-photos').click();
  await expect(page.getByTestId('recon-project')).toBeVisible();
  await shot(page, '03-photos');
});

test('a real Blender job returns a GLB the viewer draws in every mode; the downloads are real files', async ({ page }) => {
  await page.goto('/studio3d?tab=mesh');
  await page.getByTestId('mesh-input').setInputFiles(torus());
  await expect(page.getByTestId('viewer3d')).toHaveAttribute('data-state', 'ready', { timeout: 30_000 });
  await page.getByTestId('mesh-op').selectOption('refine');
  await page.getByTestId('start-mesh').click();
  await expect(status(page)).toHaveText('Done', { timeout: 150_000 });
  const v = page.getByTestId('viewer3d').last();
  await expect(v).toHaveAttribute('data-state', 'ready', { timeout: 30_000 });
  await expect(v).toHaveAttribute('data-tris', '3136');
  await expect(page.getByTestId('mesh-stats')).toContainText('3,136');
  await shot(page, '04-real-textured');
  await page.getByTestId('job-result').getByTestId('mode-wireframe').click(); await shot(page, '05-real-wireframe');
  await page.getByTestId('job-result').getByTestId('mode-geometry').click(); await shot(page, '06-real-geometry');
  await page.getByTestId('job-result').getByTestId('mode-textured').click();
  const [dl] = await Promise.all([page.waitForEvent('download'), page.getByTestId('download').filter({ hasText: 'result.glb' }).click()]);
  expect(readFileSync(await dl.path()).subarray(0, 4).toString()).toBe('glTF');
  await page.getByTestId('make-obj').click();
  await expect(status(page)).toHaveText('Done', { timeout: 150_000 });
  const [d2] = await Promise.all([page.waitForEvent('download'), page.getByTestId('download').filter({ hasText: 'result.obj' }).click()]);
  expect(readFileSync(await d2.path(), 'utf8')).toMatch(/\nf \d/);
  await shot(page, '07-real-obj');
});

test('history keeps the real jobs after a reload', async ({ page }) => {
  await page.goto('/studio3d');
  await expect(page.getByTestId('history-row').first()).toBeVisible();
  const n = await page.getByTestId('history-row').count();
  expect(n).toBeGreaterThanOrEqual(2);
  await page.reload();
  await expect(page.getByTestId('history-row')).toHaveCount(n);
  await shot(page, '08-history');
});

test('phone width: studio, result and viewer', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/studio3d');
  await expect(page.getByRole('heading', { name: '3D Studio', level: 1 })).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  await shot(page, '09-phone-top');
  await page.getByTestId('history-row').first().getByRole('button', { name: /^Open/ }).click();
  await expect(page.getByTestId('viewer3d')).toHaveAttribute('data-state', 'ready', { timeout: 30_000 });
  await page.getByTestId('viewer3d').scrollIntoViewIfNeeded();
  expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
  await shot(page, '10-phone-viewer');
});
