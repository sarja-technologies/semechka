// Watching agents work (0.22.2): the model's thought is on screen as it streams and stays there afterwards; a page opened in
// the middle of a thought shows it from its first word; the sidebar lists every running agent with what it does, and picking
// one shows it live. The conversation shows only the orchestrator; what each helper thinks and says is in the sidebar and the panel,
// also from another page and on a phone.
import AxeBuilder from '@axe-core/playwright';
import type { Locator } from '@playwright/test';
import { expect, noOverflow, openAgents, shot, startConversation, test } from './support';

// The test data's thoughts (backend/tests/work2_webscript.py, WATCH_THOUGHTS). They are shown in full in an agent's chat, live
// and after a reload, and never in a sidebar or the panel's list.
const THOUGHT = 'The reader wants the total first.';
const THOUGHT_FULL = 'The reader wants the total first. I will open with the market size, then the three segments from largest to smallest, and keep the styling plain so the numbers are easy to scan on a phone as well as on a desktop screen.';
const THOUGHT_WORDS = /The reader wants|The segments should add up|The page needs a clear table|Two parts stand out here|site\/index-/;
/** A sidebar's rows are a name and a state, and nothing else: no thought, live word or activity line is in it. */
async function expectNoThoughts(list: Locator) {
  await expect(list).not.toContainText(THOUGHT_WORDS);
  for (const row of await list.getByRole('button').all()) {
    expect(await row.evaluate((el) => Array.from(el.children).map((c) => c.className.toString().split(' ')[0]))).toEqual(['who', 'state']);
  }
}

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
  await expect(side.getByRole('button', { name: /Orchestrator/ })).toContainText('Waiting for its agents', { timeout: 20_000 });
  await expect(side.getByRole('button', { name: /Check the numbers/ })).toContainText(/Running|Done/, { timeout: 20_000 });
  await expectNoThoughts(side);
  // the lead's finished thought is still there, above what it said
  const step = run.locator('.step', { hasText: 'I will start two helpers.' });
  await expect(step.getByTestId('thinking')).toContainText('Two parts stand out here.');
  // each thought is whole, also when its last words arrive after its step was saved
  await expect(step.getByTestId('thinking')).toContainText('wait for both results and compare them.');
  await expect(run.locator('.step').nth(1).getByTestId('thinking')).toHaveText('Let me work it out.', { timeout: 10_000 });

  // nothing opened by itself, and the conversation shows only the orchestrator: what each helper thinks is in the sidebar
  await expect(page.getByTestId('right-panel')).toBeHidden();
  await expect(side.getByRole('button', { name: /Write the page/ })).toContainText(/Running|Done/, { timeout: 20_000 });
  await expect(side.getByRole('button', { name: /Check the numbers/ })).toContainText(/Running|Done/, { timeout: 20_000 });
  await expectNoThoughts(side);
  await expect(run.getByTestId('helper')).toHaveCount(0);
  await expect(run).not.toContainText('The reader wants the total first.');
  await expect(run).not.toContainText('The segments should add up to the total.');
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
  await expect(side.getByRole('button', { name: /Write the page/ })).toContainText(/Running|Done/);
  await expectNoThoughts(side);
  await shot(page, 'watch-writing-1440-light');

  // the other one, without a new connection, then in the dark theme
  await side.getByRole('button', { name: /Check the numbers/ }).click();
  await expect(detail).toContainText('Check the numbers');
  await expect(detail.getByTestId('thinking').last()).toContainText('The segments should add up to the total.', { timeout: 30_000 });
  await page.emulateMedia({ colorScheme: 'dark', reducedMotion: 'reduce' });
  await shot(page, 'watch-thinking-1440-dark');
  const axe = await new AxeBuilder({ page }).include('.side').include('[data-testid="right-panel"]').analyze();
  expect(axe.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(' ')}`)).toEqual([]);

  // it ends: nothing is listed any more, the thoughts are still read, and the agent's result comes after them, on screen
  await expect(side).toHaveCount(0, { timeout: 90_000 });
  await expect(detail.getByTestId('thinking').first()).toContainText('The segments should add up to the total.');
  const result = detail.getByTestId('agent-answer');
  await expect(result).toContainText('The numbers are consistent.');
  await expect(result).toBeInViewport({ ratio: 1 });
  expect(await result.evaluate((el) => Array.from(el.closest('[data-testid="agent-detail"]')!.querySelectorAll('[data-testid="thinking"]'))
    .every((t) => !!(t.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING)))).toBe(true);

  // the agent's chat is open in the main column: the whole answer is back in the conversation
  await page.getByTestId('back-to-conversation').click();
  await expect(page.locator('.answer')).toContainText('its numbers are checked', { timeout: 20_000 });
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

test('thinking can be hidden: the top-bar button hides the orchestrator and the agents\' thoughts, and the choice is kept', async ({ page, person }) => {
  await person.profile('Watching', { mode: 'full' });
  await page.goto('/work');
  await startConversation(page, '[[watch]] Build the market page');
  const side = page.getByTestId('running-agents'), toggle = page.getByTestId('thinking-toggle');
  await expect(side.getByRole('button')).toHaveCount(3, { timeout: 30_000 });
  await expect(page.getByTestId('thinking').first()).toContainText('The page needs a clear table', { timeout: 30_000 });

  await toggle.click();
  await expect(toggle).toHaveText('Show thinking');
  await expect(side.getByRole('button')).toHaveCount(3);
  await expect(side.getByRole('button', { name: /Orchestrator/ })).toContainText('Waiting for its agents', { timeout: 20_000 });
  await expect(side.getByRole('button', { name: /Write the page/ })).toBeVisible();
  await expect(page.getByTestId('thinking')).toHaveCount(0);
  await expect(page.getByTestId('helper')).toHaveCount(0);
  await expect(page.locator('body')).not.toContainText('The reader wants the total first');   // nor in the sidebar
  await shot(page, 'dash-1440-light');

  await page.reload();
  await expect(side.getByRole('button')).toHaveCount(3);
  await expect(toggle).toHaveText('Show thinking');
  await expect(page.getByTestId('thinking')).toHaveCount(0);
  await page.emulateMedia({ colorScheme: 'dark', reducedMotion: 'reduce' });
  const axe = await new AxeBuilder({ page }).include('[data-testid="running-agents"]').analyze();
  expect(axe.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(' ')}`)).toEqual([]);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(toggle).toBeVisible();
  await noOverflow(page);
  await shot(page, 'dash-390-dark');
  await page.setViewportSize({ width: 1440, height: 900 });

  await side.getByRole('button', { name: /Write the page/ }).click();
  const detail = page.getByTestId('agent-detail');
  await expect(detail).toContainText('Write the page');
  await expect(detail.getByTestId('thinking')).toHaveCount(0);
  await toggle.click();
  await expect(toggle).toHaveText('Hide thinking');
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
    const all = await page.locator('.wc .ctl .chipb .lb').evaluateAll((els) => els.map((el) => ({
      id: el.closest('.chipb')?.getAttribute('data-testid'), t: el.textContent?.trim() ?? '', c: el.clientWidth, s: el.scrollWidth,
      hidden: getComputedStyle(el).position === 'absolute' })));
    // only the model may hide its name (in a narrow box with Skip permissions on): its logo is on screen and its name is still read out
    for (const l of all.filter((x) => x.hidden)) {
      expect(l.id).toBe('model-chip');
      const chip = page.getByTestId('model-chip');
      await expect(chip).toHaveAccessibleName(/qwen3\.6-35b-a3b/);
      await expect(chip.locator('img.lg:visible, .mask:visible').first()).toBeVisible();
    }
    const ls = all.filter((x) => !x.hidden);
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


