// The "'target' is too long." fix and pictures-to-video in OpenJutsu Studio (0.13.2). Real Chrome, the real server, the engine double with the engine's real limits
// (target 120 characters) and its reference profile (nine pictures, no source video). Every assertion on what was sent reads the engine's own record.
//
//   MEDIA_E2E_ENGINE_PORT=8951 MEDIA_E2E_APP_PORT=8952 MEDIA_E2E_TMP=.e2e-h3-tmp npx playwright test -c playwright.media.config.ts studio-limits
import { test, expect, type Page } from '@playwright/test';
import { execFileSync } from 'node:child_process';
import { existsSync, mkdirSync } from 'node:fs';
import path from 'node:path';
import { MP, TMP } from '../playwright.media.config';
import { drop, FIX, fixtures, sha } from './helpers';

const F = fixtures();
const ENG = `http://127.0.0.1:${MP.engine}`;
const SCREENS = path.join(path.dirname(new URL(import.meta.url).pathname), 'screens');
test.use({ storageState: path.join(TMP, 'auth', 'owner.json') });
test.describe.configure({ mode: 'serial' });

const PICS = Array.from({ length: 4 }, (_, i) => {
  const out = path.join(FIX, `studio-lim-${i + 1}.png`);
  if (!existsSync(out)) execFileSync('ffmpeg', ['-nostdin', '-loglevel', 'error', '-y', '-f', 'lavfi', '-i', `color=c=0x${(i * 40 + 30).toString(16).padStart(2, '0')}${(i * 17 + 90).toString(16).padStart(2, '0')}c0:s=${96 + i * 8}x96`, '-frames:v', '1', out]);
  return out;
});
const engine = async (page: Page) => (await page.request.get(`${ENG}/__state`)).json();
const stepTo = (page: Page, id: string) => page.locator(`button[data-step="${id}"]`).click();
const shot = async (page: Page, name: string) => { await page.waitForTimeout(300); mkdirSync(SCREENS, { recursive: true }); return page.screenshot({ path: path.join(SCREENS, `studio-lim-${name}.png`) }); };

test.beforeEach(async ({ page }) => {
  const me = await (await page.request.get('/api/me')).json();
  for (const j of (await (await page.request.get('/api/studio/jobs')).json()) as any[]) if (['queued', 'running'].includes(j.status)) await page.request.post(`/api/media/jobs/${j.job}/cancel`, { data: {}, headers: { 'x-csrf-token': me.csrf } });
  await page.request.post(`${ENG}/__reset`);
  await page.request.post(`${ENG}/__control/config`, { data: { clock: 'manual' } });
  await page.setViewportSize({ width: 1440, height: 900 });
});

test('1 a subject description over the engine\'s 120 characters is stopped with the reason and a count; 120 runs and is sent whole', async ({ page }) => {
  await page.goto('/openjutsu?new=1');
  await drop(page, page.getByTestId('start'), [F.clip]);
  await expect(page.getByTestId('panel').getByRole('heading', { name: 'Prepare the video' })).toBeVisible({ timeout: 40_000 });
  await stepTo(page, 'operation');
  await page.getByTestId('modes').getByRole('radio', { name: /^Subject replacement/ }).click();
  const understand = page.getByRole('checkbox', { name: /I understand/ });
  if (await understand.count()) await understand.check();
  const input = page.getByTestId('subject-input');
  await input.fill('a'.repeat(121));
  const note = page.getByTestId('subject-limit');
  await expect(note).toContainText('up to 120 characters');
  await expect(page.getByTestId('subject-count')).toHaveText('121 / 120');
  await expect(note).toContainText('Shorten it by 1');
  await expect(input).toHaveAttribute('aria-invalid', 'true');
  await expect(input).toHaveValue('a'.repeat(121));                 // nothing was cut
  await stepTo(page, 'references');
  await page.locator('input[type=file][accept="image/*"]').setInputFiles([PICS[0]]);
  await expect(page.getByTestId('ref-gallery').locator('li[data-ref-index]')).toHaveCount(1, { timeout: 40_000 });
  await stepTo(page, 'generate');
  await expect(page.getByTestId('blockers')).toContainText('1 character too long');
  await expect(page.getByTestId('generate')).toBeDisabled();
  await shot(page, '1-too-long');
  await stepTo(page, 'operation');
  await input.fill('a'.repeat(120));
  await expect(page.getByTestId('subject-count')).toHaveText('120 / 120');
  await expect(input).toHaveAttribute('aria-invalid', 'false');
  await stepTo(page, 'generate');
  await expect(page.getByTestId('blockers')).toHaveCount(0);
  await page.getByTestId('generate').click();
  await expect(page.getByTestId('live-job')).toBeVisible({ timeout: 60_000 });
  const sub = (await engine(page)).submissions.at(-1);
  expect(sub.inputs.target).toBe('a'.repeat(120));
  expect(sub.inputs.prompt).toBe('a'.repeat(120));
});

test('2 pictures to video: no source video, Image 1 .. Image 3 in order, the prompt names them, and the engine receives them with the shape and length asked for', async ({ page }) => {
  await page.goto('/openjutsu?new=1');
  await expect(page.getByTestId('start')).toBeVisible();
  await page.getByTestId('start-pictures').click();
  await expect(page.getByTestId('panel').getByRole('heading', { name: 'Reference pictures' })).toBeVisible({ timeout: 20_000 });
  await expect(page.locator('nav[aria-label="Steps"] button')).toHaveCount(4);          // no Video and no Prepare step
  await page.locator('input[type=file][accept="image/*"]').setInputFiles(PICS.slice(0, 3));
  const tiles = page.getByTestId('ref-gallery').locator('li[data-ref-index]');
  await expect(tiles).toHaveCount(3, { timeout: 40_000 });
  await expect(tiles.locator('[data-testid="badge-used"]')).toHaveText(['Used as Image 1', 'Used as Image 2', 'Used as Image 3']);
  await expect(page.getByTestId('ref-tag-note')).toContainText('<Picture 1>');
  await stepTo(page, 'operation');
  const prompt = page.getByTestId('prompt-input');
  await prompt.fill('A walk:');
  await page.getByTestId('prompt-chip-1').click();
  await page.getByTestId('prompt-chip-3').click();
  await expect(prompt).toHaveValue('A walk: <Picture 1> <Picture 3> ');
  await expect(page.getByTestId('prompt-count')).toContainText('/ 2000');
  await shot(page, '2-prompt');
  await stepTo(page, 'model');
  await page.getByTestId('out-aspect').selectOption('9:16');
  await page.getByTestId('out-quality').selectOption('480p');
  await stepTo(page, 'generate');
  await expect(page.getByTestId('sum-prompt')).toContainText('<Picture 1> <Picture 3>');
  await expect(page.getByTestId('sum-used').locator('li')).toHaveCount(3);
  await expect(page.getByTestId('blockers')).toHaveCount(0);
  await page.getByTestId('generate').click();
  await expect(page.getByTestId('live-job')).toBeVisible({ timeout: 60_000 });
  const st = await engine(page);
  const sub = st.submissions.at(-1);
  expect(sub.profile).toBe('openjutsu-reference-video');
  expect(sub.inputs.video).toBeUndefined();
  expect(sub.inputs.prompt).toBe('A walk: <Picture 1> <Picture 3>');
  expect(sub.inputs.aspect).toBe('9:16'); expect(sub.inputs.resolution).toBe('480p');
  expect(sub.files.refs.map((f: any) => f.sha256)).toEqual(PICS.slice(0, 3).map(sha));        // the three pictures, in the order shown
  await shot(page, '2-generated');
});
