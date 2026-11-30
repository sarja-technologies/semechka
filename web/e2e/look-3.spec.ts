import type { Page } from '@playwright/test';
import { test, expect, modelButton, appReady, noHorizontalScroll } from './support/fixtures';

// Chat's message box. Each test takes the real response from the server (catalogue, /api/me) and changes only the fields it
// checks, so the response keeps its real format. Written, not yet run in a browser.

type Cat = { models: any[]; sections: any[]; unusable: any[]; default: string; display: any };

/** The real text catalogue as the server sends it now. */
async function realCatalog(page: Page): Promise<Cat> {
  const r = await page.request.get('/api/models/catalog?operation=text');
  expect(r.ok(), 'catalogue request').toBeTruthy();
  return r.json();
}

/** Serves the catalogue for every operation: the real text catalogue, changed by `edit`. */
async function mockCatalog(page: Page, edit: (c: Cat) => void) {
  await page.route(/\/api\/models\/catalog\?/, async (route) => {
    const op = new URL(route.request().url()).searchParams.get('operation') ?? 'text';
    const c = await realCatalog(page);
    edit(c);
    await route.fulfill({ json: { ...c, operation: op } });
  });
}

/** Serves /api/me with the real response, changed by `edit`. */
async function mockMe(page: Page, edit: (me: any) => void) {
  await page.route(/\/api\/me$/, async (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    const r = await page.request.get('/api/me');
    const me = await r.json();
    edit(me);
    await route.fulfill({ json: me });
  });
}

/** Colour of a design token as the browser computes it, in the current colour scheme. */
const token = (page: Page, name: string) =>
  page.evaluate((n) => {
    const p = document.createElement('span');
    p.style.color = `var(${n})`;
    document.body.append(p);
    const c = getComputedStyle(p).color;
    p.remove();
    return c;
  }, name);

