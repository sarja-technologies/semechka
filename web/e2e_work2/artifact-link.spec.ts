// The chat's Artifacts link: it shows for each run that saved artifacts (its snapshot count, or the artifacts its live events
// brought), and opening a chat with several finished runs opens no event stream for them (only the chat's latest run is
// followed, as before). The scripted research runs each publish one report, so every real run has a link. One run's snapshot
// is made to count no artifacts (page.route), to prove a run without any shows no link. Clicking a link lists only that run's
// artifacts in the right panel. Not run yet: real backend (playwright.work2-real.config.ts).
import { expect, openConversation, test } from './support';

const W = '/api/work/v2';

test('finished runs open no event streams; each run with artifacts has its link, and it lists only that run\'s artifacts', async ({ page, person }) => {
  const p = await person.profile('Artifact link', { mode: 'auto' });
  const prj = await person.project(p.id, 'Links');
  const first = await person.finishedRun({ pid: p.id, prj: prj.id, text: 'Size up the first market' });
  const second = await person.finishedRun({ pid: p.id, prj: prj.id, text: 'Size up the second market', cid: first.cid });
  const third = await person.finishedRun({ pid: p.id, prj: prj.id, text: 'Size up the third market', cid: first.cid });

  // a made-up snapshot for the first run only: it saved nothing, so it must show no link (the others keep the real data)
  await page.route(new RegExp(`${W}/runs/${first.rid}$`), async (route) => {
    const res = await route.fetch();
    const json = await res.json();
    await route.fulfill({ response: res, json: { ...json, artifact_count: 0, artifacts: [] } });
  });

  const streams: string[] = [];
  page.on('request', (r) => { const m = /\/runs\/([^/]+)\/events/.exec(r.url()); if (m) streams.push(m[1]); });

  // the real artifacts of each run, from the server (a separate client: not the made-up snapshot above)
  const idsOf = async (rid: string) => ((await person.api.get(`${W}/runs/${rid}`)).artifacts as { artifact_id: string }[]).map((a) => a.artifact_id);
  const secondIds = await idsOf(second.rid);
  const thirdIds = await idsOf(third.rid);
  expect(secondIds.length).toBeGreaterThan(0);
  expect(thirdIds.length).toBeGreaterThan(0);

  await openConversation(page, first.cid);
  // one link per run that saved artifacts (the second and third), none on the first, whose snapshot says it saved nothing
  await expect(page.getByTestId('run-artifacts')).toHaveCount(2);
  await expect(page.locator(`.answer[data-answer-run="${first.rid}"] [data-testid="run-artifacts"]`)).toHaveCount(0);
  await expect(page.locator(`.answer[data-answer-run="${second.rid}"] [data-testid="run-artifacts"]`)).toHaveCount(1);
  await expect(page.locator(`.answer[data-answer-run="${third.rid}"] [data-testid="run-artifacts"]`)).toHaveCount(1);
  // every answer shows its own measured speed, not only the latest one (the older runs are never replayed)
  for (const { rid } of [first, second, third]) {
    expect((await person.api.get(`${W}/runs/${rid}`)).answer_speed?.tokens_per_s, 'the server measured this answer').toBeGreaterThan(0);
    await expect(page.locator(`.answer[data-answer-run="${rid}"]`).getByTestId('tok-per-s').locator('[aria-hidden="true"]')).toHaveText(/^\d+(\.\d)? tok\/s$/);
  }
  // only the chat's latest run is followed (its stream closes after its replay); no other finished run is streamed
  expect(streams.every((id) => id === third.rid)).toBe(true);

  // the second run's link lists its own artifacts, though that run was never replayed, and none of the third's
  const panel = page.getByTestId('right-panel');
  await page.locator(`.answer[data-answer-run="${second.rid}"] [data-testid="run-artifacts"]`).click();
  await expect(panel.locator('[data-row^="artifact:"]')).toHaveCount(secondIds.length);
  for (const id of secondIds) await expect(panel.locator(`[data-row="artifact:${id}"]`)).toBeVisible();
  for (const id of thirdIds) await expect(panel.locator(`[data-row="artifact:${id}"]`)).toHaveCount(0);
  expect(streams.every((id) => id === third.rid)).toBe(true);

  // the third run's link lists its own artifacts, and none of the second's
  await page.locator(`.answer[data-answer-run="${third.rid}"] [data-testid="run-artifacts"]`).click();
  await expect(panel.locator('[data-row^="artifact:"]')).toHaveCount(thirdIds.length);
  for (const id of thirdIds) await expect(panel.locator(`[data-row="artifact:${id}"]`)).toBeVisible();
  for (const id of secondIds) await expect(panel.locator(`[data-row="artifact:${id}"]`)).toHaveCount(0);

  // the link always shows the run's list, even when an artifact was left open in the panel
  const row = panel.locator(`button.row[data-row="artifact:${thirdIds[0]}"]`);
  await row.click();
  await expect(panel.getByTestId('artifact-preview')).toBeVisible();
  await page.locator(`.answer[data-answer-run="${third.rid}"] [data-testid="run-artifacts"]`).click();
  await expect(panel.getByTestId('artifact-preview')).toHaveCount(0);
  await expect(row).toBeVisible();
});