test('the conversation shows only the orchestrator: the agents it starts are in the sidebar, and what each thinks opens in the panel', async ({ page, person }) => {
  test.setTimeout(240_000);
  await person.profile('Orchestrator', { mode: 'full' });
  await page.goto('/work');
  await startConversation(page, '[[watch]] Build the market page and check its numbers');
  const convo = page.locator('.scroll').first(), side = page.getByTestId('running-agents'), toggle = page.getByTestId('thinking-toggle');
  const helperWords = ['The reader wants the total first.', 'The segments should add up to the total.', 'site/index-'];
  const noHelpers = async () => {
    for (const t of helperWords) await expect(convo).not.toContainText(t);
    await expect(page.getByTestId('helper')).toHaveCount(0);
  };

  // thinking shown: the helpers are in the sidebar, and the conversation says what the orchestrator does meanwhile
  await expect(side.getByRole('button')).toHaveCount(3, { timeout: 30_000 });
  await expect(side.getByRole('button', { name: /Write the page/ })).toContainText(/Running|Done/, { timeout: 30_000 });
  await expect(side.getByRole('button', { name: /Check the numbers/ })).toContainText(/Running|Done/, { timeout: 30_000 });
  await expectNoThoughts(side);
  await expect(convo).toContainText(/Running .+ and .+, waiting for them to finish/, { timeout: 30_000 });
  await expect(convo).toContainText('I will start two helpers.');
  await expect(convo).toContainText('The page needs a clear table');
  await noHelpers();
  await shot(page, 'conv-orchestrator-1440-light');
  await page.emulateMedia({ colorScheme: 'dark', reducedMotion: 'reduce' });
  await shot(page, 'conv-orchestrator-1440-dark');
  await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
  await page.setViewportSize({ width: 390, height: 844 });
  await shot(page, 'conv-orchestrator-390-light');
  await page.setViewportSize({ width: 1440, height: 900 });

  // thinking hidden: still only the orchestrator's words, and no helper's
  await toggle.click();
  await expect(toggle).toHaveText('Show thinking');
  await expect(convo).toContainText(/Running .+ and .+, waiting for them to finish/);
  await expect(convo).toContainText('I will start two helpers.');
  await noHelpers();
  await toggle.click();
  await expect(toggle).toHaveText('Hide thinking');
  await noHelpers();

  // one helper's thoughts open in the main column (its own chat), and Back to the conversation shows the orchestrator again
  await side.getByRole('button', { name: /Write the page/ }).click();
  const detail = page.getByTestId('agent-detail');
  await expect(detail.getByTestId('thinking').last()).toContainText('The reader wants the total first.', { timeout: 30_000 });
  await shot(page, 'conv-helper-chat-1440-light');
  await page.getByTestId('back-to-conversation').click();
  await expect(detail).toBeHidden();
  await expect(convo).toContainText('I will start two helpers.');
  await noHelpers();

  // after the run ends, with the finished run expanded: still only the orchestrator
  await expect(page.locator('.answer').first()).toContainText('its numbers are checked', { timeout: 90_000 });
  await expect(side).toHaveCount(0, { timeout: 20_000 });
  await page.getByTestId('activity').first().click();
  await expect(convo).toContainText('I will start two helpers.');
  await noHelpers();
  await expect(convo).not.toContainText('waiting for them to finish');
});

