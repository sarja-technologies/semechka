// Following the bottom (0.22.5): a conversation and an agent's chat stay at their bottom while their content grows, at 1440 and
// 390; scrolling up stops following and does not get pulled back; returning to the bottom, or sending, follows again. The run
// is the scripted [[slow]] (or [[watch]]) fixture with the test model. Gaps are sampled on every animation frame, so a
// bottom that is only caught at the end of the stream would show.
import { expect, shot, startConversation, test, TOPIC } from './support';

const VIEWS = [{ width: 1440, height: 900 }, { width: 390, height: 844 }];

/** The distance from the bottom of the scroll box, sampled on every frame while it can scroll. */
async function sampleGaps(page: import('@playwright/test').Page, start: boolean) {
  if (!start) return page.evaluate(() => { const w = window as any; cancelAnimationFrame(w.__follow_raf); return (w.__follow_gaps as number[]) ?? []; });
  await page.evaluate(() => {
    const w = window as any;
    w.__follow_gaps = [];
    const f = () => {
      const b = document.querySelector('.scroll') as HTMLElement | null;
      if (b && b.scrollHeight > b.clientHeight) w.__follow_gaps.push(b.scrollHeight - b.scrollTop - b.clientHeight);
      w.__follow_raf = requestAnimationFrame(f);
    };
    f();
  });
  return [];
}
const gap = (page: import('@playwright/test').Page) => page.evaluate(() => { const b = document.querySelector('.scroll') as HTMLElement; return b.scrollHeight - b.scrollTop - b.clientHeight; });
const scrollTopOf = (page: import('@playwright/test').Page) => page.evaluate(() => (document.querySelector('.scroll') as HTMLElement).scrollTop);
async function wheelAt(page: import('@playwright/test').Page, dy: number) {
  const b = await page.locator('.scroll').first().boundingBox();
  await page.mouse.move(b!.x + b!.width / 2, b!.y + b!.height / 2);
  await page.mouse.wheel(0, dy);
  await page.waitForTimeout(150);
}

test('a conversation stays at its bottom while its answer streams, from the first word to the last, at 1440 and 390', async ({ page, person }) => {
  test.setTimeout(420_000);
  await person.profile('Follow', { mode: 'full' });
  for (const vp of VIEWS) {
    await page.setViewportSize(vp);
    await page.goto('/work');
    await startConversation(page, `[[slow]] ${TOPIC}`);
    await sampleGaps(page, true);
    await expect(page.locator('.answer').first()).toBeVisible({ timeout: 240_000 });
    const gaps = await sampleGaps(page, false);
    console.log(`${vp.width} conversation: ${gaps.length} frames, largest gap ${Math.max(0, ...gaps)}`);
    expect(gaps.length, 'the answer grew over many frames').toBeGreaterThan(20);
    expect(Math.max(0, ...gaps), `${vp.width}: the bottom stayed in view while it streamed`).toBeLessThanOrEqual(4);
    expect(await gap(page)).toBeLessThanOrEqual(4);
    await shot(page, `follow-conversation-${vp.width}-light`);
  }
});

test('scrolling up while it streams stays where it is, and coming back to the bottom follows again', async ({ page, person }) => {
  test.setTimeout(300_000);
  await person.profile('Follow up', { mode: 'full' });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/work');
  await startConversation(page, `[[slow]] ${TOPIC}`);
  await expect(page.locator('section.run').first().getByTestId('live-text')).toBeVisible({ timeout: 120_000 });
  await expect.poll(() => page.evaluate(() => (document.querySelector('.scroll') as HTMLElement).scrollHeight > (document.querySelector('.scroll') as HTMLElement).clientHeight + 300)).toBe(true);

  // a little up, with the mouse: the position must now stay put while the text keeps arriving
  await wheelAt(page, -240);
  const at = await scrollTopOf(page);
  expect(await gap(page)).toBeGreaterThan(40);
  const grown = await page.evaluate(() => (document.querySelector('.scroll') as HTMLElement).scrollHeight);
  await expect.poll(() => page.evaluate(() => (document.querySelector('.scroll') as HTMLElement).scrollHeight), { timeout: 60_000 }).toBeGreaterThan(grown + 80);
  expect(Math.abs((await scrollTopOf(page)) - at), 'not pulled back while text arrived').toBeLessThanOrEqual(3);
  await shot(page, 'follow-scrolled-up-1440-light');

  // back to the bottom: following starts again, and the next words are followed
  for (let i = 0; i < 40 && (await gap(page)) > 2; i++) await wheelAt(page, 600);
  expect(await gap(page)).toBeLessThanOrEqual(2);
  const stillStreaming = page.locator('section.run').first().getByTestId('live-text');
  if (await stillStreaming.isVisible()) {
    await sampleGaps(page, true);
    await page.waitForTimeout(3_000);
    const gaps = await sampleGaps(page, false);
    expect(Math.max(0, ...gaps), 'followed again after returning to the bottom').toBeLessThanOrEqual(4);
  }
});

