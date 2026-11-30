// Agent 9's look checks for the right sidebar. The chats, runs, artifacts, agents and browser sessions here are made up and served
// by page.route in the real response format (the real backend still signs the person in). Everything the list shows that a
// snapshot carries is checked; thinking and command rows come from the live event stream, which these mocks do not send, so
// those checks are test.fixme. Written, not yet run in a browser: it is checked on Aurora with the other look specs.
import type { Page } from '@playwright/test';
import { expect, openConversation, test, type Person } from './support';

const CID1 = 'c-look-1', CID2 = 'c-look-2';
const PNG_1X1 = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=';
const OLD = 'r-look-old', NEW = 'r-look-new', OTHER = 'r-look-other';

// the colours of the tokens in app.css (light and dark), as the browser reports them
const TOKEN = {
  light: { warn: 'rgb(135, 90, 15)', info: 'rgb(54, 105, 138)', ok: 'rgb(35, 116, 79)', bad: 'rgb(188, 54, 49)' },
  dark: { warn: 'rgb(217, 164, 65)', info: 'rgb(125, 179, 212)', ok: 'rgb(85, 197, 149)', bad: 'rgb(239, 109, 103)' }
} as const;

type Art = { rec: Record<string, unknown>; type: string; body: string };

async function fixture(person: Person) {
  const p = await person.profile('Market research', { mode: 'auto' });
  const conv = (id: string, last: string) => ({ id, profile_id: p.id, project_id: null, title: id === CID1 ? 'Look test one' : 'Look test two', last_run_id: last, permission_mode: 'auto', archived: false });
  const agent = (id: string, run: string, role: string, title: string, status: string, parent: string | null) =>
    ({ id, run_id: run, role, title, status, parent_agent_id: parent, depth: parent ? 1 : 0 });
  const run = (id: string, cid: string, agents: unknown[], artifacts: unknown[], browser: unknown[] = []) =>
    ({ rec: { id, conversation_id: cid, profile_id: p.id, status: 'succeeded', mode: 'auto', agents, artifacts, tasks: [], created_at: 1, started_at: 1, finished_at: 2 }, browser, events: '' });
  const art = (id: string, run_id: string, title: string, kind: string, mime: string, path: string, body: string): Art =>
    ({ rec: { id, title, kind, mime, run_id, conversation_id: id.startsWith('a-other') ? CID2 : CID1, workspace_path: path, size: body.length, created_at: 1 }, type: mime, body });
  const oldArt = art('a-old-1', OLD, 'Old report', 'report', 'text/markdown', 'reports/old.md', '# Old\n');
  const newArts = [
    art('a-new-1', NEW, 'New report', 'report', 'text/markdown', 'reports/new.md', '# New\n'),
    art('a-init', NEW, '__init__.py', 'code', 'text/x-python', 'pkg/__init__.py', 'x = 1\n'),
    art('a-md', NEW, 'notes.MD', 'document', 'text/plain', 'notes/notes.MD', '---\ntitle: Notes\n---\n\n# Heading one\n\n*Emphasis* text\n'),
    art('a-mdx', NEW, 'guide.mdx', 'document', 'application/octet-stream', 'docs/guide.mdx', '# Guide title\n'),
    art('a-txt', NEW, 'log.txt', 'data', 'text/plain', 'logs/log.txt', '# not a heading\n*raw stars*\n')
  ];
  const otherArt = art('a-other-1', OTHER, 'Other chat report', 'report', 'text/markdown', 'reports/other.md', '# Other\n');
  // a made-up source with a preview, sent on the run's event stream (a snapshot does not carry sources or previews)
  const sourceFrame = (id: number, source: Record<string, unknown>) => `id: ${id}\nevent: source_added\ndata: ${JSON.stringify({ type: 'source_added', id, source })}\n\n`;
  const runs: Record<string, ReturnType<typeof run>> = {
    [OLD]: run(OLD, CID1, [agent('a-old-lead', OLD, 'lead', 'Plan', 'succeeded', null), agent('a-old-help', OLD, 'research', 'Old helper', 'succeeded', 'a-old-lead')], [oldArt.rec]),
    [NEW]: run(NEW, CID1, [
      agent('a-lead', NEW, 'lead', 'Plan the work', 'running', null),
      agent('a-help', NEW, 'research', 'Market sizes', 'waiting_approval', 'a-lead'),
      agent('a-fail', NEW, 'coding', 'Build chart', 'failed', 'a-lead'),
      agent('a-done', NEW, 'review', 'Check numbers', 'succeeded', 'a-lead')
    ], newArts.map((a) => a.rec), [{ id: 'b1', agent_id: 'a-help', url: 'https://example.test/pricing', title: 'Pricing **bold** and *italic*¶', state: 'open', updated_at: 1 }]),
    [OTHER]: run(OTHER, CID2, [agent('a-o-lead', OTHER, 'lead', 'Plan', 'succeeded', null)], [otherArt.rec])
  };
  runs[NEW].events =
    sourceFrame(1, { source_id: 's-look-1', n: 1, url: 'https://example.test/setup', title: 'Setup **bold** and *italic*¶', snippet: 'Preview with **bold** and *italic* text.' }) +
    sourceFrame(2, { source_id: 's-look-2', n: 2, url: 'https://example.test/notes', title: 'Notes on __init__.py and **kwargs', snippet: 'See __init__.py and **kwargs.' });
  const arts: Record<string, Art> = Object.fromEntries([oldArt, ...newArts, otherArt].map((a) => [a.rec.id as string, a]));
  const messages1 = [
    { id: 'm1', conversation_id: CID1, role: 'user', content: 'Old question', run_id: OLD },
    { id: 'm2', conversation_id: CID1, role: 'assistant', content: 'Old answer', run_id: OLD, citations: [] },
    { id: 'm3', conversation_id: CID1, role: 'user', content: 'New question', run_id: NEW },
    { id: 'm4', conversation_id: CID1, role: 'assistant', content: 'New answer', run_id: NEW,
      citations: [{ n: 1, source_id: 's1', url: 'https://example.test/setup', title: 'Setup¶' }] }
  ];
  const messages2 = [
    { id: 'm5', conversation_id: CID2, role: 'user', content: 'Other question', run_id: OTHER },
    { id: 'm6', conversation_id: CID2, role: 'assistant', content: 'Other answer', run_id: OTHER, citations: [] }
  ];
  return {
    convs: {
      [CID1]: { conv: conv(CID1, NEW), messages: messages1, files: [{ path: '__init__.py', kind: 'file' }] },
      [CID2]: { conv: conv(CID2, OTHER), messages: messages2, files: [] }
    } as Record<string, { conv: unknown; messages: unknown[]; files: unknown[] }>,
    runs, arts
  };
}

