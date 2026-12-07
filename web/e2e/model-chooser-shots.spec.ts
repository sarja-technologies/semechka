import { test, expect, modelButton, appReady } from './support/fixtures';
import type { Page } from '@playwright/test';
import { mkdirSync } from 'node:fs';

// Screenshots of the picker for visual QA (simulated data: the mock catalogue from model-chooser.spec.ts).
// Writes to $PICKER_QA_DIR (default: test-results/picker-qa). Run before and after a change to compare.
const OUT = process.env.PICKER_QA_DIR || 'test-results/picker-qa';
const pop = (page: Page) => page.getByRole('dialog', { name: /Choose model/i });

async function mockCatalog(page: Page) {
  await page.route(/\/api\/models\/catalog\?/, async (route) => {
    const r = await page.request.get('/api/models/catalog?operation=text');
    const c = await r.json();
    const usable = c.models.filter((m: any) => m.usable !== false);
    const base = usable[0];
    const copy = (id: string, label: string, extra: Record<string, unknown> = {}) => ({ ...base, id, label, alias: label, sub: null, ...extra });
    const fam = [copy('fam-alpha', 'Alpha 35B'), copy('fam-alpha--long', 'Alpha 35B --long', { details: { ...base.details, context_length: 262144 } }),
      copy('fam-alpha--max', 'Alpha 35B --max', { details: { ...base.details, context_length: 1048576 } })];
    const others = Array.from({ length: 14 }, (_, i) => copy(`model-${i}`, `Model number ${i + 1}`));
    c.models = [...fam, copy('model-long', 'A model with a very long display name that must truncate instead of wrapping in the list'), ...others,
      ...(usable[1] ? [{ ...usable[1], id: 'real-second', label: 'Second real model', alias: 'Second real model', sub: null }] : [])];
    c.unusable = [{ ...base, id: 'locked-one', label: 'Locked model', usable: false, reason: 'Needs approval from an administrator' }];
    c.sections = [{ id: 'all', title: 'Everything', description: null, collapsed: false, models: c.models.map((m: any) => m.id) }];
    c.favourites = [];
    c.default = 'fam-alpha';
    await route.fulfill({ json: { ...c, operation: 'text' } });
  });
}

for (const [name, w, h] of [['desktop-1440x900', 1440, 900], ['phone-390x844', 390, 844]] as const) {
  test(`picker screenshots ${name}`, async ({ as }) => {
    mkdirSync(OUT, { recursive: true });
    const page = await as('member');
    await page.setViewportSize({ width: w, height: h });
    await mockCatalog(page);
    await page.goto('/chat');
    await appReady(page);
    await page.screenshot({ path: `${OUT}/${name}-closed.png` });
    await modelButton(page).click();
    await expect(pop(page)).toBeVisible();
    await page.screenshot({ path: `${OUT}/${name}-open.png` });
    await page.getByRole('combobox', { name: 'Search models' }).fill('zzqq');
    await page.screenshot({ path: `${OUT}/${name}-noresults.png` });
    await page.getByRole('combobox', { name: 'Search models' }).fill('model');
    await page.screenshot({ path: `${OUT}/${name}-search.png` });
    await page.keyboard.press('Escape');
    await expect(pop(page)).toBeHidden();
  });
}
