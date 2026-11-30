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
  const widths = await page.locator('.wc .ctl .chipb .lb').evaluateAll((els) => els.map((el) => `${el.textContent?.trim()}: client ${el.clientWidth}, scroll ${el.scrollWidth}`));
  console.log(`plus 900 panel labels: ${widths.join(' | ')}`);
  await shot(page, 'plus-900-panel-light');
  await page.getByTestId('panel-toggle').click();

  await page.setViewportSize({ width: 600, height: 844 });
  await composer();

  await page.setViewportSize({ width: 390, height: 844 });
  // the row starts at its left end before anything is clicked, focused or scrolled at this width
  const ctl = page.locator('.wc .ctl');
  const ctlScroll = () => ctl.evaluate((el) => el.scrollLeft);
  expect(await ctlScroll()).toBe(0);
  expect((await chips.first().boundingBox())!.x).toBeGreaterThanOrEqual((await ctl.boundingBox())!.x - 0.5);
  await shot(page, 'plus-390-start-light');
  await composer();
  // a focused chip keeps 3 px inside the row on the top, bottom and right
  const perm = page.getByTestId('mode-chip');
  await perm.scrollIntoViewIfNeeded();
  await perm.focus();
  await page.keyboard.press('Enter');
  await expect(page.locator('.wc .pop')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.locator('.wc .pop')).toBeHidden();
  expect(await perm.evaluate((el) => el.matches(':focus-visible'))).toBe(true);
  const r = async (loc: Locator) => loc.evaluate((el) => { const b = el.getBoundingClientRect(); return { t: b.top, b: b.bottom, r: b.right, l: b.left }; });
  const cr = await r(ctl), pr = await r(perm);
  console.log(`plus 390 chip-in-row: top gap ${pr.t - cr.t}, bottom gap ${cr.b - pr.b}, right gap ${cr.r - pr.r}, scrollLeft ${await ctlScroll()}`);
  expect(pr.t - cr.t).toBeGreaterThanOrEqual(2.5);
  expect(cr.b - pr.b).toBeGreaterThanOrEqual(2.5);
  expect(cr.r - pr.r).toBeGreaterThanOrEqual(2.5);
  await permissionMenu();
  await shot(page, 'plus-390-light');
  await page.getByTestId('mode-chip').click();
  await expect(page.locator('.wc .pop')).toBeVisible();
  await shot(page, 'plus-390-menu-light');
  await page.keyboard.press('Escape');
});

