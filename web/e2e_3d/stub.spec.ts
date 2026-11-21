// 3D Studio in real Chrome against the real Semechka server, with the Spark's two services replaced by doubles that speak their real HTTP contracts.
// Driven here: waiting for memory (the state the Spark is really in), progress, failure, cancel, the multi-view slots, history after a reload, the viewer on a
// real textured GLB (orbit, wireframe, geometry, textured, pictures in the file) and downloads that are byte-for-byte what the service holds.
//   S3D_E2E_ENGINE_PORT=.. npx playwright test -c playwright.studio3d.config.ts
import { test, expect, type Page } from '@playwright/test';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { TMP } from '../playwright.studio3d.config';
import { jpgLike, openStudio, png, reconJobs, recon, rows, s3d, shot, stagePixels, stubJobs, torus } from './helpers';

test.use({ storageState: path.join(TMP, 'auth', 'owner.json'), actionTimeout: 15_000 });
test.describe.configure({ mode: 'serial' });
const sha = (b: Buffer) => createHash('sha256').update(b).digest('hex');
const status = (page: Page) => page.getByTestId('job-status');
const NOT_INSTALLED = 'environment not installed';

test.beforeAll(async ({ request }) => { await s3d(request, '/__test/state', { pretty: true }); await recon(request, '/__test/state', { pretty: true }); });

test('3D Studio is listed under Experiments and opens with the real tabs', async ({ page }) => {
  await page.goto('/experimental');
  await page.getByRole('link', { name: /3D Studio/ }).click();
  await expect(page).toHaveURL(/\/studio3d/);
  await expect(page.getByRole('heading', { name: '3D Studio', level: 1 })).toBeVisible();
  await expect(page.getByRole('tab')).toHaveText(['Image to 3D', 'Photos to 3D', 'Analyse photos', 'Mesh tools']);
  await expect(page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name: 'Experiments' })).toHaveAttribute('aria-current', 'page');
  await expect(page.getByTestId('spark-status')).toContainText('52 GiB of memory available');
  await expect(page.getByTestId('history3d')).toContainText('No 3D jobs yet');
  await shot(page, '01-empty');
});

test('a model that is not installed is shown as unavailable with the reason, and cannot be chosen', async ({ page, request }) => {
  await s3d(request, '/__test/state', { installed: { hunyuan21: false } });
  await openStudio(page);
  const m = page.getByTestId('model-hunyuan21');
  await expect(m).toBeDisabled();
  await expect(page.locator('label.m', { has: m })).toContainText('Not installed on the Spark');
  await expect(page.locator('label.m', { has: m })).not.toContainText('/home/');
  await expect(page.getByTestId('model-trellis2')).toBeChecked();
  await s3d(request, '/__test/state', { installed: { hunyuan21: true } });
});

test('one picture: Start waits for a picture, the Spark being short of memory is explained, the job waits as waiting (not as an error), then cancel', async ({ page, request }) => {
  await s3d(request, '/__test/state', { admit: false, wait_reason: 'swap is 100% used (limit 85%)', memory: { avail_gib: 18.8, swap_used_frac: 0.996 } });
  await openStudio(page);
  await expect(page.getByTestId('start-job')).toBeDisabled();
  await expect(page.getByTestId('why')).toHaveText('Add a picture.');
  await expect(page.getByTestId('memory-note')).toContainText('swap is 100% used (jobs wait above 85%)');
  await expect(page.getByTestId('memory-note')).toContainText('18.8 GiB of memory is available and the job needs about 30 GiB plus a 16 GiB reserve');
  await page.getByTestId('one-input').setInputFiles(png('chair.png'));
  await expect(page.getByTestId('one-items').locator('li')).toHaveCount(1);
  await expect(page.getByTestId('one-items')).toContainText('512 × 512');
  await expect(page.getByTestId('start-job')).toBeEnabled();
  await page.getByTestId('seed').fill('42');
  await page.getByTestId('resolution').selectOption('512');
  await page.getByTestId('start-job').click();
  const res = page.getByTestId('job-result');
  await expect(res).toContainText('chair');
  await expect(status(page)).toHaveText('Waiting for memory');
  await expect(page.getByTestId('wait-reason')).toContainText('swap is 100% used (limit 85%)');
  await expect(page.getByTestId('job-error')).toHaveCount(0);
  await expect(rows(page)).toHaveCount(1);
  await expect(rows(page).first()).toContainText('waiting for memory');
  const [id] = await stubJobs(request);
  const sent = await (await request.get(`http://127.0.0.1:${(await import('../playwright.studio3d.config')).PORTS.s3d}/api/jobs/${id}`, { headers: { authorization: 'Bearer s3d-test-token-7d1f0c9b5a3e44f2' } })).json();
  expect(sent.params).toMatchObject({ seed: 42, resolution: 512 });
  await shot(page, '02-waiting');
  await page.getByTestId('cancel-job').click();
  await expect(status(page)).toHaveText('Cancelled');
  await expect(rows(page).first().locator('.chip')).toHaveText('Cancelled');
  await s3d(request, '/__test/state', { admit: true });
});

