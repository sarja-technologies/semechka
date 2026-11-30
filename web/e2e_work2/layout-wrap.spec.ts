// The Work chat's text, tables and code fit the column at every width, with the right panel open or closed: long unbroken
// text (a path in inline code, a long link) wraps inside the column; a wide table and a code block scroll inside their own
// box; the page and the chat never scroll sideways; the main column keeps 320 px next to an open panel; the message box and
// the panel's grip are reachable. Text hidden by overflow:hidden counts as cut off. The conversation's messages are fixed
// here (page.route), so the content is exact. Not run yet: run it with the real backend (playwright.work2-real.config.ts).
// It is meant to FAIL on 6fc1a33 (the column's grid had no minmax(0, 1fr), so wide content widened it past its box) and PASS
// with the fix in WorkConversation.svelte, Markdown and AgentChat.
import { expect, openConversation, test } from './support';

const LONG_PATH = `data/exports/${'segment-'.repeat(14)}final-totals.csv`;   // no spaces: it can only wrap by breaking inside
const LONG_URL = `https://example.test/${'a'.repeat(260)}`;
const WIDE = Array.from({ length: 14 }, (_, i) => `column ${i + 1}`);
const ANSWER = [
  `The export is \`${LONG_PATH}\` and it ends with the totals.`,
  `See [the full source list](${LONG_URL}) for the figures.`,
  `| ${WIDE.join(' | ')} |\n| ${WIDE.map(() => '---').join(' | ')} |\n| ${WIDE.map((_, i) => `value ${i + 1}`).join(' | ')} |`,
  '```ts\n' + `const verylongidentifier${'x'.repeat(220)} = compute(1, 2, 3);\n` + '```',
  'Done.'
].join('\n\n');

const CASES = [
  { w: 390, panel: false }, { w: 900, panel: true }, { w: 1000, panel: true }, { w: 1440, panel: true }, { w: 1440, panel: false }
];

for (const c of CASES) {
  test(`the chat's text, tables and code fit at ${c.w} px with the panel ${c.panel ? 'open' : 'closed'}`, async ({ page, person }) => {
    const p = await person.profile('Layout check');
    const conv = await person.conversation(p.id, 'Layout check');
    await page.route(new RegExp(`/api/work/v2/conversations/${conv.id}/messages`), (route) => route.fulfill({ json: [
      { id: 'msg_u', role: 'user', content: 'Show the export', run_id: null, citations: [], attachments: [], created_at: 1 },
      { id: 'msg_a', role: 'assistant', content: ANSWER, run_id: null, citations: [], attachments: [], created_at: 2 }
    ] }));
    await page.setViewportSize({ width: c.w, height: 900 });
    await openConversation(page, conv.id);

    const panel = page.getByTestId('right-panel');
    if (c.panel !== (await panel.isVisible())) await page.getByTestId('panel-toggle').click();
    if (c.panel) await expect(panel).toBeVisible();
    else await expect(panel).toBeHidden();

    const report = await page.evaluate(() => {
      const col = document.querySelector('.column') as HTMLElement | null;
      const answer = document.querySelector('.answer') as HTMLElement | null;
      if (!col || !answer) return { missing: true, offenders: [] as string[], boxes: [] as string[], main: 0, pageWide: 0, colWide: 0, colRight: 0 };
      const cr = col.getBoundingClientRect();
      // the nearest ancestor (inside the answer) that scrolls or clips sideways: the box a wide thing must live in
      const boxOf = (el: Element): HTMLElement | null => {
        for (let p = el.parentElement; p && answer.contains(p); p = p.parentElement) {
          const ox = getComputedStyle(p).overflowX;
          if (ox === 'auto' || ox === 'scroll' || ox === 'hidden') return p;
        }
        return null;
      };
      // a table or code block: the box that scrolls it sideways is itself or the nearest box around it. A box that only clips
      // (hidden) cuts it off, so it does not count
      const scrollerOf = (el: Element): HTMLElement | null => {
        for (let p: Element | null = el; p && answer.contains(p); p = p.parentElement) {
          const ox = getComputedStyle(p).overflowX;
          if (ox === 'auto' || ox === 'scroll') return p as HTMLElement;
          if (ox === 'hidden' || ox === 'clip') return null;
        }
        return null;
      };
      const offenders: string[] = [], boxes: string[] = [];
      for (const el of Array.from(answer.querySelectorAll<HTMLElement>('p, li, h1, h2, h3, h4, blockquote, a, code, pre, table'))) {
        const r = el.getBoundingClientRect();
        if (!r.width) continue;
        const name = `${el.tagName.toLowerCase()}:${(el.textContent ?? '').trim().slice(0, 30)}`;
        const wide = el.tagName === 'PRE' || el.tagName === 'TABLE';
        const box = wide ? scrollerOf(el) : boxOf(el);
        if (wide) {
          // a table or code block scrolls inside its own box, and the box stays inside the column
          if (!box) { boxes.push(`${name}: no box that scrolls it`); continue; }
          const br = box.getBoundingClientRect();
          if (br.right > cr.right + 1) boxes.push(`${name}: its box runs past the column`);
          if (box.scrollWidth <= box.clientWidth) boxes.push(`${name}: its box does not scroll (${box.scrollWidth} <= ${box.clientWidth})`);
          continue;
        }
        if (box) {
          // inside a box that scrolls or clips: the box must sit in the column (its own content is checked as above)
          const br = box.getBoundingClientRect();
          if (br.right > cr.right + 1) offenders.push(`${name}: inside a box past the column`);
          continue;
        }
        if (r.right > cr.right + 1) offenders.push(`${name}: runs past the column by ${Math.round(r.right - cr.right)} px`);
        const display = getComputedStyle(el).display;
        if (display !== 'inline' && el.scrollWidth > el.clientWidth + 1) offenders.push(`${name}: cut off (${el.scrollWidth} > ${el.clientWidth})`);
      }
      const main = document.querySelector('.main') as HTMLElement | null;
      return {
        missing: false, offenders, boxes,
        main: main ? Math.round(main.getBoundingClientRect().width) : 0,
        pageWide: document.documentElement.scrollWidth - window.innerWidth,
        colWide: col.scrollWidth - col.clientWidth,
        colRight: Math.round(cr.right - window.innerWidth)
      };
    });

    expect(report.missing).toBe(false);
    expect(report.offenders).toEqual([]);
    expect(report.boxes).toEqual([]);
    expect(report.pageWide).toBeLessThanOrEqual(0);     // the page does not scroll sideways
    expect(report.colWide).toBeLessThanOrEqual(1);      // nor does the chat's column
    expect(report.colRight).toBeLessThanOrEqual(1);     // the column stays on the screen
    if (c.panel && c.w >= 900) expect(report.main).toBeGreaterThanOrEqual(320);

    // every control a person needs is on the screen: the message box and its send button, and the panel's grip when open
    const box = page.getByLabel('Message', { exact: true });
    await expect(box).toBeVisible();
    const bb = await box.boundingBox();
    expect(bb && bb.x + bb.width <= c.w + 1).toBe(true);
    if (c.panel && c.w >= 900) await expect(page.getByTestId('panel-grip')).toBeVisible();
  });
}