test('the panel gives way and the message stays whole: beside the panel at 900 and 1100, typed, and the chips scroll with the wheel', async ({ page, person }) => {
  await person.profile('Plus', { mode: 'full' });
  await page.setViewportSize({ width: 1440, height: 844 });
  await page.goto('/work');
  const text = 'Check the panel beside the message box';
  await startConversation(page, `[[watch]] ${text}`);
  const stop = page.getByRole('button', { name: 'Stop the run' });
  await expect(stop).toBeVisible({ timeout: 30_000 });
  const plus = page.getByRole('button', { name: 'Add files' });
  const send = page.getByRole('button', { name: 'Send', exact: true });
  const delivery = page.getByTestId('delivery');
  const chips = page.locator('.wc .ctl .chipb');
  const panel = page.getByTestId('right-panel');
  const msg = page.locator('#wk-msg');
  const box = (loc: Locator) => loc.evaluate((el) => { const b = el.getBoundingClientRect(); return { l: b.left, r: b.right, t: b.top, b: b.bottom, w: b.width, h: b.height, cy: (b.top + b.bottom) / 2 }; });
  const hitIn = (loc: Locator) => loc.evaluate((el) => {
    const b = el.getBoundingClientRect();
    const hit = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
    return !!hit && el.contains(hit);
  });
  // the row: the buttons and the chips on one line, the buttons inside the box, Stop and Send not covered
  const row = async (named: Locator[]) => {
    const wc = await box(page.locator('.wc .box'));
    for (const loc of named) {
      await expect(loc).toBeVisible();
      const b = await box(loc);
      expect(b.l).toBeGreaterThanOrEqual(wc.l - 0.5); expect(b.r).toBeLessThanOrEqual(wc.r + 0.5);
      expect(b.t).toBeGreaterThanOrEqual(wc.t - 0.5); expect(b.b).toBeLessThanOrEqual(wc.b + 0.5);
      expect(await hitIn(loc)).toBe(true);
    }
    const ys = [...(await Promise.all([...named, ...(await chips.all())].map(async (l) => (await box(l)).cy)))];
    expect(Math.max(...ys) - Math.min(...ys)).toBeLessThanOrEqual(2);
    const ctl = await box(page.locator('.wc .ctl')), st = await box(stop);
    expect(ctl.r).toBeLessThanOrEqual(st.l + 0.5);
  };
  const layout = async () => {
    const main = await box(page.locator('.main').first()), pn = await box(panel);
    expect(main.w).toBeGreaterThanOrEqual(319.5);
    expect(pn.w).toBeGreaterThanOrEqual(319.5);
    const bubbles = await page.locator('.main').first().getByText('Check the panel beside', { exact: false }).all();
    expect(bubbles.length).toBeGreaterThan(0);
    for (const b of bubbles) expect((await box(b)).r).toBeLessThanOrEqual(main.r + 0.5);
    await noOverflow(page);
  };
  const labels = async (tag: string) => {
    const ls = await page.locator('.wc .ctl .chipb .lb').evaluateAll((els) => els.map((el) => ({ t: el.textContent?.trim(), c: el.clientWidth, s: el.scrollWidth })));
    const scrolls = await page.locator('.wc .ctl').evaluate((el) => getComputedStyle(el).overflowX === 'auto');
    console.log(`${tag} labels (scrolling row ${scrolls}): ${ls.map((l) => `${l.t} client ${l.c} scroll ${l.s}`).join(' | ')}`);
    if (scrolls) for (const l of ls) expect(l.c).toBeGreaterThanOrEqual(l.s - 1);
  };

  // 900 with the panel open: the panel gives way, the chips scroll, the message is whole
  await page.setViewportSize({ width: 900, height: 844 });
  await page.getByTestId('panel-toggle').click();
  await expect(panel).toBeVisible();
  await layout();
  await row([plus, stop, send]);
  await labels('900 panel');
  await shot(page, 'plus-900-panel-light');

  // the wheel moves the row sideways over the chips
  const ctl = page.locator('.wc .ctl');
  const cb = await box(ctl);
  await page.mouse.move(cb.l + cb.w / 2, cb.cy);
  await page.mouse.wheel(0, 300);
  await expect.poll(() => ctl.evaluate((el) => el.scrollLeft)).toBeGreaterThan(0);

  // the permissions menu opens inside the window and stops at the panel's left edge
  const perm = page.getByTestId('mode-chip');
  await perm.scrollIntoViewIfNeeded();
  await perm.click();
  const pop = page.locator('.wc .pop');
  await expect(pop).toBeVisible();
  const pb = await box(pop), vp = page.viewportSize()!, pn = await box(panel);
  expect(pb.l).toBeGreaterThanOrEqual(0); expect(pb.t).toBeGreaterThanOrEqual(0);
  expect(pb.r).toBeLessThanOrEqual(vp.width); expect(pb.b).toBeLessThanOrEqual(vp.height);
  expect(pb.r).toBeLessThanOrEqual(pn.l + 0.5);
  const popHit = await pop.evaluate((el, [x, y]) => { const hit = document.elementFromPoint(x, y); return !!hit && el.contains(hit); }, [pb.l + pb.w / 2, pb.t + 8]);
  expect(popHit).toBe(true);
  await page.keyboard.press('Escape');
  await expect(pop).toBeHidden();

  // the + menu: report only, it is older than this change
  await plus.click();
  const menu = page.locator('.wc .wc-pop');
  await expect(menu).toBeVisible();
  const mb = await box(menu);
  const menuHit = await menu.evaluate((el, [x, y]) => { const hit = document.elementFromPoint(x, y); return !!hit && el.contains(hit); }, [mb.l + mb.w / 2, mb.t + 8]);
  console.log(`plus 900 panel menu: x ${Math.round(mb.l)}-${Math.round(mb.r)}, y ${Math.round(mb.t)}-${Math.round(mb.b)}, panel left ${Math.round(pn.l)}, window ${vp.width}x${vp.height}, top-centre inside menu ${menuHit}`);
  await plus.click();
  await expect(menu).toBeHidden();

  // typed while the run works: the delivery chip shows and the row still holds
  await msg.fill('Typed while the run works');
  await expect(delivery).toBeVisible();
  await row([plus, delivery, stop, send]);
  await shot(page, 'plus-900-panel-typed-light');
  await msg.fill('');

  // 1100 with the panel open
  await page.setViewportSize({ width: 1100, height: 844 });
  await layout();
  await row([plus, stop, send]);
  await labels('1100 panel');
  await shot(page, 'plus-1100-panel-light');

  // a phone with the panel closed: typed, the row holds
  await page.getByTestId('panel-toggle').click();
  await expect(panel).toBeHidden();
  await page.setViewportSize({ width: 390, height: 844 });
  await msg.fill('Typed on a phone');
  await expect(delivery).toBeVisible();
  await row([plus, delivery, stop, send]);
  await msg.fill('');
  await noOverflow(page);
});

