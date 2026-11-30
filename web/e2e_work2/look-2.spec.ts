// The Work message box, seen in the real app. Model, Permissions, Reasoning (the order at every width), then the project button
// on the new chat page. Checked: the model's real logo loads; each permission has its colour in light and dark mode (text contrast
// at least 4.5:1); reasoning is blue only when on; the menus open fully on screen at 390 px and in a 320 px column, with no corner
// cut off or covered; Escape and the keyboard work; arrow keys, Home and End only move the focus (no save request); Enter or a
// click saves exactly once; a save in progress blocks a second choice without losing the focus; a failed save says so and keeps
// the saved choice ticked; Skip permissions still asks first; the model's chip shows only its logo in the narrowest box; the
// chip row keeps the model and the whole Skip permissions button on screen at 390 px and in 320 px. Runs with the real backend
// (playwright.work2-real.config.ts). Not run yet.
import { expect, test, type Locator, type Page } from './support';

type Mode = 'ask' | 'auto' | 'full';
const W = '/api/work/v2';
const TONE: Record<Mode, 'danger' | 'warn' | 'success'> = { full: 'danger', auto: 'warn', ask: 'success' };

/** The colours the tokens resolve to in this page, as the browser serialises them (rgb(...)). */
async function tokens(page: Page) {
  return page.evaluate(() => {
    const probe = (value: string, prop: 'color' | 'backgroundColor' = 'color') => {
      const d = document.createElement('i');
      d.style[prop] = value;
      document.body.appendChild(d);
      const c = getComputedStyle(d)[prop];
      d.remove();
      return c;
    };
    const names = ['danger', 'danger-soft', 'warn', 'warn-soft', 'success', 'success-soft', 'info', 'info-soft', 'accent', 'fg-muted'];
    return Object.fromEntries(names.map((n) => [n, probe(`var(--${n})`)]));
  });
}

/** WCAG contrast ratio of two rgb(...) colours. */
function ratio(a: string, b: string) {
  const lum = (rgb: string) => {
    const unit = rgb.startsWith('color(srgb ') ? 1 : 255;   // color-mix() reads back as color(srgb r g b), each from 0 to 1
    if (unit === 255 && !rgb.startsWith('rgb')) throw new Error(`not an rgb colour: ${rgb}`);
    const v = (rgb.replace(/^color\(srgb /, '').match(/[\d.]+(?:e-?\d+)?/g) ?? []).slice(0, 3).map((x) => {
      const c = Number(x) / unit;
      return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
    });
    if (v.length !== 3) throw new Error(`not an rgb colour: ${rgb}`);
    return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2];
  };
  const [x, y] = [lum(a), lum(b)];
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
}

/** A conversation of the person's, optionally in a project and in a permission mode, opened with its box on the screen. */
async function openChat(page: Page, person: any, o: { mode?: Mode; project?: string | null } = {}) {
  const p = await person.profile('Look two');
  const cid = (await person.conversation(p.id, 'Look two', o.project ?? null)).id;
  if (o.mode) await person.api.patch(`${W}/conversations/${cid}`, { permission_mode: o.mode });
  await page.goto(`/work/c/${cid}`);
  await expect(page.getByTestId('mode-chip')).toBeEnabled();   // it opens once its real setting has loaded
  return cid;
}

/** The look of a chip: its text colour, its soft background, its border (inset shadow) and its icon colour. */
const chipLook = (chip: Locator) =>
  chip.evaluate((el) => {
    const cs = getComputedStyle(el);
    const svg = el.querySelector('svg');
    return { text: (el.textContent ?? '').trim(), color: cs.color, bg: cs.backgroundColor, shadow: cs.boxShadow, icon: svg ? getComputedStyle(svg).color : '' };
  });

/** Answers the model-resolution request with a fixed choice (the chips show exactly this state). */
const RESOLVED = (setting: Record<string, unknown>) => ({ id: 'm_q', label: 'qwen3.6-35b-a3b', setting, inherited: setting });
const CHOICE = (reasoning: Record<string, unknown>) => ({
  model: { id: 'm_q', label: 'qwen3.6-35b-a3b' }, from: 'profile', unusable: null, reasoning: { value: null, from: null, default: null, levels: ['on', 'off'], ...reasoning }
});

