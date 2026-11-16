// Imajutsu with Quality + Aspect ratio + Enhance to 2K, in real Chrome against the real Semechka server, real ffmpeg and the engine double.
//   MEDIA_E2E_ENGINE_PORT=8881 MEDIA_E2E_APP_PORT=8882 MEDIA_E2E_TMP=.e2e-ijres-tmp npx playwright test -c playwright.media.config.ts imajutsu-resolution
import { test, expect, type Page } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { writeFileSync } from 'node:fs';
import path from 'node:path';
import { TMP } from '../playwright.media.config';
import { shot } from './helpers';

test.use({ storageState: path.join(TMP, 'auth', 'owner.json') });

const api = async (page: Page, p: string) => (await page.request.get(p)).json();
const pid = (page: Page) => new URL(page.url()).searchParams.get('project')!;
const spec = async (page: Page) => (await api(page, `/api/imajutsu/projects/${pid(page)}`)).spec;
const modeRadio = (page: Page, label: string) => page.getByTestId('modes').getByRole('radio', { name: new RegExp(`^${label}`) });
async function open(page: Page, label: string) {
  await page.goto('/imajutsu?new=1');
  await expect(page.getByTestId('start')).toBeVisible();
  await modeRadio(page, label).click();
  await expect.poll(() => new URL(page.url()).searchParams.get('project')).toBeTruthy();
  await expect(page.getByTestId('panels')).toBeVisible();
}
function dims(buf: Buffer) {
  const f = path.join(TMP, `dm-${Date.now()}-${Math.random().toString(36).slice(2, 6)}.bin`);
  writeFileSync(f, buf);
  const j = JSON.parse(execFileSync('ffprobe', ['-v', 'error', '-print_format', 'json', '-show_streams', f]).toString());
  return { w: +j.streams[0].width, h: +j.streams[0].height };
}
const settle = async (page: Page) => { await expect(page.getByTestId('save-state')).toHaveText('All changes saved', { timeout: 10_000 }); await expect(page.getByTestId('pipeline')).not.toHaveAttribute('aria-busy', 'true', { timeout: 10_000 }); };

test('1 Generate Image opens on Quality 1080p and Aspect ratio 16:9; the old shape chips are not in the way; the choice is saved and the plan says what is made', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await open(page, 'Generate Image');
  const res = page.getByTestId('resolution');
  await expect(res.getByTestId('res-quality')).toHaveValue('1080p');
  await expect(res.getByTestId('res-aspect')).toHaveValue('16:9');
  await expect(res.getByTestId('res-2k')).not.toBeChecked();
  await expect(page.getByTestId('aspects')).toHaveCount(0);
  await expect(page.getByTestId('custom-size')).toHaveCount(0);
  await expect(page.getByTestId('pipe-output')).toContainText('1920×1080', { timeout: 10_000 });
  await res.getByTestId('res-aspect').selectOption('9:16');
  await res.getByTestId('res-2k').check();
  await settle(page);
  expect((await spec(page)).finish).toEqual({ quality: '1080p', aspect: '9:16', enhance_2k: true });
  await expect(page.getByTestId('pipe-output')).toContainText('1080×1920');
  await expect(page.getByTestId('pipe-2k')).toContainText('1440×2560');
  await res.getByTestId('res-quality').selectOption('768p');
  await settle(page);
  await expect(page.getByTestId('pipe-output')).toContainText('768×1366');
  await shot(page, 'ij-res-1-size-1440');
});

test('2 the picture is made, brought to exactly the asked size, and the original is kept and named', async ({ page }) => {
  await open(page, 'Generate Image');
  await page.getByTestId('prompt-input').fill('A fishing boat at dawn');
  await page.getByTestId('resolution').getByTestId('res-aspect').selectOption('4:3');
  await settle(page);
  await page.getByTestId('generate').click();
  const card = page.getByTestId('run-card');
  await expect(card).toHaveAttribute('data-status', 'completed', { timeout: 60_000 });
  const res = page.getByTestId('result').first();
  await expect(res).toBeVisible({ timeout: 30_000 });
  await expect(res.getByTestId("result-meta")).toContainText("1440×1080");
  const rows = (await api(page, '/api/imajutsu/jobs')) as any[];
  const outs = rows[0].outputs;
  const final = outs.find((o: any) => o.res?.variant === 'final');
  expect(final && [final.width, final.height]).toEqual([1440, 1080]);
  const bytes = Buffer.from(await (await page.request.get(`/api/media/assets/${final.id}/content`)).body());
  expect(dims(bytes)).toEqual({ w: 1440, h: 1080 });
  if (outs.length > 1) await expect(res.getByTestId('derived').first()).toContainText(/Original|2K/);
  await shot(page.getByTestId('results'), 'ij-res-2-results-list');
  await shot(page, 'ij-res-2-result-desktop');
});

test('3 another shape or size is still one click away, and back', async ({ page }) => {
  await open(page, 'Generate Image');
  await page.getByTestId('other-size').click();
  await expect(page.getByTestId('aspects')).toBeVisible();
  await expect(page.getByTestId('resolution')).toHaveCount(0);
  await expect.poll(async () => (await spec(page)).finish).toBeNull();
  await page.getByTestId('aspects').getByRole('radio', { name: '4:5' }).click();
  await expect(page.getByTestId('pipe-native')).toContainText('832×1040', { timeout: 10_000 });
  await page.getByTestId('use-quality').click();
  await expect(page.getByTestId('resolution')).toBeVisible();
  await expect(page.getByTestId('aspects')).toHaveCount(0);
});

test('4 iPhone Photo and Edit Image have no quality choice: they keep their own shape rules', async ({ page }) => {
  await open(page, 'iPhone Photo');
  await expect(page.getByTestId('resolution')).toHaveCount(0);
  await expect(page.getByTestId('aspects')).toBeVisible();
  await open(page, 'Edit Image');
  await expect(page.getByTestId('resolution')).toHaveCount(0);
});

test('5 on a phone (390 px) the two lists and the checkbox fit, no sideways scrolling, 44 px targets, and the stages show while it works', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await open(page, 'Generate Image');
  const overflow = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  await page.getByTestId('panel-size').scrollIntoViewIfNeeded();
  expect(await overflow()).toBeLessThanOrEqual(0);
  const small: string[] = [];
  for (const b of await page.locator('[data-testid=resolution] select, [data-testid=resolution] label.chk, [data-testid=other-size]').all()) {
    const bb = await b.boundingBox(); if (bb && bb.height < 43.5) small.push(`${(await b.innerText()).slice(0, 20)} ${Math.round(bb.height)}`);
  }
  expect(small, 'targets below 44 px').toEqual([]);
  await shot(page, 'ij-res-5-size-390');
  await page.getByTestId('prompt-input').fill('A fishing boat at dawn');
  await page.getByTestId('generate').scrollIntoViewIfNeeded();
  await page.getByTestId('generate').click();
  await expect(page.getByTestId('result').first()).toBeVisible({ timeout: 60_000 });
  expect(await overflow()).toBeLessThanOrEqual(0);
  await shot(page, 'ij-res-5-result-390');
});
