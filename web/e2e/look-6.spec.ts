import { test, expect, appReady } from './support/fixtures';
import { setSetting } from './support/api';

// Look 6: Markdown outside Work (sign-in message, knowledge collection description, chat welcome, Chat's web sources)
// and the admin conversation viewer. Made-up text only. Shared settings are put back in `finally`.
// Written, not yet run in a browser. The header checks are in e2e_work2/look-6.spec.ts (they need Work's right sidebar).

test.describe('look 6: text outside Work', () => {
  test('the chat welcome text is shown as Markdown, with no raw symbols', async ({ as }) => {
    const before = await setSetting('brand.welcome_text', '**Made-up** welcome with `code` and a [link](https://example.com/x).');
    try {
      const page = await as('member');
      await page.goto('/chat');
      await appReady(page);
      const welcome = page.locator('.empty .muted').first();
      await expect(welcome.locator('strong', { hasText: 'Made-up' })).toBeVisible();
      await expect(welcome.locator('code', { hasText: 'code' })).toBeVisible();
      await expect(welcome.locator('a', { hasText: 'link' })).toBeVisible();
      const text = (await welcome.textContent()) ?? '';
      expect(text).not.toContain('**');
      expect(text).not.toContain('](');
    } finally {
      await setSetting('brand.welcome_text', before ?? '');
    }
  });

  test('the sign-in message is shown as Markdown', async ({ page }) => {
    const before = await setSetting('brand.signin_message', '**Made-up** sign-in note with `code`.');
    try {
      await page.goto('/login');
      const note = page.locator('.note');
      await expect(note.locator('strong', { hasText: 'Made-up' })).toBeVisible();
      await expect(note.locator('code', { hasText: 'code' })).toBeVisible();
      expect((await note.textContent()) ?? '').not.toContain('**');
    } finally {
      await setSetting('brand.signin_message', before ?? '');
    }
  });

  test('a knowledge collection description is shown as Markdown (made-up data in the real response shapes)', async ({ as }) => {
    const page = await as('member');
    // Knowledge is switched off on the test server, and the page then stops before it asks for anything. Only
    // ui.modes.knowledge is changed here, to the shape services.mode_state returns when a mode is on: { enabled, reason }.
    await page.route(/\/api\/me$/, async (route) => {
      if (route.request().method() !== 'GET') return route.fallback();
      const me = await (await page.request.get('/api/me')).json();
      me.ui.modes.knowledge = { enabled: true, reason: '' };
      await route.fulfill({ json: me });
    });
    // routers/knowledge.py info(): the page asks for it first. Made-up limits and text in that shape.
    await page.route('**/api/knowledge/info', (route) => {
      if (route.request().method() !== 'GET') return route.continue();
      return route.fulfill({ json: { search: 'keyword', search_note: 'Made-up search note.',
        limits: { collections: 10, documents: 50, document_kb: 1024, passages: 5000, passages_per_question: 6 },
        types: 'Text and Markdown.', teams: [] } });
    });
    // routers/knowledge.py _out(): every field the page reads or the API always sends.
    await page.route('**/api/knowledge/collections', (route) => {
      if (route.request().method() !== 'GET') return route.continue();
      return route.fulfill({ json: [{ id: 'look6-c1', name: 'Made-up collection',
        description: '**Made-up** notes with `code` and a [link](https://example.com).',
        scope: 'personal', team_id: null, team: null, mine: true, can_write: false,
        documents: 0, passages: 0, updated_at: '2026-11-30T10:00:00+00:00' }] });
    });
    await page.route('**/api/knowledge/collections/look6-c1/documents', (route) => {
      if (route.request().method() !== 'GET') return route.continue();
      return route.fulfill({ json: [] });
    });
    const listed = page.waitForRequest((r) => r.method() === 'GET' && new URL(r.url()).pathname === '/api/knowledge/collections');
    await page.goto('/knowledge');
    await listed;
    await appReady(page);
    await expect(page.getByText('Made-up collection').first()).toBeVisible();
    const desc = page.locator('.muted', { has: page.locator('strong', { hasText: 'Made-up' }) }).first();
    await expect(desc.locator('strong', { hasText: 'Made-up' })).toBeVisible();
    await expect(desc.locator('code', { hasText: 'code' })).toBeVisible();
    await expect(desc.locator('a', { hasText: 'link' })).toHaveAttribute('href', 'https://example.com');
    expect((await desc.textContent()) ?? '').not.toContain('**');
  });

  test('the admin conversation viewer shows the model answer as Markdown and typed HTML as text', async () => {
    // Needs the admin reason dialog and the explorer's response shape, which this file does not mock yet.
    test.fixme(true, 'not mocked yet: the admin reason dialog and the explorer response shape in lib/admin/client.ts');
  });

  test('Chat web sources show a made-up page title without a stray paragraph sign', async () => {
    // Web sources come from a reply that cites [n] markers, and the thread shape is not mocked yet. Title cleaning is covered by mdfix.test.ts.
    test.fixme(true, 'not mocked yet: needs a made-up thread with cited web sources (Message.svelte, Sources kind "web")');
  });

  test('a saved image prompt with ** and # stays exactly as typed', async () => {
    // Prompts are shown only on pages owned by agent 11 (Images, Videos, Library, Video Studio). None of the pages in this file show one.
    test.fixme(true, 'prompts are shown on pages checked by agent 11, not in this file');
  });
});