test('a running job shows the service\'s real stage and progress and a failure shows a readable error without the Spark\'s paths', async ({ page, request }) => {
  await openStudio(page);
  await page.getByTestId('one-input').setInputFiles(png('chair.png'));
  await expect(page.getByTestId('start-job')).toBeEnabled();
  await page.getByTestId('start-job').click();
  await expect(status(page)).toHaveText('Queued');
  const ids = await stubJobs(request); const id = ids[ids.length - 1];
  await s3d(request, `/__test/run/${id}?progress=0.4&stage=${encodeURIComponent('TRELLIS.2 image to 3D')}`);
  await expect(status(page)).toHaveText('Running', { timeout: 15_000 });
  await expect(page.getByTestId('job-stage')).toHaveText('TRELLIS.2 image to 3D');
  await expect(page.getByRole('progressbar', { name: 'Progress' })).toHaveAttribute('aria-valuenow', '40');
  await s3d(request, `/__test/fail/${id}`, {});
  await expect(status(page)).toHaveText('Failed', { timeout: 15_000 });
  await expect(page.getByTestId('job-error')).toContainText('CUDA out of memory');
  await expect(page.getByTestId('job-error')).not.toContainText('/home/');
  await page.getByRole('button', { name: 'Show the service log' }).click();
  await expect(page.locator('.log pre')).toContainText('start');
  await expect(page.locator('.log pre')).not.toContainText('/home/');
  await shot(page, '03-failed');
});

test('a finished textured model opens in the viewer: orbit, wireframe, geometry, textured, pictures in the file, statistics, downloads', async ({ page, request }) => {
  await openStudio(page);
  await page.getByTestId('one-input').setInputFiles(png('mug.png', 600, 600, 2));
  await page.getByTestId('start-job').click();
  await expect(status(page)).toHaveText('Queued');
  const ids = await stubJobs(request); const id = ids[ids.length - 1];
  await s3d(request, `/__test/finish/${id}`, { textured: true });
  await expect(status(page)).toHaveText('Done', { timeout: 15_000 });
  const v = page.getByTestId('viewer3d');
  await expect(v).toHaveAttribute('data-state', 'ready', { timeout: 20_000 });
  await expect(v).toHaveAttribute('data-tris', '3136');
  await expect(v).toHaveAttribute('data-channels', '1');
  await expect(page.getByTestId('channel')).toHaveCount(1);
  await expect(page.getByTestId('mesh-stats')).toContainText('Triangles');
  await expect(page.getByTestId('mesh-stats')).toContainText('Textured');
  await expect(page.getByText('AI-generated model. Its shape, proportions')).toBeVisible();
  const textured = await stagePixels(page);
  const stage = page.locator('.v3 .stage');
  const box = (await stage.boundingBox())!;
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.down(); await page.mouse.move(box.x + box.width / 2 + 120, box.y + box.height / 2 + 40, { steps: 8 }); await page.mouse.up();
  await expect.poll(() => stagePixels(page)).not.toBe(textured);                          // orbit changed the picture
  await page.getByTestId('reset-view').click();
  await expect.poll(() => stagePixels(page)).toBe(textured);                              // reset brings back exactly the first view
  await page.getByTestId('mode-wireframe').click();
  await expect(v).toHaveAttribute('data-mode', 'wireframe');
  const wire = await stagePixels(page); expect(wire).not.toBe(textured);
  await shot(page, '04-wireframe');
  await page.getByTestId('mode-geometry').click();
  const geo = await stagePixels(page); expect(geo).not.toBe(wire); expect(geo).not.toBe(textured);
  await page.getByTestId('mode-textured').click();
  await expect.poll(() => stagePixels(page)).toBe(textured);
  await page.getByTestId('channel').click();
  await expect(page.getByRole('dialog', { name: 'Base colour' })).toBeVisible();
  await page.keyboard.press('Escape');
  await shot(page, '05-viewer-textured');
  // scroll zoom
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
  await page.mouse.wheel(0, -600);
  await expect.poll(() => stagePixels(page)).not.toBe(textured);
  // the download is what the service holds
  const [dl] = await Promise.all([page.waitForEvent('download'), page.getByTestId('download').first().click()]);
  const got = readFileSync(await dl.path());
  const upstream = await request.get(`http://127.0.0.1:${(await import('../playwright.studio3d.config')).PORTS.s3d}/api/jobs/${id}/files/result.glb`, { headers: { authorization: 'Bearer s3d-test-token-7d1f0c9b5a3e44f2' } });
  expect(sha(got)).toBe(sha(Buffer.from(await upstream.body())));
  expect(dl.suggestedFilename()).toBe('result.glb');
});