/** Every request the page makes to the Work API, by method and path (to count what a key press or a choice sends). */
function recordWork(page: Page) {
  const seen: string[] = [];
  page.on('request', (r) => { if (r.url().includes('/api/work/v2/')) seen.push(`${r.method()} ${new URL(r.url()).pathname}`); });
  return seen;
}

/** The whole menu is on screen and no corner of it is cut off or covered by something else. */
async function menuOnScreenUncut(page: Page, name: string) {
  const dlg = page.getByRole('dialog', { name, exact: true });
  await expect(dlg).toBeVisible();
  const b = await dlg.boundingBox();
  expect(b).not.toBeNull();
  const vp = page.viewportSize()!;
  expect(b!.x >= 0 && b!.y >= 0 && b!.x + b!.width <= vp.width && b!.y + b!.height <= vp.height, `${name} menu on screen`).toBe(true);
  const corners = [[b!.x + 4, b!.y + 4], [b!.x + b!.width - 4, b!.y + 4], [b!.x + 4, b!.y + b!.height - 4], [b!.x + b!.width - 4, b!.y + b!.height - 4]];
  const covered = await dlg.evaluate((el, pts) => pts.map(([x, y]) => { const t = document.elementFromPoint(x, y); return !t || !el.contains(t); }), corners);
  expect(covered, `${name} menu corners (top-left, top-right, bottom-left, bottom-right) not covered`).toEqual([false, false, false, false]);
}

