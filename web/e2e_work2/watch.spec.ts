// Watching agents work (0.22.2): the model's thought is on screen as it streams and stays there afterwards; a page opened in
// the middle of a thought shows it from its first word; the sidebar lists every running agent with what it does, and picking
// one shows it live, and the conversation shows what every helper thinks and says, also from another page and on a phone.
import AxeBuilder from '@axe-core/playwright';
import type { Locator } from '@playwright/test';
import { expect, noOverflow, shot, startConversation, test } from './support';

test('thoughts stream in full, survive a reload, and the sidebar opens any running agent', async ({ page, person }) => {
  await person.profile('Watching', { mode: 'full' });
  await page.goto('/work');
  await startConversation(page, '[[watch]] Build the market page and check its numbers');
  const run = page.locator('section.run').first();
  const side = page.getByTestId('running-agents');

  // the lead's own words, while it thinks; a reload in the middle of the thought loses none of it
  const thought = run.getByTestId('thinking').last();
  await expect(thought).toContainText('The page needs a clear table');
  await page.reload();
  await expect(thought).toContainText('Two parts stand out here. The page needs a clear table');

  // the sidebar lists the lead and both helpers, each with what it really does
  await expect(side.getByRole('button')).toHaveCount(3, { timeout: 30_000 });
  await expect(side.getByRole('button', { name: /Main agent/ })).toContainText('Waiting for 2 agents', { timeout: 20_000 });
  await expect(side.getByRole('button', { name: /Check the numbers/ })).toContainText(/segments|total|fourteen|Nine|shares/, { timeout: 20_000 });
  // the lead's finished thought is still there, above what it said
  const step = run.locator('.step', { hasText: 'I will start two helpers.' });
  await expect(step.getByTestId('thinking')).toContainText('Two parts stand out here.');
  // each thought is whole, also when its last words arrive after its step was saved
  await expect(step.getByTestId('thinking')).toContainText('wait for both results and compare them.');
  await expect(run.locator('.step').nth(1).getByTestId('thinking')).toHaveText('Let me work it out.', { timeout: 10_000 });

  // nothing opened by itself: the conversation itself shows what each helper thinks and says; what they run is folded
  await expect(page.getByTestId('right-panel')).toBeHidden();
  const helper = (name: string) => run.getByTestId('helper').filter({ hasText: name });
  await expect(helper('Write the page').getByTestId('thinking').last()).toContainText('The reader wants the total first.', { timeout: 20_000 });
  await expect(helper('Check the numbers').getByTestId('thinking').last()).toContainText('The segments should add up to the total.', { timeout: 20_000 });
  await expect(run.getByText('Start an agent: Write the page')).toBeHidden();
  await expect(run.getByRole('button', { name: /^\d+ actions?/ }).first()).toBeVisible();
  await shot(page, 'watch-conversation-1440-light');

  // one helper, live: its thought, then the file while it is written
  await side.getByRole('button', { name: /Write the page/ }).click();
  const detail = page.getByTestId('agent-detail');
  await expect(detail).toContainText('Write the page');
  await expect(side.getByRole('button', { name: /Write the page/ })).toHaveAttribute('aria-current', 'true');
  await expect(detail.getByTestId('thinking').last()).toContainText('The reader wants the total first.', { timeout: 30_000 });
  await shot(page, 'watch-thinking-1440-light');
  const draft = detail.getByTestId('live-draft');
  await expect(draft).toContainText(/Write site\/index-\d\.html/, { timeout: 30_000 });
  await expect(detail.locator('pre')).toHaveCount(0);   // the file itself is in Files
  await expect(side.getByRole('button', { name: /Write the page/ })).toContainText(/total first|segments|scan on a phone|desktop/);
  await shot(page, 'watch-writing-1440-light');

  // the other one, without a new connection, then in the dark theme
  await side.getByRole('button', { name: /Check the numbers/ }).click();
  await expect(detail).toContainText('Check the numbers');
  await expect(detail.getByTestId('thinking').last()).toContainText('The segments should add up to the total.', { timeout: 30_000 });
  await page.emulateMedia({ colorScheme: 'dark', reducedMotion: 'reduce' });
  await shot(page, 'watch-thinking-1440-dark');
  const axe = await new AxeBuilder({ page }).include('.side').include('[data-testid="right-panel"]').analyze();
  expect(axe.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(' ')}`)).toEqual([]);

  // it ends: nothing is listed any more, and the thoughts are still read
  await expect(page.locator('.answer')).toContainText('its numbers are checked', { timeout: 90_000 });
  await expect(side).toHaveCount(0, { timeout: 20_000 });
  await expect(detail.getByTestId('thinking').first()).toContainText('The segments should add up to the total.');
});

test('from another page, and on a phone: pick a running agent in the sidebar and watch it', async ({ page, person }) => {
  const prof = await person.profile('Watching', { mode: 'full' });
  const { cid } = await person.send({ pid: prof.id, text: '[[watch]] Build the market page' });
  await page.goto('/work');
  const side = page.getByTestId('running-agents');
  await expect(side.getByText('[[watch]] Build the market page')).toBeVisible({ timeout: 25_000 });   // which conversation
  await side.getByRole('button', { name: /Write the page/ }).click({ timeout: 30_000 });
  await page.waitForURL(new RegExp(`/work/c/${cid}`));
  const detail = page.getByTestId('agent-detail');
  await expect(detail).toContainText('Write the page');
  await expect(detail.getByTestId('thinking').last()).toContainText('The reader wants the total first.', { timeout: 30_000 });

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/work');
  await page.getByRole('button', { name: 'Show conversations' }).click();
  await expect(side.getByRole('button', { name: /Check the numbers/ })).toBeVisible({ timeout: 25_000 });
  await shot(page, 'watch-sidebar-390-light');
  await side.getByRole('button', { name: /Check the numbers/ }).click();
  await page.waitForURL(new RegExp(`/work/c/${cid}`));
  await expect(detail).toBeVisible();
  await expect(detail).toContainText('Check the numbers');
  await expect(detail.getByTestId('thinking').last()).toContainText('The segments should add up', { timeout: 30_000 });
  await shot(page, 'watch-agent-390-light');
  await noOverflow(page);
});

test('thinking can be hidden: the running agents are a list, each row opens its agent, and the choice is kept', async ({ page, person }) => {
  await person.profile('Watching', { mode: 'full' });
  await page.goto('/work');
  await startConversation(page, '[[watch]] Build the market page');
  const side = page.getByTestId('running-agents'), dash = page.getByTestId('agent-dash'), toggle = page.getByTestId('thinking-toggle');
  await expect(side.getByRole('button')).toHaveCount(3, { timeout: 30_000 });
  await expect(dash).toHaveCount(0);

  await toggle.click();
  await expect(toggle).toHaveText('Show thinking');
  await expect(dash.getByRole('button')).toHaveCount(3);
  await expect(dash.getByRole('button', { name: /Main agent/ })).toContainText('Waiting for 2 agents', { timeout: 20_000 });
  await expect(dash.getByRole('button', { name: /Write the page/ })).toBeVisible();
  await expect(page.getByTestId('thinking')).toHaveCount(0);
  await expect(page.getByTestId('helper')).toHaveCount(0);
  await expect(page.locator('body')).not.toContainText('The reader wants the total first');   // nor in the sidebar
  await shot(page, 'dash-1440-light');

  await page.reload();
  await expect(dash.getByRole('button')).toHaveCount(3);
  await expect(page.getByTestId('thinking')).toHaveCount(0);
  await page.emulateMedia({ colorScheme: 'dark', reducedMotion: 'reduce' });
  const axe = await new AxeBuilder({ page }).include('[data-testid="agent-dash"]').analyze();
  expect(axe.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(' ')}`)).toEqual([]);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(toggle).toBeVisible();
  await noOverflow(page);
  await shot(page, 'dash-390-dark');
  await page.setViewportSize({ width: 1440, height: 900 });

  await dash.getByRole('button', { name: /Write the page/ }).click();
  const detail = page.getByTestId('agent-detail');
  await expect(detail).toContainText('Write the page');
  await expect(detail.getByTestId('thinking')).toHaveCount(0);
  await toggle.click();
  await expect(dash).toHaveCount(0);
  await expect(detail.getByTestId('thinking').first()).toContainText('The reader wants the total first.', { timeout: 30_000 });
});

