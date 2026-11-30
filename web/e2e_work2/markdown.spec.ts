// Markdown in the Files viewer, the Artifacts viewer, tool rows and a profile's memories: headings, bold and italics render (no raw
// # or *), the whole-file fixes (a file in one markdown fence, an indented file, a BOM, literal \n breaks) apply to whole files,
// raw HTML stays text, commands and other files stay plain text, a wide table scrolls inside its box, and scrolling past the end
// of a box does not move the page or the pane around it. Not run yet: written against the helpers in support.ts and the flows of
// panel.spec.ts and settings.spec.ts; run it with the real backend (playwright.work2-real.config.ts).
// Test data: the TOPIC run (backend/tests/work2_webscript.py) gives the lead's write_file calls for README.md, data/market.csv and
// chart.html, its run_command, and the researcher's write of notes/competitors.md. No scripted run reads a .md file yet, so the
// read case below is test.fixme until the script adds the call it needs.
import path from 'node:path';
import os from 'node:os';
import { mkdtempSync, writeFileSync } from 'node:fs';
import type { Locator, Page } from '@playwright/test';
import { expect, mobile, noOverflow, openConversation, openTab, shot, test, TOPIC, type Person } from './support';

const W = '/api/work/v2';
const WIDE = Array.from({ length: 14 }, (_, i) => `column ${i + 1}`);
const LONG = Array.from({ length: 120 }, (_, i) => `Paragraph ${i + 1} with **bold ${i + 1}** and *italic*.`).join('\n\n');

// one file per case, so each rule is checked on its own; the table case is wide on purpose
const CASES: Record<string, string> = {
  'cases-plain.md': '# Title\n\n**bold** and *italic*\n\n- one\n- two\n\n<b>raw</b> tag\n',
  'cases-fenced.md': '```markdown\n# Wrapped\n\n**bold** inside\n```\n',
  'cases-indented.md': '    # Indented\n\n    **bold** text\n',
  'cases-literal.md': '# Literal\\n\\n**bold** after\\n\\n- one\\n- two',
  'cases-bom.md': '\uFEFF## Bommed\n\n**bold**\n',
  'cases-table.md': `# Wide\n\n| ${WIDE.join(' | ')} |\n| ${WIDE.map(() => '---').join(' | ')} |\n| ${WIDE.map((_, i) => `value ${i + 1}`).join(' | ')} |\n`,
  'cases-long.md': `# Long\n\n${LONG}\n`,
};

async function finished(person: Person) {
  const p = await person.profile('Market research', { mode: 'auto' });
  const j = await person.project(p.id, 'Heat pumps 2026');
  return person.finishedRun({ pid: p.id, prj: j.id, text: TOPIC, mode: 'auto' });
}

/** Open the right panel if it is closed, then its Files tab, then the data folder (the upload target). */
async function openFiles(page: Page, panel: Locator) {
  if (!(await panel.isVisible())) await page.getByTestId('panel-toggle').click();
  await openTab(panel, 'Files');
  await panel.getByRole('button', { name: 'data', exact: true }).click();
}

async function uploadCases(panel: Locator) {
  const dir = mkdtempSync(path.join(os.tmpdir(), 'w2-md-'));
  const files = Object.entries(CASES).map(([name, text]) => { const f = path.join(dir, name); writeFileSync(f, text); return f; });
  await expect(panel.getByText('Uploads go to data/')).toBeVisible();
  await panel.getByLabel('Files to upload').setInputFiles(files);
  await expect(panel.getByRole('button', { name: /cases-plain\.md/ })).toBeVisible();
}

/** Tool rows: the group's summary line opens its list, and a row opens on its own line. */
async function openActions(group: Locator) {
  const b = group.getByRole('button').first();
  if ((await b.getAttribute('aria-expanded')) !== 'true') await b.click();
}
async function openRow(row: Locator) {
  const line = row.locator('button.line').first();
  if ((await line.getAttribute('aria-expanded')) !== 'true') await line.click();
}

/** Scrolling past the end of `box` does not move the page or any pane around it: the box reaches its end, and one more
 *  gesture over it leaves every ancestor's scroll position as it was. */