test('OBJ is created by an export job when the result has none, then downloads', async ({ page, request }) => {
  await openStudio(page);
  await rows(page).filter({ hasText: 'mug' }).first().getByRole('button', { name: /^Open/ }).click();
  await expect(page.getByTestId('viewer3d')).toHaveAttribute('data-state', 'ready', { timeout: 20_000 });
  await page.getByTestId('make-obj').click();
  await expect(page.getByTestId('job-result')).toContainText('mug (OBJ)');
  await expect(status(page)).toHaveText('Queued');
  const ids = await stubJobs(request); const id = ids[ids.length - 1];
  await s3d(request, `/__test/finish/${id}`, {});
  await expect(status(page)).toHaveText('Done', { timeout: 15_000 });
  await expect(page.getByTestId('download').filter({ hasText: 'result.obj' })).toBeVisible();
  const [dl] = await Promise.all([page.waitForEvent('download'), page.getByTestId('download').filter({ hasText: 'result.obj' }).click()]);
  expect(readFileSync(await dl.path(), 'utf8')).toContain('o tri');
  await expect(page.getByTestId('viewer3d')).toHaveAttribute('data-state', 'ready', { timeout: 20_000 });
  await expect(page.getByRole('button', { name: 'Back to the model this was made from' })).toBeVisible();
});

test('multi-view: the model takes a fixed view set, pictures fill the slots in order, a repeated picture is refused', async ({ page, request }) => {
  await openStudio(page);
  await page.getByTestId('model-hunyuan2mv').check();
  await expect(page.getByText('takes a fixed set of views')).toBeVisible();
  await expect(page.getByTestId('start-job')).toBeDisabled();
  await expect(page.getByTestId('why')).toHaveText('Fill the front, back, left and right slots.');
  await page.getByTestId('mv-input').setInputFiles([png('v1.png', 512, 512, 1), png('v2.png', 512, 512, 2), png('v3.png', 512, 512, 3), png('v4.png', 512, 512, 4)]);
  await expect(page.getByTestId('slot-select-right')).toHaveValue(/t\d+/, { timeout: 15_000 });
  await expect(page.getByTestId('slot-front').locator('img')).toHaveAttribute('alt', /front view: v1\.png/);
  await expect(page.getByTestId('slot-right').locator('img')).toHaveAttribute('alt', /right view: v4\.png/);
  await expect(page.getByTestId('slot-top').locator('img')).toHaveCount(0);
  await page.getByTestId('slot-select-back').selectOption({ label: 'v1.png' });
  await expect(page.getByTestId('why')).toHaveText('Each view needs its own picture.');
  await expect(page.getByTestId('start-job')).toBeDisabled();
  await page.getByTestId('slot-select-back').selectOption({ label: 'v2.png' });
  await expect(page.getByTestId('start-job')).toBeEnabled();
  await shot(page, '06-multiview');
  await page.getByTestId('start-job').click();
  await expect(page.getByTestId('job-result')).toContainText('v1');
  const ids = await stubJobs(request); const id = ids[ids.length - 1];
  const j = await (await request.get(`http://127.0.0.1:${(await import('../playwright.studio3d.config')).PORTS.s3d}/api/jobs/${id}`, { headers: { authorization: 'Bearer s3d-test-token-7d1f0c9b5a3e44f2' } })).json();
  expect(Object.keys(j.params.views).sort()).toEqual(['back', 'front', 'left', 'right']);
  await page.getByTestId('cancel-job').click();
  await expect(status(page)).toHaveText('Cancelled');
});