test('the + stays on the line of the chips and Send at every width, and level with Projects', async ({ page, person }) => {
  await person.profile('Plus', { mode: 'full' });
  await page.setViewportSize({ width: 1440, height: 844 });
  await page.goto('/work');
  const heading = page.getByRole('heading', { name: 'Projects', exact: true });
  const newProject = page.getByRole('button', { name: 'New project', exact: true });
  const side = page.getByTestId('running-agents');
  const centreY = async (loc: Locator) => { const b = await loc.boundingBox(); if (!b) throw new Error('not visible'); return b.y + b.height / 2; };
  const level = async (a: Locator, b: Locator) => expect(Math.abs((await centreY(a)) - (await centreY(b)))).toBeLessThanOrEqual(2);

  // the sidebar heading and its button, before any run and again while the running list is shown
  await expect(heading).toBeVisible();
  await expect(side).toHaveCount(0);
  await level(heading, newProject);
  await startConversation(page, '[[watch]] Check the plus button layout');
  await expect(side).toBeVisible({ timeout: 30_000 });
  await level(heading, newProject);

  // the composer: the + , every chip and Send in one line, none covered
  const plus = page.getByRole('button', { name: 'Add files' });
  const send = page.getByRole('button', { name: 'Send', exact: true });
  const chips = page.locator('.wc .ctl .chipb');
  const hit = async (loc: Locator) => {
    const b = await loc.boundingBox(); const h = await loc.elementHandle();
    return page.evaluate(([el, x, y]: any[]) => !!el && el.contains(document.elementFromPoint(x, y)), [h, b!.x + b!.width / 2, b!.y + b!.height / 2]);
  };
  const composer = async () => {
    await expect(plus).toBeVisible(); await expect(send).toBeVisible();
    expect(await hit(plus)).toBe(true);
    expect(await hit(send)).toBe(true);
    const ys = [await centreY(plus), await centreY(chips.first()), await centreY(send)];
    for (const c of await chips.all()) ys.push(await centreY(c));
    expect(Math.max(...ys) - Math.min(...ys)).toBeLessThanOrEqual(2);
    await noOverflow(page);
  };
  const permissionMenu = async () => {
    const chip = page.getByTestId('mode-chip');
    await chip.scrollIntoViewIfNeeded();
    await chip.click();
    const pop = page.locator('.wc .pop');
    await expect(pop).toBeVisible();
    const b = (await pop.boundingBox())!, vp = page.viewportSize()!;
    expect(b.x).toBeGreaterThanOrEqual(0); expect(b.y).toBeGreaterThanOrEqual(0);
    expect(b.x + b.width).toBeLessThanOrEqual(vp.width); expect(b.y + b.height).toBeLessThanOrEqual(vp.height);
    const h = await pop.elementHandle();
    expect(await page.evaluate(([el, x, y]: any[]) => !!el && el.contains(document.elementFromPoint(x, y)), [h, b.x + b.width / 2, b.y + 8])).toBe(true);
    await page.keyboard.press('Escape');
    await expect(pop).toBeHidden();
  };

  await composer();
  await permissionMenu();
  await shot(page, 'plus-1440-light');

  await page.setViewportSize({ width: 900, height: 844 });
  await composer();
  await page.getByTestId('panel-toggle').click();
  await composer();
  await page.getByTestId('panel-toggle').click();

  await page.setViewportSize({ width: 600, height: 844 });
  await composer();

  await page.setViewportSize({ width: 390, height: 844 });
  await composer();
  await permissionMenu();
  await shot(page, 'plus-390-light');
  await page.getByTestId('mode-chip').click();
  await expect(page.locator('.wc .pop')).toBeVisible();
  await shot(page, 'plus-390-menu-light');
  await page.keyboard.press('Escape');
});
