import { test, expect, modelButton, appReady } from './support/fixtures';
import type { Page } from '@playwright/test';
import path from 'node:path';
import { DIRS, URLS } from './support/env';

// The composer's model picker: one searchable list, families with a context selector, unavailable models dimmed.
type Cat = any;
async function realCatalog(page: Page): Promise<Cat> {
  const r = await page.request.get('/api/models/catalog?operation=text');
  expect(r.ok(), 'catalogue request').toBeTruthy();
  return r.json();
}
async function mockCatalog(page: Page, edit: (c: Cat) => void) {
  await page.route(/\/api\/models\/catalog\?/, async (route) => {
    const op = new URL(route.request().url()).searchParams.get('operation') ?? 'text';
    const c = await realCatalog(page);
    edit(c);
    await route.fulfill({ json: { ...c, operation: op } });
  });
}
const list = (page: Page) => page.getByRole('listbox', { name: 'Models' });
const search = (page: Page) => page.getByRole('combobox', { name: 'Search models' });
const pop = (page: Page) => page.getByRole('dialog', { name: /Choose model/i });

/** Two families with variants, one long name, and one unavailable model, on top of the real catalogue. */
async function realisticCatalog(page: Page, extra?: (c: Cat) => void) {
  const real = await realCatalog(page);
  const usable = real.models.filter((m: any) => m.usable !== false);
  const base = usable[0];
  expect(base, 'the catalogue needs a usable model').toBeTruthy();
  const copy = (id: string, label: string, extra: Record<string, unknown> = {}) => ({ ...base, id, label, alias: label, sub: null, ...extra });
  await mockCatalog(page, (c) => {
    const fam = [
      copy('fam-alpha', 'Alpha 35B'),
      copy('fam-alpha--long', 'Alpha 35B --long', { details: { ...base.details, context_length: 262144 } }),
      copy('fam-alpha--max', 'Alpha 35B --max', { details: { ...base.details, context_length: 1048576 } })
    ];
    const others = Array.from({ length: 14 }, (_, i) => copy(`model-${i}`, `Model number ${i + 1}`));
    const long = copy('model-long', 'A model with a very long display name that must truncate instead of wrapping in the list');
    c.models = [...fam, long, ...others, ...(usable[1] ? [{ ...usable[1], id: 'real-second', label: 'Second real model' }] : [])];
    c.unusable = [{ ...base, id: 'locked-one', label: 'Locked model', usable: false, reason: 'Needs approval from an administrator' }];
    c.sections = [{ id: 'all', title: 'Everything', description: null, collapsed: false, models: c.models.map((m: any) => m.id) }];
    c.favourites = [];
    c.default = 'fam-alpha';
    extra?.(c);
  });
  return base;
}