/** Serves the made-up Work data; any other request goes to the real backend. Only GET is answered here. */
async function serve(page: Page, d: Awaited<ReturnType<typeof fixture>>) {
  await page.route('**/api/work/v2/**', async (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    const path = new URL(route.request().url()).pathname.replace(/^.*\/api\/work\/v2/, '');
    const json = (body: unknown) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
    let m: RegExpMatchArray | null;
    if ((m = /^\/conversations\/([^/]+)$/.exec(path)) && d.convs[m[1]]) return json(d.convs[m[1]].conv);
    if ((m = /^\/conversations\/([^/]+)\/messages$/.exec(path)) && d.convs[m[1]]) return json({ messages: d.convs[m[1]].messages });
    if ((m = /^\/conversations\/([^/]+)\/workspace\/tree$/.exec(path)) && d.convs[m[1]]) return json({ entries: d.convs[m[1]].files });
    if ((m = /^\/runs\/([^/]+)\/events$/.exec(path)) && d.runs[m[1]]) return route.fulfill({ status: 200, contentType: 'text/event-stream', body: d.runs[m[1]].events });
    if ((m = /^\/runs\/([^/]+)\/browser$/.exec(path)) && d.runs[m[1]]) return json(d.runs[m[1]].browser);   // the server answers a bare list
    if ((m = /^\/runs\/([^/]+)$/.exec(path)) && d.runs[m[1]]) return json(d.runs[m[1]].rec);
    if ((m = /^\/artifacts\/([^/]+)\/content$/.exec(path)) && d.arts[m[1]]) return route.fulfill({ status: 200, contentType: d.arts[m[1]].type, body: d.arts[m[1]].body });
    if ((m = /^\/artifacts\/([^/]+)$/.exec(path)) && d.arts[m[1]]) return json(d.arts[m[1]].rec);
    if (/^\/browser\/[^/]+\/screenshot$/.test(path)) return route.fulfill({ status: 200, contentType: 'image/png', body: Buffer.from(PNG_1X1, 'base64') });
    if (path === '/runs') return json({ runs: [] });
    return route.fallback();
  });
}