test('the page never scrolls: wheeling past either end of the chat, the message box or the panel moves only the chat', async ({ page, person }) => {
  test.setTimeout(420_000);
  const prof = await person.profile('Scroll', { mode: 'full' });
  const first = await person.finishedRun({ pid: prof.id, text: 'Question 1: the market for heat pumps, its prices and the numbers behind them' });
  for (let i = 2; i <= 3; i++) await person.finishedRun({ pid: prof.id, cid: first.cid, text: `Question ${i}: the market for heat pumps, its prices and the numbers behind them` });

  // the document, the main column and the chat: how far each can scroll, and where each one is
  const measure = () => page.evaluate(() => {
    const d = document.scrollingElement as HTMLElement, m = document.getElementById('main') as HTMLElement, c = document.querySelector('.scroll') as HTMLElement;
    return { docExtra: d.scrollHeight - d.clientHeight, mainExtra: m.scrollHeight - m.clientHeight, docTop: d.scrollTop, mainTop: m.scrollTop, chatTop: c.scrollTop, chatMax: c.scrollHeight - c.clientHeight };
  });
  const wheel = async (at: Locator, dy: number) => {
    const b = await at.boundingBox();
    if (!b) throw new Error('nothing to wheel over');
    await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2);
    for (let i = 0; i < 6; i++) await page.mouse.wheel(0, dy);
    await page.waitForTimeout(400);
  };
  const pastEnds = async (label: string, at: Locator) => {
    const url = page.url();
    await wheel(at, 3000);
    const down = await measure();
    expect.soft(down.docTop, `${label}: document scrolled down`).toBe(0);
    expect.soft(down.mainTop, `${label}: main scrolled down`).toBe(0);
    await wheel(at, -3000);
    const up = await measure();
    expect.soft(up.docTop, `${label}: document scrolled up`).toBe(0);
    expect.soft(up.mainTop, `${label}: main scrolled up`).toBe(0);
    expect(page.url(), `${label}: URL changed`).toBe(url);
  };

  for (const vp of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
    // a run with agents that are working now: their boxes are on the page only while they work
    const watch = await person.send({ pid: prof.id, cid: first.cid, text: '[[watch]] Build the market page' });
    await page.setViewportSize(vp);
    await page.goto(`/work/c/${first.cid}`);
    await expect(page.locator('.answer').first()).toBeVisible();
    // the panel is saved as open, and at 390 it would cover the chat: it is closed first, for each size
    if (await page.getByTestId('right-panel').isVisible()) await page.getByTestId('panel-to-chat').click();
    const chat = page.locator('.scroll').first();
    const message = page.getByLabel('Message', { exact: true });
    await expect(page.getByTestId('running-agents').locator('li')).toHaveCount(3, { timeout: 30_000 });
    await expect.poll(async () => (await measure()).chatMax, { message: 'the chat is long enough to scroll' }).toBeGreaterThan(0);
    const base = await measure();
    expect.soft(base.docExtra, `${vp.width}: document has extra height`).toBe(0);
    expect.soft(base.mainExtra, `${vp.width}: main has extra height`).toBe(0);

    await pastEnds(`${vp.width} chat`, chat);
    await pastEnds(`${vp.width} message box`, message);
    await shot(page, `scroll-${vp.width}-bottom-light`);

    // the chat itself still scrolls, over its own text, both ways
    await wheel(chat, -600);
    expect((await measure()).chatTop, 'chat scrolls up').toBeLessThan(base.chatMax);
    await wheel(chat, 600);
    expect((await measure()).chatTop, 'chat scrolls down').toBeGreaterThan(0);
    await wheel(chat, -3000);
    expect((await measure()).chatTop, 'and the chat goes back up').toBe(0);

    if (vp.width === 1440) {
      // an agent's chat in the same column: the page still does not move past its ends
      await page.getByTestId('running-agents').getByRole('button', { name: /Write the page/ }).click();
      await expect(page.getByTestId('agent-detail')).toBeVisible();
      await pastEnds('1440 agent chat', chat);
      await page.getByTestId('back-to-conversation').click();
      await openAgents(page);
      const panel = page.getByTestId('right-panel');
      await expect(panel).toBeVisible();
      await pastEnds('1440 panel', panel);
      const pm = await measure();
      expect.soft(pm.docExtra, '1440 with the panel: document has extra height').toBe(0);
      expect.soft(pm.mainExtra, '1440 with the panel: main has extra height').toBe(0);
    }
    await person.finish(watch);
  }
});