async function expectContained(page: Page, box: Locator, axis: 'x' | 'y') {
  await box.evaluate((e) => e.setAttribute('data-chain', '1'));
  const scrollable = await box.evaluate((e, a) => (a === 'y' ? e.scrollHeight > e.clientHeight : e.scrollWidth > e.clientWidth), axis);
  expect(scrollable, `${axis} scroll in the box`).toBe(true);
  await box.hover();
  const ancestors = () => page.evaluate(() => {
    const t = document.querySelector<HTMLElement>('[data-chain="1"]');
    const out: number[] = [window.scrollX, window.scrollY];
    for (let p = t?.parentElement ?? null; p; p = p.parentElement) out.push(p.scrollTop, p.scrollLeft);
    return out;
  });
  const before = await ancestors();
  const dx = axis === 'x' ? 800 : 0, dy = axis === 'y' ? 800 : 0;
  await expect.poll(async () => {
    await page.mouse.wheel(dx, dy);
    return box.evaluate((e, a) => (a === 'y' ? e.scrollTop + e.clientHeight >= e.scrollHeight - 1 : e.scrollLeft + e.clientWidth >= e.scrollWidth - 1), axis);
  }, { timeout: 15_000 }).toBe(true);
  await page.mouse.wheel(dx, dy);
  await page.waitForTimeout(300);
  expect(await ancestors()).toEqual(before);
}

test('files: headings, bold and italics render; whole-file fixes apply to whole files only; a long file scrolls in its own box', async ({ page, person }) => {
  const r = await finished(person);
  await openConversation(page, r.cid);
  const panel = page.getByTestId('right-panel');
  await openFiles(page, panel);
  await uploadCases(panel);

  // plain: real headings, bold, italics and a list; raw HTML is shown as text, not as markup
  await panel.getByRole('button', { name: /cases-plain\.md/ }).click();
  await expect(panel.getByRole('heading', { name: 'Title', level: 1 })).toBeVisible();
  await expect(panel.locator('.md strong', { hasText: 'bold' })).toBeVisible();
  await expect(panel.locator('.md em', { hasText: 'italic' })).toBeVisible();
  await expect(panel.locator('.md li')).toHaveCount(2);
  await expect(panel.locator('.md b')).toHaveCount(0);
  await expect(panel.locator('.md')).toContainText('<b>raw</b> tag');
  await expect(panel.locator('.md')).not.toContainText('# Title');
  await panel.getByRole('button', { name: 'Back to the files' }).click();

  // a whole file inside one markdown fence is the document, not a code block
  await panel.getByRole('button', { name: /cases-fenced\.md/ }).click();
  await expect(panel.getByRole('heading', { name: 'Wrapped', level: 1 })).toBeVisible();
  await expect(panel.locator('.md strong', { hasText: 'bold' })).toBeVisible();
  await expect(panel.locator('.md pre')).toHaveCount(0);
  await panel.getByRole('button', { name: 'Back to the files' }).click();

  // a whole file indented by four spaces
  await panel.getByRole('button', { name: /cases-indented\.md/ }).click();
  await expect(panel.getByRole('heading', { name: 'Indented', level: 1 })).toBeVisible();
  await expect(panel.locator('.md pre')).toHaveCount(0);
  await panel.getByRole('button', { name: 'Back to the files' }).click();

  // literal \n text standing for line breaks
  await panel.getByRole('button', { name: /cases-literal\.md/ }).click();
  await expect(panel.getByRole('heading', { name: 'Literal', level: 1 })).toBeVisible();
  await expect(panel.locator('.md li')).toHaveCount(2);
  await expect(panel.locator('.md')).not.toContainText('\\n');
  await panel.getByRole('button', { name: 'Back to the files' }).click();

  // a byte order mark at the start
  await panel.getByRole('button', { name: /cases-bom\.md/ }).click();
  await expect(panel.getByRole('heading', { name: 'Bommed', level: 2 })).toBeVisible();
  await expect(panel.locator('.md strong', { hasText: 'bold' })).toBeVisible();
  await panel.getByRole('button', { name: 'Back to the files' }).click();

  // a wide table scrolls inside the file's box; the page does not move sideways
  await panel.getByRole('button', { name: /cases-table\.md/ }).click();
  await expect(panel.locator('.md table')).toBeVisible();
  expect(await panel.locator('.md').evaluate((e) => e.scrollWidth > e.clientWidth)).toBe(true);
  await noOverflow(page);
  await panel.getByRole('button', { name: 'Back to the files' }).click();

  // a long file: the box scrolls, and scrolling past its end does not move the page
  await panel.getByRole('button', { name: /cases-long\.md/ }).click();
  await expect(panel.getByRole('heading', { name: 'Long', level: 1 })).toBeVisible();
  await expectContained(page, panel.locator('.md').first(), 'y');
  await noOverflow(page);
  await shot(page, 'markdown-files-1440');
});