function lum(rgb: string) {
  const [r, g, b] = rgb.match(/[\d.]+/g)!.slice(0, 3).map(Number).map((v) => {
    const c = v / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
/** WCAG contrast ratio of two computed colours. */
function contrast(a: string, b: string) {
  const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

const trigger = (page: Page) => page.getByTestId('web-search');

test.describe('look 3: chat message box', () => {
  for (const w of [390, 900, 1000, 1440]) {
    test(`the message box keeps its buttons inside it at ${w}px and the page does not scroll sideways`, async ({ as }) => {
      const page = await as('member');
      await page.setViewportSize({ width: w, height: 800 });
      await page.goto('/chat');
      await appReady(page);
      await expect(page.locator('.composer .box')).toBeVisible();
      // .bar has no overflow rule (it is nowrap at phone width, not a scroller), so every button must fit inside the box
      const m = await page.evaluate(() => {
        const box = document.querySelector('.composer .box')!.getBoundingClientRect();
        const bar = document.querySelector('.composer .bar') as HTMLElement;
        const send = document.querySelector('.composer .send') as HTMLElement;
        return { barScroll: bar.scrollWidth - bar.clientWidth, sendRight: send.getBoundingClientRect().right, boxRight: box.right };
      });
      expect(m.barScroll, 'buttons overflow the bar').toBeLessThanOrEqual(1);
      expect(m.sendRight).toBeLessThanOrEqual(m.boxRight + 1);
      await noHorizontalScroll(page);
    });
  }

  test('model logos: a full-colour logo, a one-colour logo (mask) and a model without a logo, in the button and in the list', async ({ as }) => {
    const page = await as('member');
    const real = await realCatalog(page);
    const base = real.models.find((m) => m.usable !== false);
    expect(base, 'the catalogue needs one usable model').toBeTruthy();
    // the test server has one usable model: the other two are made-up copies of it, with labels no other label contains
    const MASK = { id: 'look3-mask', label: 'Logo Mask Test' }, NONE = { id: 'look3-none', label: 'Logo None Test' };
    const icons: Record<string, any> = {
      [base!.id]: { logo: '/model-logos/qwen-color.svg', mask: false },
      [MASK.id]: { logo: '/model-logos/qwen.svg', mask: true },
      [NONE.id]: { mark: null, tone: null }
    };
    await mockCatalog(page, (c) => {
      const copy = (x: { id: string; label: string }) => ({ ...base, id: x.id, label: x.label, alias: x.label, sub: null, icon: icons[x.id] });
      c.models = [...c.models.map((m) => (m.id === base!.id ? { ...m, icon: icons[m.id] } : m)), copy(MASK), copy(NONE)];
      c.sections[0] = { ...c.sections[0], collapsed: false, models: [...c.sections[0].models, MASK.id, NONE.id] };
      c.default = base!.id;
    });
    const fullFile = page.waitForResponse((r) => r.url().endsWith('/model-logos/qwen-color.svg'));
    const monoFile = page.waitForResponse((r) => r.url().endsWith('/model-logos/qwen.svg'));
    await page.goto('/chat');
    await appReady(page);

    // button: full colour, image from the bundled file that loads
    const img = page.locator('.composer .trigger .mi img.lg');
    await expect(img).toHaveAttribute('src', '/model-logos/qwen-color.svg');
    expect((await fullFile).status()).toBe(200);
    await expect.poll(() => img.evaluate((el: HTMLImageElement) => el.complete)).toBe(true);

    // list: the one-colour logo is a mask that points at its file, and the file loads
    await modelButton(page).click();
    const maskRow = page.locator('[role="option"]').filter({ hasText: MASK.label });
    await expect(maskRow).toHaveCount(1);
    await expect(maskRow.locator('.mi.mask')).toBeVisible();
    const maskImage = await maskRow.locator('.mi.mask').evaluate((el) => {
      const s = getComputedStyle(el);
      return s.maskImage || (s as any).webkitMaskImage;
    });
    expect(maskImage).toContain('/model-logos/qwen.svg');
    expect((await monoFile).status()).toBe(200);

    // list: a model without a logo shows its letter
    const noneRow = page.locator('[role="option"]').filter({ hasText: NONE.label });
    await expect(noneRow).toHaveCount(1);
    await expect(noneRow.locator('.mi.mark')).toHaveText('L');
    await page.keyboard.press('Escape');

    // button: picking the one-colour model shows its mask in the button
    await modelButton(page).click();
    await page.locator('[role="option"]').filter({ hasText: MASK.label }).click();
    await expect(page.locator('.composer .trigger .mi.mask')).toBeVisible();
    await expect(modelButton(page)).toHaveAccessibleName(`Model: ${MASK.label}`);
    // button: picking the model without a logo shows the letter
    await modelButton(page).click();
    await page.locator('[role="option"]').filter({ hasText: NONE.label }).click();
    await expect(page.locator('.composer .trigger .mi.mark')).toHaveText('L');
    await expect(modelButton(page)).toHaveAccessibleName(`Model: ${NONE.label}`);
  });

  test('the model menu opens on screen at 390px, marks the chosen model with a tick, and closes with Escape', async ({ as }) => {
    const page = await as('member');
    await page.setViewportSize({ width: 390, height: 800 });
    await page.goto('/chat');
    await appReady(page);
    await modelButton(page).click();
    const pop = page.getByRole('dialog', { name: /Choose model/i });
    await expect(pop).toBeVisible();
    const r = await pop.boundingBox();
    expect(r!.x).toBeGreaterThanOrEqual(0);
    expect(r!.x + r!.width).toBeLessThanOrEqual(390);
    await expect(page.locator('.pop .opt.cur .ck svg')).toHaveCount(1);
    await page.keyboard.press('Escape');
    await expect(pop).toBeHidden();
    await expect(modelButton(page)).toBeFocused();
  });

  for (const scheme of ['light', 'dark'] as const) {
    for (const mode of ['off', 'auto', 'on'] as const) {
      test(`web search ${mode}, ${scheme} mode: its border and text colours and its name`, async ({ as }) => {
        const page = await as('member');
        await page.emulateMedia({ colorScheme: scheme });
        await mockCatalog(page, (c) => {
          c.models = c.models.map((m, i) => (i === 0 ? { ...m, web_search: true } : m));
          c.default = c.models[0].id;
        });
        await mockMe(page, (me) => { me.user.prefs.web_search = mode; });
        await page.goto('/chat');
        await appReady(page);
        const t = trigger(page);
        await expect(t.locator('.val')).toHaveText(mode === 'auto' ? 'Auto' : mode === 'on' ? 'On' : 'Off');
        const info = await token(page, '--info');
        const fgMuted = await token(page, '--fg-muted');
        const bg = await page.locator('.composer .box').evaluate((el) => getComputedStyle(el).backgroundColor);
        const border = await t.evaluate((el) => getComputedStyle(el).borderTopColor);
        const val = await t.locator('.val').evaluate((el) => getComputedStyle(el).color);
        if (mode === 'off') {
          expect(val).toBe(fgMuted);
          expect(border).not.toBe(info);
          expect(contrast(fgMuted, bg)).toBeGreaterThanOrEqual(4.5);
        } else {
          expect(val).toBe(info);
          expect(border).toBe(info);
          expect(contrast(info, bg)).toBeGreaterThanOrEqual(4.5);
          expect(contrast(border, bg)).toBeGreaterThanOrEqual(3);
        }
      });
    }
  }

  test('web search menu at 390px: fully on screen, above the box and not covering its button, ticked, closes with Escape from the menu and the button', async ({ as }) => {
    const page = await as('member');
    await page.setViewportSize({ width: 390, height: 800 });
    await mockCatalog(page, (c) => {
      c.models = c.models.map((m, i) => (i === 0 ? { ...m, web_search: true } : m));
      c.default = c.models[0].id;
    });
    await mockMe(page, (me) => { me.user.prefs.web_search = 'auto'; });
    await page.goto('/chat');
    await appReady(page);
    const t = trigger(page);
    await t.click();
    const menu = page.getByRole('menu', { name: 'Web search' });
    await expect(menu).toBeVisible();
    const m = await menu.boundingBox();
    const tb = await t.boundingBox();
    const box = await page.locator('.composer .box').boundingBox();
    expect(m!.x).toBeGreaterThanOrEqual(0);
    expect(m!.x + m!.width).toBeLessThanOrEqual(390);
    expect(m!.y).toBeGreaterThanOrEqual(0);
    expect(m!.y + m!.height).toBeLessThanOrEqual(box!.y); // above the message box, so the button is not covered
    expect(tb!.y).toBeGreaterThanOrEqual(box!.y);
    await expect(menu.locator('[aria-checked="true"] svg')).toHaveCount(1);
    await expect(menu.locator('[role="menuitemradio"]')).toHaveCount(3);
    // Escape from inside the menu: closed, focus back on the button
    await page.keyboard.press('Escape');
    await expect(menu).toBeHidden();
    await expect(t).toBeFocused();
    // Escape from the button while the menu is open
    await t.click();
    await expect(menu).toBeVisible();
    await t.focus();
    await page.keyboard.press('Escape');
    await expect(menu).toBeHidden();
    await expect(t).toBeFocused();
  });

  test('descriptions: Markdown in the section and model descriptions, plain text in model names and in reasons', async ({ as }) => {
    const page = await as('member');
    const real = await realCatalog(page);
    const [a, b] = real.models.filter((m) => m.usable !== false);
    expect(b, 'the catalogue needs two usable models').toBeTruthy();
    await mockCatalog(page, (c) => {
      const ra = c.models.find((m) => m.id === a.id)!;
      c.models = c.models.map((m) => (m.id === a.id ? { ...m, description: '**Fast** model with *style*' }
        : m.id === b.id ? { ...m, label: 'Star*Model*' } : m));
      // two titled sections, neither folded: ModelChooser shows a section's description only under its title
      c.sections = [
        { id: 'look3-a', title: 'Look three first', description: '**Bold** section note\n\n- first item\n- second item', collapsed: false, models: [a.id] },
        { id: 'look3-b', title: 'Look three second', collapsed: false, models: [b.id] }
      ];
      c.display = { ...c.display, view: 'detailed' };
      c.unusable = [{ ...ra, id: 'look3-locked', label: 'Locked model', usable: false, reason: 'Needs *approval* first', description: undefined }];
    });
    await page.goto('/chat');
    await appReady(page);
    await modelButton(page).click();
    const list = page.getByRole('listbox', { name: 'Models' });
    // section description: real strong and list items
    await expect(list.locator('.gd strong')).toHaveText('Bold');
    await expect(list.locator('.gd li')).toHaveCount(2);
    // model description: no raw symbols
    await expect(list.locator('.opt', { hasText: a.label }).locator('.ds')).toHaveText('Fast model with style');
    // a model name with * stays exactly as it is
    await expect(list.locator('.lb', { hasText: 'Star*Model*' })).toHaveText('Star*Model*');
    // a reason in the unavailable group
    await list.getByRole('button', { name: /Not available to you/ }).click();
    await expect(list.locator('.opt', { hasText: 'Locked model' }).locator('.ln', { hasText: 'approval' })).toHaveText('Needs approval first');
  });

  test('iPhone Photo options: the description renders as Markdown and its labels are plain', async ({ as }) => {
    const page = await as('member');
    const real = await realCatalog(page);
    const model = real.models.find((m) => m.usable !== false);
    expect(model, 'the catalogue needs one usable model').toBeTruthy();
    await mockCatalog(page, (c) => { c.default = model!.id; });
    await mockMe(page, (me) => {
      me.ui.operations = { ...me.ui.operations, image: { ...(me.ui.operations?.image ?? {}), enabled: true } };
      me.ui.ui = { ...me.ui.ui, model_chooser: false };
    });
    await page.route(/\/api\/imajutsu\/capabilities/, (route) => route.fulfill({ json: { presets: [{
      id: 'iphone_photo', label: 'iPhone Photo', description: '**Phone** look\n\n- one\n- two', aspect: '9:16',
      tiers: [{ id: 'std', label: 'Standard', model_id: model!.id, alias: model!.label, status: 'ready', default: true, seconds_hint: null }],
      default_tier: 'std', scene_chips: [{ id: 'day', label: 'Daytime' }], model_id: model!.id }] } }));
    await page.route(/\/api\/media\/options/, (route) => route.fulfill({ json: { models: [{ id: model!.id, label: model!.label, modes: ['txt2img'], limits: {}, defaults: {}, references: 0, image: { sizes: { sizes: [] }, controls: {} } }] } }));
    await page.goto('/chat');
    await appReady(page);
    await page.getByRole('radio', { name: 'Picture' }).click();
    await page.getByRole('button', { name: /iPhone Photo, 9:16/ }).click();
    await page.getByRole('button', { name: 'Options' }).click();
    const po = page.getByRole('group', { name: 'iPhone Photo options' });
    await expect(po.locator('.tiny strong')).toHaveText('Phone');
    await expect(po.locator('.tiny li')).toHaveCount(2);
    await expect(po.getByRole('radio', { name: 'Standard' })).toBeVisible();
  });
});