async function openPanel(page: Page) {
  const panel = page.getByTestId('right-panel');
  if (await panel.isHidden()) await page.getByTestId('panel-toggle').click();
  await expect(panel).toBeVisible();
  return panel;
}

test('the selected agent is the nested helper whose chat is open; the orchestrator is never highlighted', async ({ page, person }) => {
  await serve(page, await fixture(person));
  await openConversation(page, CID1);
  const panel = await openPanel(page);
  const tree = panel.getByRole('tree', { name: 'Agents of this run' });

  await tree.locator('[data-agent="a-help"]').click();
  await expect(tree.getByRole('treeitem', { selected: true }).locator('[data-agent]')).toHaveAttribute('data-agent', 'a-help');
  await expect(page.getByTestId('agent-detail')).toHaveAttribute('data-agent', 'a-help');

  await tree.locator('[data-agent="a-lead"]').click();
  await expect(tree.getByRole('treeitem', { selected: true })).toHaveCount(0);
});

test('an older run: its helper is highlighted in that run, and not in the chat\'s current run', async ({ page, person }) => {
  await serve(page, await fixture(person));
  await openConversation(page, CID1);
  // the old run's own line (its section carries its run id), not the first agents button on the page
  await page.locator(`section.run[data-run="${OLD}"]`).getByRole('button', { name: /\d+ agents/ }).click();
  const panel = await openPanel(page);
  const tree = panel.getByRole('tree', { name: 'Agents of this run' });
  await expect(tree.locator('[data-agent="a-old-help"]')).toBeVisible();
  await expect(tree.locator('[data-agent="a-help"]')).toHaveCount(0);

  await tree.locator('[data-agent="a-old-help"]').click();
  await expect(tree.getByRole('treeitem', { selected: true }).locator('[data-agent]')).toHaveAttribute('data-agent', 'a-old-help');
  await expect(page.getByTestId('agent-detail')).toHaveAttribute('data-agent', 'a-old-help');
});

test('an answer\'s Artifacts link limits the view to its run; Show all lifts it; another chat has its own artifacts', async ({ page, person }) => {
  await serve(page, await fixture(person));
  await openConversation(page, CID1);
  await page.locator('.answer', { hasText: 'Old answer' }).getByTestId('run-artifacts').click();
  const panel = await openPanel(page);
  await expect(panel.locator('[data-row="artifact:a-old-1"]')).toBeVisible();
  await expect(panel.locator('[data-row="artifact:a-new-1"]')).toHaveCount(0);
  await panel.getByRole('button', { name: 'Show all artifacts' }).click();
  await expect(panel.locator('[data-row="artifact:a-new-1"]')).toBeVisible();
  await expect(panel.getByRole('button', { name: 'Show all artifacts' })).toHaveCount(0);

  await panel.getByTestId('panel-back').click();
  await expect(panel.locator('[data-section="artifacts"]')).toBeVisible();

  await openConversation(page, CID2);
  const panel2 = await openPanel(page);
  await panel2.locator('[data-row="show:artifacts"]').click();
  await expect(panel2.locator('[data-row="artifact:a-other-1"]')).toBeVisible();
  await expect(panel2.locator('[data-row="artifact:a-new-1"]')).toHaveCount(0);
  await expect(panel2.getByRole('button', { name: 'Show all artifacts' })).toHaveCount(0);
});