test('artifacts: a rendered report has real headings and no raw marks', async ({ page, person }) => {
  const r = await finished(person);
  await openConversation(page, r.cid);
  const panel = page.getByTestId('right-panel');
  if (!(await panel.isVisible())) await page.getByTestId('panel-toggle').click();
  await openTab(panel, 'Artifacts');
  await panel.getByRole('button', { name: /European heat pumps 2026/ }).click();
  const preview = panel.getByTestId('artifact-preview');
  await expect(preview.getByRole('heading', { name: 'Method' })).toBeVisible();
  await expect(preview).not.toContainText('## Method');
  await shot(page, 'markdown-artifacts-1440');
});

test('tool rows: a Markdown file an agent wrote renders as a document; CSV, HTML and commands stay plain text', async ({ page, person }) => {
  const r = await finished(person);
  await openConversation(page, r.cid);
  // the lead's action group that holds the command; its write_file calls are the three files of the run
  const group = page.locator('[data-testid="actions"]:has([data-tool="run_command"])').first();
  await openActions(group);
  const writes = group.locator('.tr[data-tool="write_file"]');
  await expect(writes).toHaveCount(3);
  for (let i = 0; i < 3; i++) await openRow(writes.nth(i));

  // README.md is Markdown: a heading, a list and inline code, with no raw marks
  const readme = writes.filter({ hasText: 'Working files of the market sizing' });
  await expect(readme).toHaveCount(1);
  await expect(readme.locator('.md').getByRole('heading', { name: 'Heat pump market 2026', level: 1 })).toBeVisible();
  await expect(readme.locator('.md li')).toHaveCount(3);
  await expect(readme.locator('.md code', { hasText: 'data/market.csv' })).toHaveCount(1);
  await expect(readme.locator('.md')).not.toContainText('# Heat');

  // data/market.csv stays text: the content is in a <pre>, not a Markdown document
  const csv = writes.filter({ hasText: 'segment,value_eur_bn' });
  await expect(csv).toHaveCount(1);
  await expect(csv.locator('.md')).toHaveCount(0);
  await expect(csv.locator('dd pre')).toContainText('Residential,9.1');

  // chart.html stays source text
  const html = writes.filter({ hasText: '<!doctype html>' });
  await expect(html).toHaveCount(1);
  await expect(html.locator('.md')).toHaveCount(0);
  await expect(html.locator('dd pre')).toContainText('<!doctype html>');

  // the command stays terminal output
  const cmd = group.locator('.tr[data-tool="run_command"]');
  await openRow(cmd);
  await expect(cmd.locator('pre.term')).toBeVisible();
  await expect(cmd.locator('.md')).toHaveCount(0);
  await shot(page, 'markdown-toolrow-1440');
});

test('agent chat: the researcher\'s notes.md write renders as a document', async ({ page, person }) => {
  const r = await finished(person);
  await openConversation(page, r.cid);
  const panel = page.getByTestId('right-panel');
  if (!(await panel.isVisible())) await page.getByTestId('panel-toggle').click();
  await openTab(panel, 'Agents');
  await panel.getByRole('button', { name: /Research: competitors/ }).click();
  const detail = page.getByTestId('agent-detail');
  const group = detail.locator('[data-testid="actions"]:has([data-tool="write_file"])').first();
  await openActions(group);
  const note = group.locator('.tr[data-tool="write_file"]');
  await expect(note).toHaveCount(1);
  await openRow(note);
  await expect(note.locator('.md').getByRole('heading', { name: 'Competitors', level: 1 })).toBeVisible();
  await expect(note.locator('.md li')).toHaveCount(2);
  await expect(note.locator('.md')).not.toContainText('# Competitors');
});

// The read case needs data the scripted runs do not have yet: the researcher's script (backend/tests/work2_webscript.py, web_sub,
// the "beta" branch) must call read_file on notes/competitors.md after its write_file, and that note must contain **bold** text
// and a raw <b>tag</b> line. Until then this test does not run and is not reported as covered.
test.fixme('agent chat: a Markdown file an agent read renders as a document, with bold and raw HTML kept as text', async ({ page, person }) => {
  const r = await finished(person);
  await openConversation(page, r.cid);
  const panel = page.getByTestId('right-panel');
  await openTab(panel, 'Agents');
  await panel.getByRole('button', { name: /Research: competitors/ }).click();
  const detail = page.getByTestId('agent-detail');
  const group = detail.locator('[data-testid="actions"]:has([data-tool="read_file"])').first();
  await openActions(group);
  const read = group.locator('.tr[data-tool="read_file"]');
  await openRow(read);
  await expect(read.locator('.md strong', { hasText: 'Beta Insights' })).toBeVisible();
  await expect(read.locator('.md').getByRole('heading', { name: 'Competitors', level: 1 })).toBeVisible();
  await expect(read.locator('.md')).toContainText('<b>raw</b>');
  await expect(read.locator('.md b')).toHaveCount(0);
});