test('the sidebars never show thoughts, words or activity, whether thinking is shown or hidden', async ({ page, person }) => {
  test.setTimeout(240_000);
  await person.profile('Sidebar', { mode: 'full' });
  await page.goto('/work');
  await startConversation(page, '[[watch]] Build the market page and check its numbers');
  const side = page.getByTestId('running-agents'), top = page.getByTestId('thinking-toggle');
  await expect(side.getByRole('button')).toHaveCount(3, { timeout: 30_000 });
  await expect(side.getByRole('button', { name: /Write the page/ })).toContainText(/Running|Done/);
  // the thoughts are being written: the agent's own chat shows them (checked in full in the next test); the sidebar never does
  await side.getByRole('button', { name: /Write the page/ }).click();
  await expect(page.getByTestId('agent-detail').getByTestId('thinking').last()).toContainText(THOUGHT, { timeout: 30_000 });
  await page.getByTestId('back-to-conversation').click();
  await expectNoThoughts(side);
  await expect(page.getByTestId('right-panel')).toBeHidden();
  await shot(page, 'sidebar-names-1440-light');

  // hidden: the same names and states; only the header's choice changed
  await top.click();
  await expect(top).toHaveText('Show thinking');
  await expectNoThoughts(side);
  await page.emulateMedia({ colorScheme: 'dark', reducedMotion: 'reduce' });
  await shot(page, 'sidebar-names-1440-dark');
  await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
});