test('Markdown artifacts are formatted (.MD, .mdx with front matter), text stays text, and a file name is shown exactly', async ({ page, person }) => {
  await serve(page, await fixture(person));
  await openConversation(page, CID1);
  const panel = await openPanel(page);
  await panel.locator('[data-row="show:artifacts"]').click();

  await expect(panel.locator('[data-row="artifact:a-init"] .nm')).toHaveText('__init__.py');
  await expect(panel.locator('[data-row="artifact:a-md"] .nm')).toHaveText('notes.MD');

  await panel.locator('[data-row="artifact:a-md"]').click();
  const preview = page.getByTestId('artifact-preview');
  await expect(preview.getByRole('heading', { name: 'Heading one' })).toBeVisible();
  await expect(preview).toContainText('title: Notes');
  await expect(preview.locator('hr')).toHaveCount(0);
  await expect(panel.getByRole('link', { name: 'Download notes.MD' })).toHaveAttribute('href', '/api/work/v2/artifacts/a-md/content');
  await panel.getByTestId('panel-back').click();

  await panel.locator('[data-row="artifact:a-mdx"]').click();
  await expect(page.getByTestId('artifact-preview').getByRole('heading', { name: 'Guide title' })).toBeVisible();
  await panel.getByTestId('panel-back').click();

  await panel.locator('[data-row="artifact:a-txt"]').click();
  await expect(page.getByTestId('artifact-preview').locator('pre')).toContainText('# not a heading');
  await expect(page.getByTestId('artifact-preview').getByRole('heading')).toHaveCount(0);
});

test('agent states show their word and their token colour, in light and dark, from 390 to 1440 px', async ({ page, person }) => {
  await serve(page, await fixture(person));
  for (const scheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme: scheme });
    for (const width of [390, 900, 1000, 1440]) {
      await page.setViewportSize({ width, height: 900 });
      await openConversation(page, CID1);
      const panel = await openPanel(page);
      const tone = TOKEN[scheme];
      const cases: [string, string, string][] = [
        ['waiting_approval', 'Needs approval', tone.warn],
        ['running', 'Running', tone.info],
        ['failed', 'Failed', tone.bad],
        ['succeeded', 'Done', tone.ok]
      ];
      for (const [status, word, colour] of cases) {
        const mark = panel.locator(`.sm[data-status="${status}"]`);
        await expect(mark).toContainText(word);
        await expect(mark).toHaveCSS('color', colour);
        await expect(mark).toBeInViewport();
      }
    }
  }
});

test('source titles, previews, page titles, alt text and tooltips show no ¶ or Markdown marks; names stay exact', async ({ page, person }) => {
  await serve(page, await fixture(person));
  await openConversation(page, CID1);
  const panel = await openPanel(page);
  // the list: the marks are gone; "**kwargs" is a name, so it is the one "**" that stays
  const list = panel.locator('[data-section="sources"]');
  await expect(list).toContainText('Setup bold and italic');
  await expect(list).toContainText('Notes on __init__.py and **kwargs');
  await expect(list).not.toContainText('¶');
  expect((await list.innerText()).replace('**kwargs', '')).not.toMatch(/[*¶]/);

  // the full Sources view: the preview is cleaned too
  await panel.locator('[data-row="show:sources"]').click();
  await expect(panel.getByText('Preview with bold and italic text.')).toBeVisible();
  await expect(panel.getByRole('link', { name: 'Setup bold and italic' })).toBeVisible();
  await expect(panel).toContainText('Notes on __init__.py and **kwargs');
  // the name is in the title and in the preview
  expect((await panel.innerText()).replaceAll('**kwargs', '')).not.toMatch(/[*¶]/);
  await panel.getByTestId('panel-back').click();

  // the Browser section and its full view: the page title and the screenshot's alt text
  const browser = panel.locator('[data-section="browser"]');
  await expect(browser).toContainText('Pricing bold and italic');
  expect((await browser.innerText())).not.toMatch(/[*¶]/);
  await panel.locator('[data-row="show:browser"]').click();
  await expect(panel.locator('p.ttl')).toHaveText('Pricing bold and italic');
  await expect(panel.locator('img[alt^="Screenshot of"]')).toHaveAttribute('alt', 'Screenshot of Pricing bold and italic');
  await panel.getByTestId('panel-back').click();

  // tooltips (title attributes) in the panel show no paragraph mark or Markdown mark
  const tips = await page.getByTestId('right-panel').evaluate((root) => [...root.querySelectorAll('[title]')].map((e) => e.getAttribute('title') ?? '').filter((t) => /[*¶]/.test(t)));
  expect(tips).toEqual([]);
});

test.fixme('thinking never shows in the sidebar', async () => {
  // Reason: thinking arrives only on the live run event stream, which these mocks do not send. Needs an event fixture first.
});

test.fixme('command rows show their state word and colour', async () => {
  // Reason: command rows come from tool and exec events on the live stream, not from the run snapshot these mocks serve.
});