test('memory: a saved memory shows as Markdown, and its edit box keeps the plain text', async ({ page, person }) => {
  const p = await person.profile('Memory check');
  const text = '##Heading\n\n**Price:**12 EUR and *italic*\n\n<i>raw</i> tag';
  await person.api.post(`${W}/profiles/${p.id}/memories`, { text, kind: 'fact' });
  await page.goto('/work');
  await page.getByTestId('profile-switcher').click();
  await page.getByRole('menuitem', { name: 'Profile settings' }).click();
  await expect(page.getByRole('heading', { name: 'Memory check', level: 1 })).toBeVisible();

  const memory = page.locator('#memory');
  const item = memory.locator('[data-testid="memory"]', { hasText: 'Price:' });
  await expect(item.getByRole('heading', { name: 'Heading' })).toBeVisible();
  await expect(item.locator('strong', { hasText: 'Price:' })).toBeVisible();
  await expect(item.locator('em', { hasText: 'italic' })).toBeVisible();
  await expect(item.locator('i')).toHaveCount(0);
  await expect(item).toContainText('<i>raw</i> tag');
  await noOverflow(page);
  await shot(page, 'markdown-memory-1440');

  await item.getByRole('button', { name: 'Edit this memory' }).click();
  await expect(memory.getByLabel('Memory text')).toHaveValue(text);
  await memory.getByRole('button', { name: 'Cancel' }).click();
});

test.describe('phone width', () => {
  test.use(mobile);

  test('files: formatting, a wide table inside its box, no sideways page scroll', async ({ page, person }) => {
    const r = await finished(person);
    await openConversation(page, r.cid);
    const panel = page.getByTestId('right-panel');
    await openFiles(page, panel);
    await uploadCases(panel);
    await panel.getByRole('button', { name: /cases-plain\.md/ }).click();
    await expect(panel.getByRole('heading', { name: 'Title', level: 1 })).toBeVisible();
    await expect(panel.locator('.md strong', { hasText: 'bold' })).toBeVisible();
    await panel.getByRole('button', { name: 'Back to the files' }).click();
    await panel.getByRole('button', { name: /cases-table\.md/ }).click();
    await expect(panel.locator('.md table')).toBeVisible();
    await noOverflow(page);
    await expectContained(page, panel.locator('.md').first(), 'x');
    await shot(page, 'markdown-files-390');
  });

  test('artifacts: formatting and no sideways page scroll', async ({ page, person }) => {
    const r = await finished(person);
    await openConversation(page, r.cid);
    const panel = page.getByTestId('right-panel');
    if (!(await panel.isVisible())) await page.getByTestId('panel-toggle').click();
    await openTab(panel, 'Artifacts');
    await panel.getByRole('button', { name: /European heat pumps 2026/ }).click();
    const preview = panel.getByTestId('artifact-preview');
    await expect(preview.getByRole('heading', { name: 'Method' })).toBeVisible();
    await expect(preview).not.toContainText('## Method');
    await noOverflow(page);
    await shot(page, 'markdown-artifacts-390');
  });

  test('memory: a wide table scrolls inside the memory, and the page does not move', async ({ page, person }) => {
    const p = await person.profile('Memory phone');
    await person.api.post(`${W}/profiles/${p.id}/memories`, { text: `**Price:**12 EUR\n\n| ${WIDE.join(' | ')} |\n| ${WIDE.map(() => '---').join(' | ')} |`, kind: 'fact' });
    await page.goto('/work');
    await page.getByTestId('profile-switcher').click();
    await page.getByRole('menuitem', { name: 'Profile settings' }).click();
    const item = page.locator('#memory [data-testid="memory"]', { hasText: 'Price:' });
    await expect(item.locator('strong', { hasText: 'Price:' })).toBeVisible();
    await noOverflow(page);
    await expectContained(page, item.locator('.mtext'), 'x');
    await shot(page, 'markdown-memory-390');
  });
});
