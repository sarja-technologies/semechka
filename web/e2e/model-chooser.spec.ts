import { test, expect, modelButton, appReady } from './support/fixtures';
import type { Page } from '@playwright/test';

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
async function realisticCatalog(page: Page) {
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
});