test('an agent chat shows its thinking in full, live and after a reload; the header choice is saved under its own name, and an older saved value is not read', async ({ page, person }) => {
  test.setTimeout(300_000);
  await person.profile('Thinking', { mode: 'full' });
  await page.goto('/work');
  await startConversation(page, '[[watch]] Build the market page and check its numbers');
  const side = page.getByTestId('running-agents'), top = page.getByTestId('thinking-toggle');
  const stored = () => page.evaluate(() => { const k = Object.keys(localStorage).find((x) => x.startsWith('sem.work2.panel')); return k ? JSON.parse(localStorage.getItem(k) ?? 'null') : null; });
  // in full: not grey, not italic, not folded, not cut short, and the same colour as the chat's own words
  const expectFull = async (loc: Locator) => {
    const st = await loc.evaluate((el) => {
      let folded = false;
      for (let x: Element | null = el; x; x = x.parentElement) if (x.tagName === 'DETAILS' && !(x as HTMLDetailsElement).open) folded = true;
      const cs = getComputedStyle(el), pc = getComputedStyle(el.closest('section') ?? el);
      return { text: el.textContent ?? '', italic: cs.fontStyle, color: cs.color, chatColor: pc.color, folded, clipped: el.scrollHeight > el.clientHeight + 2 && cs.overflow !== 'visible' };
    });
    expect(st.text).toContain(THOUGHT_FULL);
    expect(st.italic).toBe('normal');
    expect(st.color).toBe(st.chatColor);
    expect(st.folded).toBe(false);
    expect(st.clipped).toBe(false);
  };

  // live: the chat shows the thought while it is written, and the whole of it when it is done
  await expect(side.getByRole('button', { name: /Write the page/ })).toBeVisible({ timeout: 30_000 });
  await side.getByRole('button', { name: /Write the page/ }).click();
  const detail = page.getByTestId('agent-detail');
  await expect(detail.getByTestId('thinking').last()).toContainText(THOUGHT, { timeout: 30_000 });
  await expect(detail.getByTestId('thinking').last()).toContainText(THOUGHT_FULL, { timeout: 60_000 });
  await expectFull(detail.getByTestId('thinking').first());
  await shot(page, 'agent-thinking-live-1440-light');
  await expectNoThoughts(side);

  // the run ends with the agent's chat open: its thinking is still there, and the whole answer is back in the conversation
  await expect(side).toHaveCount(0, { timeout: 120_000 });
  await expect(detail.getByTestId('thinking').first()).toContainText(THOUGHT_FULL);
  await page.getByTestId('back-to-conversation').click();
  await expect(page.locator('.answer').first()).toContainText('its numbers are checked', { timeout: 20_000 });
  // the agent's chat opened again has its thinking from its saved steps and transcript
  await openAgents(page);
  await page.getByTestId('right-panel').getByRole('button', { name: /Write the page/ }).click();
  await expect(detail.getByTestId('thinking').first()).toContainText(THOUGHT_FULL, { timeout: 30_000 });
  await expectFull(detail.getByTestId('thinking').first());

  // after a reload the same thinking is there
  await page.reload();
  await openAgents(page);
  await page.getByTestId('right-panel').getByRole('button', { name: /Write the page/ }).click();
  await expect(detail.getByTestId('thinking').first()).toContainText(THOUGHT_FULL, { timeout: 30_000 });
  await expectFull(detail.getByTestId('thinking').first());
  await shot(page, 'agent-thinking-reload-1440-light');

  // hiding it in the header hides it in the chat, and the choice survives a reload
  await top.click();
  await expect(top).toHaveText('Show thinking');
  await expect(detail.getByTestId('thinking')).toHaveCount(0);
  expect((await stored()).showThoughts).toBe(false);
  await page.reload();
  await expect(page.getByTestId('thinking-toggle')).toHaveText('Show thinking');
  await openAgents(page);
  await page.getByTestId('right-panel').getByRole('button', { name: /Write the page/ }).click();
  await expect(detail).toBeVisible();
  await expect(detail.getByTestId('thinking')).toHaveCount(0);

  // an older saved `thinking: false` (the 0.22.3 and 0.22.4 meaning) does not hide it
  await page.evaluate(() => { const k = Object.keys(localStorage).find((x) => x.startsWith('sem.work2.panel'))!; localStorage.setItem(k, JSON.stringify({ thinking: false, sideThinking: false })); });
  await page.reload();
  await expect(page.getByTestId('thinking-toggle')).toHaveText('Hide thinking');
  await openAgents(page);
  await page.getByTestId('right-panel').getByRole('button', { name: /Write the page/ }).click();
  await expect(detail.getByTestId('thinking').first()).toContainText(THOUGHT_FULL, { timeout: 30_000 });
});