test.describe('model chooser', () => {
  test('opens from the trigger, searches, and selects with the keyboard; Escape closes and returns focus', async ({ as }) => {
    const page = await as('member');
    await realisticCatalog(page);
    await page.goto('/chat');
    await appReady(page);
    await modelButton(page).click();
    await expect(pop(page)).toBeVisible();
    await expect(search(page)).toBeFocused();
    await expect(list(page).getByRole('option')).not.toHaveCount(0);

    // type to search: only the matching family remains
    await page.keyboard.type('alpha');
    await expect(list(page).getByRole('option')).toHaveCount(1);
    await expect(list(page).getByRole('option', { name: /Alpha 35B/ })).toBeVisible();
    await page.keyboard.press('Backspace');
    await page.keyboard.press('Backspace');
    await page.keyboard.press('Backspace');
    await page.keyboard.press('Backspace');
    await page.keyboard.press('Backspace');

    // arrow keys move the highlight, Home and End jump, and the highlight is announced to assistive tech
    await page.keyboard.press('End');
    const last = list(page).getByRole('option').last();
    await expect(search(page)).toHaveAttribute('aria-activedescendant', (await last.getAttribute('id')) ?? '');
    await page.keyboard.press('Home');
    const first = list(page).getByRole('option').first();
    await expect(search(page)).toHaveAttribute('aria-activedescendant', (await first.getAttribute('id')) ?? '');
    await page.keyboard.press('ArrowDown');
    await page.keyboard.press('ArrowUp');
    await expect(search(page)).toHaveAttribute('aria-activedescendant', (await first.getAttribute('id')) ?? '');

    // Escape closes and puts focus back on the trigger
    await page.keyboard.press('Escape');
    await expect(pop(page)).toBeHidden();
    await expect(modelButton(page)).toBeFocused();
  });

  test('a family is chosen with Enter, its variant is picked from the context selector, and the choice stays when the picker reopens', async ({ as }) => {
    const page = await as('member');
    await realisticCatalog(page);
    await page.goto('/chat');
    await appReady(page);
    await modelButton(page).click();
    await search(page).fill('alpha');
    await page.keyboard.press('Enter');
    await expect(modelButton(page)).toHaveAccessibleName('Model: Alpha 35B');
    await expect(pop(page)).toBeHidden();

    // the context selector lists the family's variants
    await modelButton(page).click();
    const ctx = pop(page).getByRole('combobox', { name: /Context for/ });
    await expect(ctx).toBeVisible();
    await ctx.selectOption({ label: 'Max context · 1M' });
    await page.keyboard.press('Escape');
    await expect(modelButton(page)).toHaveAccessibleName('Model: Alpha 35B --max');

    // the choice stays when the picker is opened again
    await modelButton(page).click();
    await expect(pop(page).getByRole('combobox', { name: /Context for/ })).toHaveValue('fam-alpha--max');
    await page.keyboard.press('Escape');
    await expect(modelButton(page)).toHaveAccessibleName('Model: Alpha 35B --max');
  });

  test('unavailable models are listed dimmed, are not selectable, and say why in their tooltip', async ({ as }) => {
    const page = await as('member');
    await realisticCatalog(page);
    await page.goto('/chat');
    await appReady(page);
    const before = await modelButton(page).innerText();
    await modelButton(page).click();
    const locked = list(page).getByRole('option', { name: /Locked model/ });
    await expect(locked).toHaveAttribute('aria-disabled', 'true');
    await expect(locked).toHaveAttribute('title', 'Needs approval from an administrator');
    await locked.click({ force: true });
    await expect(pop(page)).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(modelButton(page)).toBeFocused();
    expect((await modelButton(page).innerText()).trim()).toBe(before.trim());
  });

  test('the list scrolls inside the panel and a long name stays on one line', async ({ as }) => {
    const page = await as('member');
    await realisticCatalog(page);
    await page.setViewportSize({ width: 390, height: 700 });
    await page.goto('/chat');
    await appReady(page);
    await modelButton(page).click();
    const box = await pop(page).boundingBox();
    expect(box!.x).toBeGreaterThanOrEqual(0);
    expect(box!.x + box!.width).toBeLessThanOrEqual(390);
    expect(box!.y + box!.height).toBeLessThanOrEqual(700);
    const scrolls = await list(page).evaluate((el) => el.scrollHeight > el.clientHeight);
    expect(scrolls).toBeTruthy();
    const label = list(page).getByRole('option', { name: /very long display name/ }).locator('.lb');
    const h = await label.evaluate((el) => el.getBoundingClientRect().height);
    expect(h).toBeLessThan(24);
  });

  test('a search with no match says so, and clearing it brings the list back', async ({ as }) => {
    const page = await as('member');
    await realisticCatalog(page);
    await page.goto('/chat');
    await appReady(page);
    await modelButton(page).click();
    const all = await list(page).getByRole('option').count();
    await page.keyboard.type('zzqqxx');
    await expect(list(page).getByRole('option')).toHaveCount(0);
    await expect(list(page).getByText('No model matches.')).toBeVisible();
    for (let i = 0; i < 6; i++) await page.keyboard.press('Backspace');
    await expect(list(page).getByRole('option')).toHaveCount(all);
    await expect(list(page).getByText('No model matches.')).toBeHidden();
  });

  test('ArrowDown and ArrowUp move the highlight one row at a time, and Enter on the highlight chooses it', async ({ as }) => {
    const page = await as('member');
    await realisticCatalog(page);
    await page.goto('/chat');
    await appReady(page);
    await modelButton(page).click();
    const opts = list(page).getByRole('option');
    const ids = await opts.evaluateAll((els) => els.map((e) => e.id));
    await page.keyboard.press('ArrowDown');
    await expect(search(page)).toHaveAttribute('aria-activedescendant', ids[1]);
    await page.keyboard.press('ArrowDown');
    await expect(search(page)).toHaveAttribute('aria-activedescendant', ids[2]);
    await page.keyboard.press('ArrowUp');
    await expect(search(page)).toHaveAttribute('aria-activedescendant', ids[1]);
    await page.keyboard.press('Enter');
    await expect(pop(page)).toBeHidden();
    await expect(modelButton(page)).toBeFocused();
    await expect(modelButton(page)).toHaveAccessibleName(/^Model: /);
  });

  test('Tab leaves the list and closes the picker, and focus does not stay inside it', async ({ as }) => {
    const page = await as('member');
    await realisticCatalog(page);
    await page.goto('/chat');
    await appReady(page);
    await modelButton(page).click();
    await expect(search(page)).toBeFocused();
    await page.keyboard.press('Tab');
    await expect(pop(page)).toBeHidden();
    const inside = await page.evaluate(() => !!document.activeElement?.closest('[role="dialog"]'));
    expect(inside).toBeFalsy();
  });

  // The `as` fixture forces a 1280x800 desktop context, so the phone and small-window cases open their own context.
  const signedIn = async (browser: import('@playwright/test').Browser, opts: Record<string, unknown>) => {
    const ctx = await browser.newContext({ storageState: path.join(DIRS.auth, 'member.json'), baseURL: URLS.seeded, ...opts });
    return { ctx, page: await ctx.newPage() };
  };

  test('phone 390x844 with touch: the picker opens by tap, fits the screen, and rows are at least 44px tall', async ({ browser }) => {
    const { ctx, page } = await signedIn(browser, { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });
    try {
      await realisticCatalog(page);
      await page.goto('/chat');
      await appReady(page);
      await modelButton(page).tap();
      await expect(pop(page)).toBeVisible();
      const box = await pop(page).boundingBox();
      expect(box!.x).toBeGreaterThanOrEqual(0);
      expect(box!.x + box!.width).toBeLessThanOrEqual(390);
      expect(box!.y).toBeGreaterThanOrEqual(0);
      expect(box!.y + box!.height).toBeLessThanOrEqual(844);
      const h = await list(page).getByRole('option').first().evaluate((el) => el.getBoundingClientRect().height);
      expect(h).toBeGreaterThanOrEqual(43.5); // 44px min-height; layout rounds to 43.99998
      await list(page).getByRole('option', { name: /Second real model/ }).tap();
      await expect(modelButton(page)).toHaveAccessibleName('Model: Second real model');
    } finally { await ctx.close(); }
  });

  test('small desktop window 800x560: the picker stays inside the window and the list reaches its last row', async ({ browser }) => {
    const { ctx, page } = await signedIn(browser, { viewport: { width: 800, height: 560 } });
    try {
      await realisticCatalog(page);
      await page.goto('/chat');
      await appReady(page);
      await modelButton(page).click();
      const box = await pop(page).boundingBox();
      expect(box!.x + box!.width).toBeLessThanOrEqual(800);
      expect(box!.y + box!.height).toBeLessThanOrEqual(560);
      await page.keyboard.press('End');
      await expect(list(page).getByRole('option').last()).toBeInViewport();
    } finally { await ctx.close(); }
  });

  test('switching the model changes the label and the next message is sent with the new model id', async ({ as }) => {
    const page = await as('member');
    await realisticCatalog(page);
    const sent: { url: string; model_id: unknown }[] = [];
    await page.route(/\/api\/chat\/(ephemeral\/generate|conversations\/[^/]+\/generate)/, async (route) => {
      const body = route.request().postDataJSON() as { model_id?: unknown };
      sent.push({ url: route.request().url(), model_id: body.model_id });
      await route.fulfill({ status: 503, json: { detail: { code: 'stubbed', message: 'stubbed for the test' } } });
    });
    await page.goto('/chat');
    await appReady(page);
    await modelButton(page).click();
    await list(page).getByRole('option', { name: /Second real model/ }).click();
    await expect(modelButton(page)).toHaveAccessibleName('Model: Second real model');
    await page.locator('#msg').fill('hello from the test');
    await page.locator('#msg').press('Enter');
    await expect.poll(() => sent.length).toBeGreaterThan(0);
    expect(sent[0].model_id).toBe('real-second');
  });

  test('external models: one privacy note above each run of external models, not one per row', async ({ as }) => {
    const page = await as('member');
    const errs: string[] = [];
    page.on('pageerror', (e) => errs.push(e.message));
    await realisticCatalog(page, (c) => {
      for (const m of c.models) if (m.id === 'fam-alpha' || m.id === 'fam-alpha--long' || m.id === 'model-0') m.external = true;
    });
    await page.goto('/chat');
    await appReady(page);
    await modelButton(page).click();
    await expect(pop(page)).toBeVisible();
    await expect(list(page).getByRole('note')).toHaveCount(2);
    await expect(list(page).getByText('External: your messages leave this server').first()).toBeVisible();
    expect(errs, 'page errors').toEqual([]);
    await page.keyboard.press('Escape');
  });

  test('the favourite star is reachable from the keyboard: Shift+Enter on the highlighted model stores it', async ({ as }) => {
    const page = await as('member');
    await realisticCatalog(page);
    const saved: unknown[] = [];
    await page.route('**/api/me', async (route) => {
      if (route.request().method() === 'PATCH') saved.push(route.request().postDataJSON());
      await route.fallback();
    });
    await page.goto('/chat');
    await appReady(page);
    await modelButton(page).click();
    await search(page).fill('Second real');
    await page.keyboard.press('Shift+Enter');
    await expect.poll(() => saved.length).toBeGreaterThan(0);
    expect(JSON.stringify(saved[0])).toContain('real-second');
  });
});
