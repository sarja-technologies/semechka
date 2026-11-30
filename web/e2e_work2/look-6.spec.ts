import { test, expect } from './support';

const appReady = (page: import('@playwright/test').Page) => expect(page.getByRole('button', { name: /^Account: / })).toBeVisible();

// Look 6, header: the product name, the tabs and the account button at each width, with Work's right sidebar open at 1000px,
// and keyboard focus outlines inside the header. Made-up text only. Written, not yet run in a browser.

type Box = { left: number; right: number; top: number; bottom: number; w: number };

async function headerMetrics(page: import('@playwright/test').Page) {
  return page.evaluate(() => {
    const box = (el: Element | null): Box | null => {
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, w: r.width };
    };
    const hdr = document.querySelector('header.hdr') as HTMLElement;
    const bn = document.querySelector('header .bn') as HTMLElement | null;
    const tabs = [...document.querySelectorAll('header .tab')];
    const av = document.querySelector('header .av') as HTMLElement | null;
    const r = document.querySelector('header .r');
    const l = document.querySelector('header .l');
    return {
      headerWidth: hdr.getBoundingClientRect().width,
      headerRight: hdr.getBoundingClientRect().right,   // like every other position here, measured from the window's left edge
      centred: hdr.classList.contains('center'),
      name: bn?.textContent?.trim() ?? '',
      nameTruncated: bn ? bn.scrollWidth > bn.clientWidth + 1 : true,
      brand: box(document.querySelector('header .brand')),
      tabs: tabs.map((t) => ({ label: t.textContent?.trim() ?? '', ...(box(t) as Box), scrollW: (t as HTMLElement).scrollWidth, clientW: (t as HTMLElement).clientWidth })),
      title: box(document.querySelector('header .ttl')),
      account: box(av),
      rightBox: box(r),
      leftBox: box(l),
      pageScroll: document.documentElement.scrollWidth - document.documentElement.clientWidth,
    };
  });
}

for (const w of [390, 900, 1000, 1440]) {
  test(`the header fits at ${w}px: name, tabs and account button fully visible`, async ({ page, person }) => {
    void person;
    await page.setViewportSize({ width: w, height: 800 });
    await page.goto('/work');
    await appReady(page);
    const m = await headerMetrics(page);
    // Measured numbers go to the test log so the report can quote them.
    console.log(`look-6 header ${w}px centred=${m.centred} header=${m.headerWidth} name="${m.name}" tabs=${m.tabs.length} title=${m.title?.w ?? 0} account=${m.account?.w ?? 0}`);
    expect(m.pageScroll, 'page scrolls sideways').toBeLessThanOrEqual(1);
    expect(m.account, 'account button missing').not.toBeNull();
    expect(m.account!.right).toBeLessThanOrEqual(m.headerRight + 1);
    expect(m.account!.w).toBeGreaterThanOrEqual(30);
    if (w >= 900) {
      expect(m.nameTruncated, 'the name is cut off with "..."').toBe(false);
      for (const t of m.tabs) {
        expect(t.scrollW, `tab "${t.label}" wraps or is clipped`).toBeLessThanOrEqual(t.clientW + 1);
        expect(t.w, `tab "${t.label}" was squeezed`).toBeGreaterThanOrEqual(40);
      }
      // Nothing in the left group may run into the right group.
      if (m.leftBox && m.rightBox) expect(m.leftBox.right <= m.rightBox.left + 1, 'left group overlaps the account buttons').toBe(true);
    }
  });
}

test('the header name and tabs stay whole at 1000px with the Work right sidebar open', async ({ page, person }) => {
  // the right sidebar belongs to a chat: the new chat page has none
  const p = await person.profile('Header check');
  const c = await person.conversation(p.id, 'Header check');
  await page.setViewportSize({ width: 1000, height: 800 });
  await page.goto(`/work/c/${c.id}`);
  await appReady(page);
  const toggle = page.getByTestId('panel-toggle');
  const panel = page.getByTestId('right-panel');
  await expect(toggle).toBeVisible();
  if (!(await panel.isVisible())) await toggle.click();
  await expect(panel).toBeVisible();
  const m = await headerMetrics(page);
  expect(m.nameTruncated, 'the name is cut off').toBe(false);
  expect(m.name.length).toBeGreaterThan(2);
  for (const t of m.tabs) expect(t.scrollW, `tab "${t.label}" clipped`).toBeLessThanOrEqual(t.clientW + 1);
  if (m.leftBox && m.rightBox) expect(m.leftBox.right <= m.rightBox.left + 1).toBe(true);
});

test('every header control gets a full focus outline when reached by Tab', async ({ page, person }) => {
  void person;
  await page.setViewportSize({ width: 1000, height: 800 });
  await page.goto('/work');
  await appReady(page);
  const seen: string[] = [];
  for (let i = 0; i < 30; i++) {
    await page.keyboard.press('Tab');
    const info = await page.evaluate(() => {
      const el = document.activeElement as HTMLElement | null;
      if (!el || !el.closest('header.hdr')) return null;
      const cs = getComputedStyle(el);
      const hdr = document.querySelector('header.hdr')!.getBoundingClientRect();
      const r = el.getBoundingClientRect();
      // Any ancestor inside the header that clips its children would cut the outline.
      let clipped = false;
      for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
        const o = getComputedStyle(p);
        if (/(hidden|clip|auto|scroll)/.test(o.overflowX) && p.closest('header.hdr')) {
          const pr = p.getBoundingClientRect();
          if (r.left - 3 < pr.left || r.right + 3 > pr.right || r.top - 3 < pr.top || r.bottom + 3 > pr.bottom) clipped = true;
        }
      }
      return { label: (el.textContent || el.getAttribute('aria-label') || el.className).trim().slice(0, 30), outline: cs.outlineStyle, outlineW: parseFloat(cs.outlineWidth),
        fits: r.left - 3 >= hdr.left - 1 && r.right + 3 <= hdr.right + 1 && r.top - 3 >= hdr.top - 1 && r.bottom + 3 <= hdr.bottom + 1, clipped };
    });
    if (!info) continue;
    seen.push(info.label);
    expect(info.outline, `no focus outline on "${info.label}"`).not.toBe('none');
    expect(info.clipped, `focus outline on "${info.label}" is cut off by its container`).toBe(false);
    expect(info.fits, `focus outline on "${info.label}" is outside the header`).toBe(true);
  }
  expect(seen.length, 'no header control took keyboard focus').toBeGreaterThan(1);
});
