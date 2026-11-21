// 3D Studio against the REAL Studio3D service on the Spark: a real GLB made by Blender on the Spark (Mesh tools: clean up, convert, set size) is opened in the
// viewer, drawn in every mode, orbited, and downloaded; the result's statistics are the ones the Spark measured. CPU jobs only: no GPU model is started.
//   STUDIO3D_E2E_REAL=1 STUDIO3D_URL=http://192.168.20.193:8852 RECON3D_URL=http://192.168.20.193:8850 STUDIO3D_TOKEN_FILE=... npx playwright test -c playwright.studio3d.config.ts
import { test, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { TMP } from '../playwright.studio3d.config';
import { openStudio, rows, shot, stagePixels, torus } from './helpers';

test.use({ storageState: path.join(TMP, 'auth', 'owner.json'), actionTimeout: 20_000 });
test.describe.configure({ mode: 'serial' });
const status = (p: any) => p.getByTestId('job-status');

test('the studio shows what the real Spark reports', async ({ page }) => {
  await openStudio(page);
  await expect(page.getByTestId('spark-status')).toContainText('GiB of memory available');
  await expect(page.getByTestId('service-down')).toHaveCount(0);
  const txt = await page.getByTestId('spark-status').textContent();
  console.log('Spark status line:', txt);
  await shot(page, 'real-01-studio');
});

test('a real Blender job on the Spark returns a GLB the viewer draws in every mode, and the download is that file', async ({ page }) => {
  await openStudio(page, 'mesh');
  await page.getByTestId('mesh-input').setInputFiles(torus());
  await expect(page.getByTestId('viewer3d')).toHaveAttribute('data-state', 'ready', { timeout: 30_000 });
  await page.getByTestId('mesh-op').selectOption('refine');
  await page.getByTestId('start-mesh').click();
  await expect(page.getByTestId('job-result')).toContainText('torus');
  await expect(status(page)).toHaveText('Done', { timeout: 120_000 });
  const v = page.getByTestId('viewer3d').last();
  await expect(v).toHaveAttribute('data-state', 'ready', { timeout: 30_000 });
  await expect(v).toHaveAttribute('data-tris', '3136');
  await expect(v).toHaveAttribute('data-channels', '1');
  const st = page.getByTestId('mesh-stats');
  await expect(st).toContainText('3,136');
  await expect(st).toContainText('Textured');
  await expect(st).toContainText('base colour picture');
  const textured = await stagePixels(page);
  const box = (await page.locator('[data-testid=job-result] .v3 .stage').boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2); await page.mouse.down(); await page.mouse.move(box.x + box.width / 2 + 150, box.y + box.height / 2 + 50, { steps: 10 }); await page.mouse.up();
  await expect.poll(() => stagePixels(page)).not.toBe(textured);
  await page.getByTestId('job-result').getByTestId('reset-view').click();
  await page.getByTestId('job-result').getByTestId('mode-wireframe').click(); await expect(v).toHaveAttribute('data-mode', 'wireframe');
  await shot(page, 'real-02-wireframe');
  await page.getByTestId('job-result').getByTestId('mode-geometry').click(); await shot(page, 'real-03-geometry');
  await page.getByTestId('job-result').getByTestId('mode-textured').click();
  await expect.poll(() => stagePixels(page)).toBe(textured);
  await shot(page, 'real-04-textured');
  const [dl] = await Promise.all([page.waitForEvent('download'), page.getByTestId('download').filter({ hasText: 'result.glb' }).click()]);
  const bytes = readFileSync(await dl.path());
  expect(bytes.subarray(0, 4).toString()).toBe('glTF');
  expect(bytes.length).toBeGreaterThan(50_000);
});

test('OBJ from the real service: create it, then download it', async ({ page }) => {
  await openStudio(page);
  await rows(page).first().getByRole('button', { name: /^Open/ }).click();
  await expect(page.getByTestId('viewer3d')).toHaveAttribute('data-state', 'ready', { timeout: 30_000 });
  await page.getByTestId('make-obj').click();
  await expect(status(page)).toHaveText('Done', { timeout: 120_000 });
  const [dl] = await Promise.all([page.waitForEvent('download'), page.getByTestId('download').filter({ hasText: 'result.obj' }).click()]);
  expect(readFileSync(await dl.path(), 'utf8')).toMatch(/\nf \d/);
  await expect(page.getByTestId('viewer3d')).toHaveAttribute('data-state', 'ready', { timeout: 30_000 });
  await shot(page, 'real-05-obj');
});

test('the history keeps the real jobs after a reload', async ({ page }) => {
  await openStudio(page);
  await expect(rows(page)).toHaveCount(2);
  await page.reload();
  await expect(rows(page)).toHaveCount(2);
});
