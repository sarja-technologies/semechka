// Markdown in the creative pages, Library and Help (agent 11). Model, person, admin and file text is shown as formatted
// text or as one plain line; prompts, file names and edit boxes stay exactly as written. Mocked data is made up and
// written as in test notes. Written, not yet run in a browser (no build, no dev server in this pass).
import type { Locator } from '@playwright/test';
import { test, expect, appReady } from './support/fixtures';

/** Visible text inside `scope`, with raw Markdown marks found in it. Runs in the page. */
async function rawMarks(scope: Locator): Promise<string[]> {
  return scope.evaluate((root) => {
    const SKIP = 'textarea, input, select, script, style, pre, code, [contenteditable]:not([contenteditable="false"]), [data-exact]';
    const hits: string[] = [];
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    for (let n = walker.nextNode(); n; n = walker.nextNode()) {
      if ((n.parentElement as HTMLElement | null)?.closest(SKIP)) continue;
      const t = n.textContent ?? '';
      if (/^\s*#{1,6}\s/m.test(t) || /\*\*[^*\n]+\*\*/.test(t)) hits.push(t.trim().slice(0, 120));
    }
    return hits;
  });
}

/** A made-up library picture whose prompt holds Markdown marks. */
const PROMPT = '**Neon** street #7 at night';
// Shape of one item in the list that GET /api/media/assets returns (a plain JSON array; see media_assets.py list_assets).
const asset = {
  id: 'a1b2c3d4e5f60718293a4b5c6d7e8f90', kind: 'image', origin: 'generated', mime: 'image/png', name: null,
  prompt: PROMPT, job: { id: 'j1', prompt: PROMPT, conversation_id: null }, created_at: 1_700_000_000,
  saved: true, width: 512, height: 512, duration: null, size: 1024
};

test.describe('Library keeps prompts exact', () => {
  test('a generated prompt with ** and # is shown exactly on its card and in its tooltip', async ({ as }) => {
    const page = await as('member');
    // Only the list request: image files and thumbnails live under /api/media/assets/<id>/...
    await page.route((url) => url.pathname === '/api/media/assets', (route) =>
      route.request().method() === 'GET' ? route.fulfill({ json: [asset] }) : route.fallback());
    const listed = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/media/assets' && r.request().method() === 'GET');
    await page.goto('/library');
    await appReady(page);
    expect((await listed).status(), 'library list request').toBe(200);
    await expect(page.getByRole('heading', { name: 'Library', exact: true })).toBeVisible();
    const card = page.locator('li.card p.pr').first();
    await expect(card).toHaveText(PROMPT);
    // the prompt is not turned into formatting
    await expect(card.locator('strong')).toHaveCount(0);
    // the original text is kept in the tooltip too
    await expect(card).toHaveAttribute('title', PROMPT);
  });
});

test.describe('Help lists', () => {
  test('help lists are real list items with no raw marks', async ({ as }) => {
    const page = await as('member');
    await page.goto('/help');
    await appReady(page);
    // Help's own content: the innermost div that holds its "Using chat" heading
    const help = page.locator('div', { has: page.getByRole('heading', { name: 'Using chat', exact: true }) }).last();
    const known = help.locator('li', { hasText: 'You can attach text and code files.' });
    await expect(known).toBeVisible();
    expect(await rawMarks(help)).toEqual([]);
  });
});