test('several pictures with a one-picture model: choose one, or make one model per picture', async ({ page }) => {
  await openStudio(page);
  const before = await rows(page).count();
  await page.getByTestId('one-input').setInputFiles([png('a.png', 400, 400, 1), png('b.png', 400, 400, 2), png('c.png', 400, 400, 3)]);
  await expect(page.getByTestId('one-items').locator('li')).toHaveCount(3);
  await expect(page.getByRole('button', { name: 'a.png, chosen' })).toBeVisible();      // the first picture is chosen for you
  await page.getByRole('button', { name: 'b.png', exact: true }).click();
  await expect(page.getByRole('button', { name: 'b.png, chosen' })).toBeVisible();
  await expect(page.getByRole('button', { name: 'a.png, chosen' })).toHaveCount(0);
  await page.getByTestId('start-all').click();
  await expect(rows(page)).toHaveCount(before + 3);
  for (const t of ['a', 'b', 'c']) await expect(rows(page).filter({ has: page.getByRole('button', { name: `Open ${t}`, exact: true }) })).toHaveCount(1);
  for (const t of ['a', 'b', 'c']) await page.getByRole('button', { name: `Cancel ${t}`, exact: true }).click();
  for (const t of ['a', 'b', 'c']) await expect(rows(page).filter({ has: page.getByRole('button', { name: `Open ${t}`, exact: true }) }).locator('.chip')).toHaveText('Cancelled');
});

test('the history is the server\'s: still here after a reload, and opening a row shows its result', async ({ page }) => {
  await openStudio(page);
  const n = await rows(page).count();
  expect(n).toBeGreaterThanOrEqual(5);
  await page.reload();
  await expect(rows(page)).toHaveCount(n);
  await rows(page).filter({ hasText: 'mug' }).last().getByRole('button', { name: /^Open/ }).click();
  await expect(page.getByTestId('viewer3d')).toHaveAttribute('data-state', 'ready', { timeout: 20_000 });
  const keep = await rows(page).count();
  await rows(page).filter({ hasText: 'Failed' }).first().getByRole('button', { name: /Remove .* from the history/ }).click();
  await page.getByRole('button', { name: 'Remove', exact: true }).click();
  await expect(rows(page)).toHaveCount(keep - 1);
  await page.reload();
  await expect(rows(page)).toHaveCount(keep - 1);
});

test('reference analysis: the table of viewpoints, the recommendation, and the reasoning collapsed', async ({ page, request }) => {
  await openStudio(page, 'analyse');
  await expect(page.getByTestId('start-analysis')).toBeDisabled();
  await page.getByTestId('an-input').setInputFiles([png('r1.png', 500, 400, 1), png('r2.png', 500, 400, 2)]);
  await page.getByTestId('an-subject').fill('a motorbike');
  await expect(page.getByTestId('start-analysis')).toBeEnabled();
  await page.getByTestId('start-analysis').click();
  await expect(page.getByTestId('job-result')).toContainText('2 photos of a motorbike');
  const ids = await stubJobs(request); const id = ids[ids.length - 1];
  await s3d(request, `/__test/finish/${id}`, {});
  const an = page.getByTestId('analysis');
  await expect(an).toBeVisible({ timeout: 15_000 });
  await expect(an.locator('tbody tr')).toHaveCount(1);
  await expect(an.locator('tbody tr').first()).toContainText('r1.png');
  await expect(an.locator('tbody tr').first()).toContainText('front');
  await expect(an.locator('tbody tr').first()).toContainText('90%');
  await expect(an).toContainText('Multi-view generation (Hunyuan3D-2mv)');
  await expect(an).toContainText('Only the front is shown.');
  const d = an.locator('details');
  await expect(d).not.toHaveAttribute('open', '');
  await d.locator('summary').click();
  await expect(d).toContainText('The first photo shows a front view.');
  await shot(page, '07-analysis');
});