test('the model button shows the real logo, and it loads', async ({ page, person }) => {
  await openChat(page, person);
  const chip = page.getByTestId('model-chip');
  // the models load after the page: wait for the logo itself (never the letter shown for a model that has none)
  const logo = chip.locator('img.lg:visible, .mask:visible').first();
  await expect(logo).toBeVisible();
  if (await logo.evaluate((el) => el.tagName === 'IMG')) {
    await expect(logo).toHaveAttribute('src', /^\/model-logos\//);
    await expect.poll(() => logo.evaluate((el) => (el as HTMLImageElement).complete && (el as HTMLImageElement).naturalWidth > 0)).toBe(true);
  } else {
    const mask = await logo.evaluate((el) => getComputedStyle(el).maskImage || getComputedStyle(el).webkitMaskImage);
    expect(mask).toContain('/model-logos/');
  }
});

test('in dark mode the Qwen logo is its one-colour version, light enough to see on the button', async ({ page, person }) => {
  await page.emulateMedia({ colorScheme: 'dark' });
  await openChat(page, person);
  const chip = page.getByTestId('model-chip');
  const logo = chip.locator('.dk.mask');
  await expect(logo).toBeVisible();
  await expect(chip.locator('img.lg')).toBeHidden();   // the blue one is for light surfaces
  const look = await logo.evaluate((el) => {
    const cs = getComputedStyle(el), box = el.getBoundingClientRect();
    return { colour: cs.backgroundColor, mask: cs.maskImage || cs.webkitMaskImage, w: box.width, h: box.height };
  });
  expect(look.mask).toContain('/model-logos/qwen.svg');
  expect([look.w, look.h]).toEqual([18, 18]);
  const under = await page.locator('.box').first().evaluate((el) => getComputedStyle(el).backgroundColor);
  expect(ratio(look.colour, under)).toBeGreaterThanOrEqual(3);
});

test('the order is Model, Permissions, Reasoning, in the markup and for Tab', async ({ page, person }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openChat(page, person);
  const ids = await page.locator('.ctl [data-testid]').evaluateAll((els) => els.map((e) => (e as HTMLElement).dataset.testid));
  expect(ids.slice(0, 2)).toEqual(['model-chip', 'mode-chip']);
  if (ids.length > 2) expect(ids[2]).toBe('reasoning-chip');
  // no CSS order: the visual order is the markup order
  const orders = await page.locator('.ctl > *').evaluateAll((els) => els.map((e) => getComputedStyle(e).order));
  expect(new Set(orders)).toEqual(new Set(['0']));
  // Tab goes model, then permissions
  await page.getByTestId('model-chip').focus();
  await page.keyboard.press('Tab');
  await expect(page.getByTestId('mode-chip')).toBeFocused();
});

for (const scheme of ['light', 'dark'] as const) {
  for (const mode of ['ask', 'auto', 'full'] as Mode[]) {
    test(`permission ${mode} is ${TONE[mode]} in ${scheme} mode, with contrast of at least 4.5:1`, async ({ page, person }) => {
      await page.emulateMedia({ colorScheme: scheme });
      await openChat(page, person, { mode });
      const t = await tokens(page);
      const chip = page.getByTestId('mode-chip');
      const tone = TONE[mode];
      const look = await chipLook(chip);
      expect(look.color).toBe(t[tone]);
      expect(look.bg).toBe(t[`${tone}-soft`]);
      expect(look.shadow).toContain(t[tone]);
      expect(look.icon).toBe(t[tone]);
      expect(ratio(look.color, look.bg)).toBeGreaterThanOrEqual(4.5);
      if (mode === 'full') expect(look.text).toBe('Skip permissions');
      // only the button is red: the box's own border keeps the neutral colour
      const boxBorder = await page.locator('.box').first().evaluate((el) => getComputedStyle(el).borderTopColor);
      expect(boxBorder).not.toBe(t.danger);
      // the open menu gives each option its colour; the chosen one has a tick
      await chip.click();
      const dialog = page.getByRole('dialog', { name: 'Permissions' });
      await expect(dialog.locator('[role="radio"][aria-checked="true"] .ck svg')).toHaveCount(1);
      const own = await dialog.locator(`.opt.${tone} .nm`).first().evaluate((el) => getComputedStyle(el).color);
      expect(own).toBe(t[tone]);
    });
  }
}

for (const from of ['conversation', 'project', 'profile'] as const) {
  test(`while a chat loads, the permissions button never shows a guess: Skip permissions set on the ${from}`, async ({ page, person }) => {
    const p = await person.profile('Look two loading', { mode: from === 'profile' ? 'full' : 'ask' });
    const prj = from === 'project' ? (await person.project(p.id, 'Loading', { permission_mode: 'full' })).id : null;
    const cid = (await person.conversation(p.id, 'Loading', prj)).id;
    if (from === 'conversation') await person.api.patch(`${W}/conversations/${cid}`, { permission_mode: 'full' });
    // every different text and colour the button shows, from the first frame it is on the page
    await page.addInitScript(() => {
      const seen: string[] = ((window as unknown as { __chip: string[] }).__chip = []);
      const look = () => {
        const b = document.querySelector('[data-testid="mode-chip"]');
        if (b) { const s = `${(b.querySelector('.lb')?.textContent ?? '').trim()} | ${(b as HTMLElement).style.getPropertyValue('--c') || 'neutral'}`; if (seen[seen.length - 1] !== s) seen.push(s); }
        requestAnimationFrame(look);
      };
      look();
    });
    // slow answers, so each part is missing for a while
    for (const [re, ms] of [[/\/api\/work\/v2\/conversations\/[^/?]+(\?.*)?$/, 900], [/\/api\/work\/v2\/profiles\/[^/]+\/projects/, 1500], [/\/api\/work\/v2\/projects\/[^/?]+(\?.*)?$/, 1500]] as [RegExp, number][]) {
      await page.route(re, async (r) => { await new Promise((ok) => setTimeout(ok, ms)); await r.continue(); });
    }
    await page.goto(`/work/c/${cid}`);
    await expect(page.getByTestId('mode-chip')).toContainText('Skip permissions', { timeout: 20_000 });
    const seen = await page.evaluate(() => (window as unknown as { __chip: string[] }).__chip);
    expect(seen[0], 'it says that it is checking first').toBe('Checking permissions… | neutral');
    expect(seen[seen.length - 1]).toBe('Skip permissions | var(--danger)');
    const guesses = seen.filter((s) => !/^(Checking permissions…|Permissions unknown) \| neutral$/.test(s) && s !== 'Skip permissions | var(--danger)');
    expect(guesses, `everything the button showed: ${seen.join(' / ')}`).toEqual([]);
  });
}

test('reasoning on is blue and named; off is neutral and says off; a model without it says so', async ({ page, person }) => {
  let answer: unknown = RESOLVED(CHOICE({ value: 'on', from: 'conversation' }));
  await page.route(/\/api\/work\/v2\/models\/auto/, (r) => r.fulfill({ json: answer }));
  await openChat(page, person);
  const t = await tokens(page);
  const chip = page.getByTestId('reasoning-chip');

  await expect(chip).toHaveText('Reasoning: On');
  expect((await chipLook(chip)).color).toBe(t.info);
  expect((await chipLook(chip)).bg).toBe(t['info-soft']);
  expect((await chipLook(chip)).icon).toBe(t.info);

  answer = RESOLVED(CHOICE({ value: 'off', from: 'conversation' }));
  await page.reload();
  await expect(page.getByTestId('reasoning-chip')).toHaveText('Reasoning: Off');
  const off = await chipLook(page.getByTestId('reasoning-chip'));
  expect(off.color).not.toBe(t.info);
  expect(off.bg).not.toBe(t['info-soft']);
  expect(off.shadow).not.toContain(t.info);

  answer = RESOLVED(CHOICE({ levels: [] }));
  await page.reload();
  const none = page.getByTestId('reasoning-chip');
  await expect(none).toHaveText('Reasoning: not supported');
  expect((await chipLook(none)).color).not.toBe(t.info);
});

// ---- the narrow box: 390 px (a phone) and a 320 px main column (the wide screen with the panel open) ----

test('at 390 px the model shows only its logo, and the whole Skip permissions button is on screen without scrolling sideways', async ({ page, person }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openChat(page, person, { mode: 'full' });
  const model = page.getByTestId('model-chip');
  const mode = page.getByTestId('mode-chip');
  await expect(mode).toContainText('Skip permissions');
  await expect(model).toHaveAccessibleName(/qwen3\.6-35b-a3b/);   // the full name is still read out
  await expect(model).toHaveAttribute('title', /qwen3\.6-35b-a3b/);
  const lbW = await model.locator('.lb').evaluate((el) => el.getBoundingClientRect().width);
  expect(lbW).toBeLessThanOrEqual(1);                               // its name is not shown on screen
  const row = await page.locator('.ctl').evaluate((el) => ({ ...el.getBoundingClientRect().toJSON(), scroll: el.scrollLeft }));
  const mb = await model.boundingBox();
  const sb = await mode.boundingBox();
  test.info().annotations.push({ type: 'widths', description: JSON.stringify({ row: Math.round(row.width), model: mb && Math.round(mb.width), skip: sb && Math.round(sb.width) }) });
  expect(row.scroll).toBe(0);
  for (const b of [mb, sb]) {
    expect(b).not.toBeNull();
    expect(b!.x).toBeGreaterThanOrEqual(row.x);
    expect(b!.x + b!.width).toBeLessThanOrEqual(row.x + row.width + 0.5);
    expect(b!.x + b!.width).toBeLessThanOrEqual(390);
  }
});

test('at 390 px a shorter permission keeps its icon and the word Auto, with the full name read out', async ({ page, person }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await openChat(page, person, { mode: 'auto' });
  const mode = page.getByTestId('mode-chip');
  await expect(mode.locator('.sh')).toBeVisible();
  await expect(mode.locator('.sh')).toHaveText('Auto');
  await expect(mode.locator('svg').first()).toBeVisible();
  await expect(mode).toHaveAccessibleName('Auto, asks when risky');
  await expect(mode).toHaveAttribute('title', /Auto, asks when risky/);
});

// the name gives way only to Skip permissions: with Ask or Auto there is room for it on a phone
for (const perm of ['ask', 'auto'] as const) {
  test(`at 390 px with ${perm}, the model shows its logo and name, and both buttons are on screen without scrolling sideways`, async ({ page, person }) => {
    await page.setViewportSize({ width: 390, height: 844 });
    await openChat(page, person, { mode: perm });
    const model = page.getByTestId('model-chip'), mode = page.getByTestId('mode-chip');
    const lb = await model.locator('.lb').boundingBox();
    expect(lb!.width, 'the model name is readable').toBeGreaterThan(50);
    const row = await page.locator('.ctl').evaluate((el) => ({ ...el.getBoundingClientRect().toJSON(), scroll: el.scrollLeft }));
    expect(row.scroll).toBe(0);
    for (const b of [await model.boundingBox(), await mode.boundingBox()]) {
      expect(b!.x).toBeGreaterThanOrEqual(row.x);
      expect(b!.x + b!.width).toBeLessThanOrEqual(row.x + row.width + 0.5);
    }
  });
}

for (const perm of ['ask', 'auto'] as const) {
  test(`in a 320 px main column with ${perm}, the model shows its logo and the whole permission button is on screen`, async ({ page, person }) => {
    await page.setViewportSize({ width: 1000, height: 900 });
    await openChat(page, person, { mode: perm });
    if (!(await page.getByTestId('right-panel').isVisible())) await page.getByTestId('panel-toggle').click();
    await expect(page.getByTestId('right-panel')).toBeVisible();
    expect((await page.locator('.wc').first().boundingBox())!.width).toBeLessThanOrEqual(300);
    await expect(page.getByTestId('model-chip').locator('img.lg:visible, .mask:visible').first()).toBeVisible();
    const row = await page.locator('.ctl').evaluate((el) => ({ ...el.getBoundingClientRect().toJSON(), scroll: el.scrollLeft }));
    expect(row.scroll).toBe(0);
    for (const id of ['model-chip', 'mode-chip']) {
      const b = (await page.getByTestId(id).boundingBox())!;
      expect(b.x, `${id} starts inside the row`).toBeGreaterThanOrEqual(row.x);
      expect(b.x + b.width, `${id} ends inside the row`).toBeLessThanOrEqual(row.x + row.width + 0.5);
    }
  });
}

test('in a 320 px main column the model logo and the whole Skip permissions button are on screen', async ({ page, person }) => {
  await page.setViewportSize({ width: 900, height: 900 });
  await openChat(page, person, { mode: 'full' });
  if (!(await page.getByTestId('right-panel').isVisible())) await page.getByTestId('panel-toggle').click();
  await expect(page.getByTestId('right-panel')).toBeVisible();
  const wc = await page.locator('.wc').first().boundingBox();
  expect(wc!.width).toBeLessThanOrEqual(340);                     // the 320 px column (its box fills the column)
  const row = await page.locator('.ctl').evaluate((el) => ({ ...el.getBoundingClientRect().toJSON(), scroll: el.scrollLeft }));
  const mb = await page.getByTestId('model-chip').boundingBox();
  const sb = await page.getByTestId('mode-chip').boundingBox();
  test.info().annotations.push({ type: 'widths', description: JSON.stringify({ wc: Math.round(wc!.width), row: Math.round(row.width), model: mb && Math.round(mb.width), skip: sb && Math.round(sb.width) }) });
  expect(row.scroll).toBe(0);
  for (const b of [mb, sb]) {
    expect(b!.x).toBeGreaterThanOrEqual(row.x);
    expect(b!.x + b!.width).toBeLessThanOrEqual(row.x + row.width + 0.5);
  }
});

// ---- menus: every menu, at 390 px and in the 320 px column ----

const MENUS: [string, string][] = [['model-chip', 'Model'], ['mode-chip', 'Permissions'], ['reasoning-chip', 'Reasoning']];
for (const [testid, name] of MENUS) {
  test(`the ${name} menu opens fully, uncut and uncovered at 390 px, closes with Escape and works from the keyboard`, async ({ page, person }) => {
    await page.route(/\/api\/work\/v2\/models\/auto/, (r) => r.fulfill({ json: RESOLVED(CHOICE({ value: 'on', from: 'conversation' })) }));
    await page.setViewportSize({ width: 390, height: 844 });
    await openChat(page, person);
    const chip = page.getByTestId(testid);
    await chip.focus();
    await page.keyboard.press('Enter');
    await menuOnScreenUncut(page, name);
    await expect(page.getByRole('dialog', { name }).locator('[role="radio"][aria-checked="true"] .ck svg')).toHaveCount(1);
    await page.keyboard.press('Escape');
    await expect(page.getByRole('dialog', { name })).toBeHidden();
    await expect(chip).toBeFocused();
  });
}

for (const [testid, name] of MENUS.filter(([t]) => t !== 'reasoning-chip')) {
  test(`the ${name} menu opens fully, uncut and uncovered in the 320 px column`, async ({ page, person }) => {
    await page.setViewportSize({ width: 900, height: 900 });
    await openChat(page, person);
    if (!(await page.getByTestId('right-panel').isVisible())) await page.getByTestId('panel-toggle').click();
    await page.getByTestId(testid).click();
    await menuOnScreenUncut(page, name);
    await page.keyboard.press('Escape');
    await expect(page.getByRole('dialog', { name })).toBeHidden();
  });
}

test('the reasoning menu in the 320 px column opens fully', async ({ page, person }) => {
  await page.route(/\/api\/work\/v2\/models\/auto/, (r) => r.fulfill({ json: RESOLVED(CHOICE({ value: 'on', from: 'conversation' })) }));
  await page.setViewportSize({ width: 900, height: 900 });
  await openChat(page, person);
  if (!(await page.getByTestId('right-panel').isVisible())) await page.getByTestId('panel-toggle').click();
  await page.getByTestId('reasoning-chip').click();
  await menuOnScreenUncut(page, 'Reasoning');
});

// ---- the keyboard, and what a key press or a choice sends ----

test('arrow keys, Home and End only move the focus: no request is sent, and no model is loaded', async ({ page, person }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openChat(page, person);
  const seen = recordWork(page);
  await page.getByTestId('model-chip').focus();
  await page.keyboard.press('Enter');
  const group = page.getByRole('dialog', { name: 'Model' }).getByRole('radiogroup', { name: 'Model' });
  const rows = group.getByRole('radio');
  // the models load after the page: wait for them, and for their number to stop changing
  await expect.poll(() => rows.count()).toBeGreaterThanOrEqual(2);
  let n = 0;
  await expect.poll(async () => { const was = n; n = await rows.count(); return n === was; }, { intervals: [300] }).toBe(true);
  await expect(rows.first()).toBeFocused();
  seen.length = 0;
  await page.keyboard.press('ArrowDown');
  await expect(rows.nth(1)).toBeFocused();
  await page.keyboard.press('ArrowDown');
  await expect(rows.nth(n > 2 ? 2 : 0)).toBeFocused();
  await page.keyboard.press('End');
  await expect(rows.nth(n - 1)).toBeFocused();
  await page.keyboard.press('Home');
  await expect(rows.first()).toBeFocused();
  await page.keyboard.press('ArrowUp');
  await expect(rows.nth(n - 1)).toBeFocused();
  expect(seen).toEqual([]);
  // Enter chooses: exactly one save (a fresh conversation has no model of its own, so the first model row is a change)
  await page.keyboard.press('Home');
  await page.keyboard.press('ArrowDown');
  await expect(rows.nth(1)).toBeFocused();
  await page.keyboard.press('Enter');
  await expect.poll(() => seen.filter((s) => s.startsWith('PATCH')).length).toBe(1);
});

test('a choice is saved once: clicking the row already chosen sends nothing', async ({ page, person }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openChat(page, person);
  const seen = recordWork(page);
  await page.getByTestId('model-chip').click();
  const group = page.getByRole('dialog', { name: 'Model' }).getByRole('radiogroup', { name: 'Model' });
  const chosen = group.locator('[role="radio"][aria-checked="true"]');
  seen.length = 0;
  await chosen.click();
  expect(seen).toEqual([]);
});

test('while a save runs a second choice is blocked, and the focus stays where it was', async ({ page, person }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const cid = await openChat(page, person);
  const held: (() => void)[] = [];
  let patches = 0;
  await page.route(new RegExp(`/api/work/v2/conversations/${cid}$`), async (r) => {
    if (r.request().method() !== 'PATCH') return r.continue();
    patches += 1;
    await new Promise<void>((done) => held.push(done));   // the save waits until the test lets it go
    await r.continue();
  });
  await page.getByTestId('model-chip').focus();
  await page.keyboard.press('Enter');
  const group = page.getByRole('dialog', { name: 'Model' }).getByRole('radiogroup', { name: 'Model' });
  const rows = group.getByRole('radio');
  await rows.nth(1).focus();
  await page.keyboard.press('Enter');                       // the save of row 1 starts
  await expect.poll(() => patches).toBe(1);
  await page.keyboard.press('ArrowDown');                   // moving is still allowed
  await expect(rows.nth(2)).toBeFocused();
  await expect(rows.nth(2)).toHaveAttribute('aria-disabled', 'true');
  await page.keyboard.press('Enter');                       // a second choice while saving: not sent
  await page.waitForTimeout(200);
  expect(patches).toBe(1);
  expect(held.length).toBe(1);
  held.forEach((release) => release());
  await expect(rows.nth(2)).toHaveAttribute('aria-disabled', 'false');
  await expect(rows.nth(2)).toBeFocused();
});

test('a failed save says so and keeps the tick on the model that is really saved', async ({ page, person }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const cid = await openChat(page, person);
  await page.route(new RegExp(`/api/work/v2/conversations/${cid}$`), (r) =>
    r.request().method() === 'PATCH' ? r.fulfill({ status: 500, json: { detail: 'test: not saved' } }) : r.continue());
  await page.getByTestId('model-chip').click();
  const group = page.getByRole('dialog', { name: 'Model' }).getByRole('radiogroup', { name: 'Model' });
  const before = await group.locator('[role="radio"][aria-checked="true"]').textContent();
  await group.getByRole('radio').nth(1).click();
  await expect(page.getByRole('dialog', { name: 'Model' }).getByText('Not saved.')).toBeVisible();
  await expect(group.locator('[role="radio"][aria-checked="true"]')).toHaveText(before ?? '');
});

test('Skip permissions still asks first, from the keyboard too', async ({ page, person }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await openChat(page, person, { mode: 'ask' });
  const seen = recordWork(page);
  await page.getByTestId('mode-chip').focus();
  await page.keyboard.press('Enter');
  const group = page.getByRole('dialog', { name: 'Permissions' }).getByRole('radiogroup', { name: 'Permissions' });
  await expect(group.getByRole('radio').first()).toBeFocused();
  await page.keyboard.press('End');                         // Skip permissions is the last row
  await expect(group.getByRole('radio').last()).toBeFocused();
  seen.length = 0;
  await page.keyboard.press('Enter');
  await expect(page.getByRole('dialog', { name: 'Skip permissions?' })).toBeVisible();
  expect(seen.filter((s) => s.startsWith('PATCH'))).toEqual([]);
});

test('the profile page lists the models in the same rows, each with its logo', async ({ page, person }) => {
  const p = await person.profile('Look two profile');
  await page.goto(`/work/profile/${p.id}`);
  const group = page.locator('#models').getByRole('radiogroup', { name: 'Model' });
  await expect(group).toBeVisible();
  const rows = group.getByRole('radio');
  expect(await rows.count()).toBeGreaterThanOrEqual(2);
  for (const row of await rows.all()) {
    expect(await row.locator('.lg > *').count()).toBeGreaterThan(0);   // a logo, or the fallback mark
    expect((await row.locator('.tn').textContent())?.trim()).toBeTruthy();
  }
  await expect(group.locator('[role="radio"][aria-checked="true"]')).toHaveCount(1);
});

// ---- the project button on the new chat page (its own project picker; the box shows it there) ----

test('the new chat page: the project button is accent when a project is chosen, neutral when not', async ({ page, person }) => {
  const p = await person.profile('Look two project');
  const prj = await person.project(p.id, 'Atlas');
  await page.goto('/work');
  await expect(page.getByTestId('project-chip')).toContainText('No project');
  const neutral = await page.getByTestId('project-chip').locator('svg').first().evaluate((el) => getComputedStyle(el).color);
  const t = await tokens(page);
  expect(neutral).toBe(t['fg-muted']);
  expect(neutral).not.toBe(t.accent);

  await page.goto(`/work?new=1&project=${prj.id}`);
  await expect(page.getByTestId('project-chip')).toContainText('Atlas');
  const accent = await page.getByTestId('project-chip').locator('svg').first().evaluate((el) => getComputedStyle(el).color);
  expect(accent).toBe(t.accent);
});

// ---- the + and the buttons stay on one line ----

for (const w of [390, 900, 1000, 1440]) {
  test(`the + stays on the line of the other buttons at ${w} px`, async ({ page, person }) => {
    await page.setViewportSize({ width: w, height: 900 });
    await openChat(page, person, { mode: 'ask' });
    const mid = async (name: string) => {
      const b = await page.getByRole('button', { name, exact: true }).first().boundingBox();
      expect(b).not.toBeNull();
      return b!.y + b!.height / 2;
    };
    const plus = await mid('Add files');
    expect(Math.abs(plus - (await mid('Send')))).toBeLessThan(2);
    expect(Math.abs(plus - (await page.getByTestId('mode-chip').boundingBox().then((b) => b!.y + b!.height / 2)))).toBeLessThan(2);
  });
}