test('sending a message from a scrolled-up conversation goes to its bottom', async ({ page, person }) => {
  test.setTimeout(240_000);
  const prof = await person.profile('Follow send', { mode: 'full' });
  const { cid } = await person.send({ pid: prof.id, text: `[[slow]] ${TOPIC}` });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`/work/c/${cid}`);
  await expect(page.locator('.answer').first()).toBeVisible({ timeout: 240_000 });
  await expect.poll(() => page.evaluate(() => (document.querySelector('.scroll') as HTMLElement).scrollHeight > (document.querySelector('.scroll') as HTMLElement).clientHeight + 300)).toBe(true);
  await wheelAt(page, -900);
  expect(await gap(page)).toBeGreaterThan(40);
  const box = page.getByLabel('Message', { exact: true });
  await box.fill('one more question');
  await box.press('Enter');
  await expect(page.locator('.you .bubble').last()).toContainText('one more question');
  await expect.poll(() => gap(page), { timeout: 30_000 }).toBeLessThanOrEqual(2);
});

test('opening, reloading and switching a long conversation starts at its bottom', async ({ page, person }) => {
  test.setTimeout(300_000);
  const prof = await person.profile('Follow open', { mode: 'full' });
  const a = await person.send({ pid: prof.id, text: `[[slow]] ${TOPIC}` });
  const b = await person.send({ pid: prof.id, text: 'Question B: a short one' });
  await page.setViewportSize({ width: 390, height: 844 });
  for (const cid of [a.cid, b.cid, a.cid]) {
    await page.goto(`/work/c/${cid}`);
    await expect(page.locator('.answer').first()).toBeVisible({ timeout: 240_000 });
    await expect.poll(() => gap(page), { timeout: 20_000 }).toBeLessThanOrEqual(4);
  }
  await page.reload();
  await expect(page.locator('.answer').first()).toBeVisible({ timeout: 60_000 });
  await expect.poll(() => gap(page), { timeout: 20_000 }).toBeLessThanOrEqual(4);
  await shot(page, 'follow-reload-390-light');
});

test('an agent chat opens at its bottom, and going back goes to the conversation bottom', async ({ page, person }) => {
  test.setTimeout(300_000);
  await person.profile('Follow chat', { mode: 'full' });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/work');
  await startConversation(page, '[[watch]] Build the market page and check its numbers');
  const side = page.getByTestId('running-agents');
  await expect(side.getByRole('button', { name: /Write the page/ })).toBeVisible({ timeout: 30_000 });
  await side.getByRole('button', { name: /Write the page/ }).click();
  await expect(page.getByTestId('agent-detail')).toBeVisible();
  await expect.poll(() => gap(page), { timeout: 20_000 }).toBeLessThanOrEqual(4);
  await sampleGaps(page, true);
  await page.waitForTimeout(2_000);
  const gaps = await sampleGaps(page, false);
  console.log(`agent chat: ${gaps.length} frames, largest gap ${Math.max(0, ...gaps)}`);
  expect(Math.max(0, ...gaps)).toBeLessThanOrEqual(4);
  await shot(page, 'follow-agent-chat-1440-light');
  await page.getByTestId('back-to-conversation').click();
  await expect.poll(() => gap(page), { timeout: 20_000 }).toBeLessThanOrEqual(4);
});