test('photo reconstruction: a project, photos, a started run with its real stages, then the measured-or-not label and the model', async ({ page, request }) => {
  await openStudio(page, 'photos');
  await page.getByTestId('recon-name').fill('Surron LBX');
  await page.getByTestId('recon-create').click();
  await expect(page.getByTestId('recon-project')).toContainText('Surron LBX');
  await expect(page.getByTestId('recon-start')).toBeDisabled();
  await page.getByTestId('recon-input').setInputFiles(Array.from({ length: 9 }, (_, i) => jpgLike(`p${i}.png`, i)));
  await expect(page.getByTestId('recon-photos').locator('li')).toHaveCount(9, { timeout: 15_000 });
  await page.getByRole('button', { name: 'Exclude p0.png' }).click();
  await expect(page.getByText('8 of 9 photos will be used')).toBeVisible();
  await expect(page.getByTestId('recon-start')).toBeEnabled();
  await page.getByTestId('recon-start').click();
  await expect(page.getByTestId('job-result')).toContainText('Surron LBX');
  const [rid] = await reconJobs(request);
  await recon(request, `/__test/run/${rid}?done=3&frac=0.5`);
  await expect(page.getByTestId('job-stage')).toHaveText('Dense geometry', { timeout: 15_000 });
  await expect(page.locator('.stages li.running')).toContainText('Dense geometry');
  await expect(page.locator('.stages li.done')).toHaveCount(3);
  await shot(page, '08-recon-running');
  await recon(request, `/__test/finish/${rid}`);
  await expect(status(page)).toHaveText('Done', { timeout: 15_000 });
  await expect(page.getByTestId('scale-label')).toContainText('Unscaled: sizes are in arbitrary model units');
  await expect(page.getByTestId('scale-label')).toContainText('measured from your photos');
  await expect(page.getByTestId('recon-stats')).toContainText('30 of 31');
  await expect(page.getByTestId('viewer3d')).toHaveAttribute('data-state', 'ready', { timeout: 20_000 });
  await expect(page.getByText('The viewer shows the lighter preview')).toBeVisible();
  await shot(page, '09-recon-done');
});

test('mesh tools: a file opened on this computer is shown at once, then a tool runs on the server', async ({ page, request }) => {
  await openStudio(page, 'mesh');
  await expect(page.getByTestId('start-mesh')).toBeDisabled();
  await page.getByTestId('mesh-input').setInputFiles(torus());
  await expect(page.getByTestId('viewer3d')).toHaveAttribute('data-state', 'ready', { timeout: 20_000 });
  await expect(page.getByTestId('viewer3d')).toHaveAttribute('data-tris', '3136');
  await expect(page.getByTestId('channel')).toHaveCount(1);
  await page.getByTestId('mesh-op').selectOption('scale');
  await expect(page.getByTestId('start-mesh')).toBeDisabled();
  await expect(page.getByTestId('why')).toHaveText('Give the real length of that side.');
  await page.getByTestId('scale-target').fill('0.6');
  await page.getByTestId('mesh-format').selectOption('obj');
  await page.getByTestId('start-mesh').click();
  await expect(page.getByTestId('job-result')).toContainText('torus');
  const ids = await stubJobs(request); const id = ids[ids.length - 1];
  await s3d(request, `/__test/finish/${id}`, {});
  await expect(status(page)).toHaveText('Done', { timeout: 15_000 });
  await expect(page.getByTestId('download').filter({ hasText: 'result.obj' })).toBeVisible();
  await shot(page, '10-mesh');
});

test('phone width: the studio, a waiting job and the viewer fit without sideways scrolling', async ({ page, request }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openStudio(page);
  const wide = () => page.evaluate(() => {
    const vw = document.documentElement.clientWidth, bad: string[] = [];
    for (const el of Array.from(document.querySelectorAll('body *'))) {
      const r = el.getBoundingClientRect();
      if (r.width && (r.right > vw + 1 || r.left < -1) && !el.closest('.tabs, .tablewrap, .grid, .chs, .stages, .skip') && !el.classList.contains('skip')) bad.push(`${el.tagName.toLowerCase()}.${(el as HTMLElement).className?.toString?.().slice(0, 40)} ${Math.round(r.left)}..${Math.round(r.right)}`);
    }
    return { over: document.documentElement.scrollWidth - vw, bad: bad.slice(0, 8) };
  }).then((r) => { if (r.over > 0 || r.bad.length) console.log('OVERFLOW', r.over, r.bad.join(' | ')); return r.over > 0 || r.bad.length ? 1 : 0; });
  expect(await wide()).toBeLessThanOrEqual(0);
  await shot(page, '11-phone-top');
  await rows(page).filter({ hasText: 'mug' }).last().getByRole('button', { name: /^Open/ }).click();
  await expect(page.getByTestId('viewer3d')).toHaveAttribute('data-state', 'ready', { timeout: 20_000 });
  expect(await wide()).toBeLessThanOrEqual(0);
  await page.getByTestId('viewer3d').scrollIntoViewIfNeeded();
  await shot(page, '12-phone-viewer');
  await openStudio(page, 'image');
  await page.getByTestId('model-hunyuan2mv').check();
  expect(await wide()).toBeLessThanOrEqual(0);
  await shot(page, '13-phone-multiview');
  await openStudio(page, 'analyse');
  expect(await wide()).toBeLessThanOrEqual(0);
  void request;
});
