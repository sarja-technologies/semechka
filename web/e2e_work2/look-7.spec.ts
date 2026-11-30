// Agent and status colours (agent 7). Each status is a word, a shape and a tone (work2/status.ts): blue = working, amber = the
// person or partly done or blocked, green = done, red = failed only, neutral = the rest. Checked in the two sidebars and in the
// chat's activity, in light and dark mode. The run is mocked (page.route) so every status is exact; the conversation is real.
// The way in is the real one: the "N agents" button in the run's block opens the right panel's agent list (RunBlock.svelte,
// support.ts openAgents); the left sidebar lists the active runs from GET /runs?active=1 (RunningAgents.svelte, mocked here).
// Not run yet: real backend (playwright.work2-real.config.ts). Contrast numbers: see the report.
import { expect, openAgents, openConversation, shot, test, TOPIC } from './support';

const RUN = 'wr_look7';
const STATES: [string, string, string][] = [   // [status, word, tone]
  ['running', 'Running', 'run'], ['planning', 'Planning', 'run'], ['wrapping_up', 'Finishing', 'run'], ['approved', 'Approved', 'run'],
  ['waiting_approval', 'Needs approval', 'warn'], ['waiting_input', 'Waiting for you', 'warn'], ['planned', 'Plan ready', 'warn'],
  ['partial_success', 'Partly done', 'warn'], ['blocked', 'Blocked', 'warn'], ['succeeded', 'Done', 'ok'], ['failed', 'Failed', 'bad'],
  ['queued', 'Queued', 'idle'], ['waiting_children', 'Waiting for its agents', 'idle'], ['paused', 'Paused', 'idle'],
  ['cancelling', 'Stopping', 'idle'], ['cancelled', 'Stopped', 'idle'], ['denied', 'Denied', 'idle']
];
const TOKEN: Record<string, string> = { run: '--info', warn: '--warn', ok: '--success', bad: '--danger', idle: '--fg-muted' };

test('each status shows its word, its own shape and its tone in both sidebars and the chat, in light and dark', async ({ page, person }) => {
  const p = await person.profile('Look check');
  const conv = await person.conversation(p.id, 'Look check');
  const lead = { id: 'wag_lead', parent_agent_id: null, role: 'lead', title: '', status: 'running', items: [] };
  const kids = STATES.map(([status], i) => ({ id: `wag_${i}`, parent_agent_id: 'wag_lead', role: 'research', title: `Topic ${i + 1}`, status }));
  const answer = '# Market summary\n\nThe **heat pump** market grew. See `data/exports/final.csv`.';
  await page.route(new RegExp(`/api/work/v2/conversations/${conv.id}/messages`), (route) => route.fulfill({ json: [
    { id: 'msg_u', role: 'user', content: 'Size up the market', run_id: RUN, citations: [], attachments: [], created_at: 1 },
    { id: 'msg_a', role: 'assistant', content: answer, run_id: RUN, citations: [], attachments: [], created_at: 2 }
  ] }));
  await page.route(new RegExp(`/api/work/v2/runs/${RUN}$`), (route) => route.fulfill({ json: {
    id: RUN, conversation_id: conv.id, profile_id: p.id, status: 'partial_success', agents: [lead, ...kids], tasks: [], approvals: [],
    pending_approvals: 0, created_at: 1, started_at: 1, finished_at: 2, title: 'Look check'
  } }));
  // the left sidebar's active list: the same run, still working
  await page.route(/\/api\/work\/v2\/runs\?active=1/, (route) => route.fulfill({ json: [
    { id: RUN, conversation_id: conv.id, profile_id: p.id, status: 'running', title: 'Look check', agents: [lead, ...kids] }
  ] }));

  // the colour of a status's text is the token for its tone (neutral is the muted token)
  const tokenColour = (tok: string) => page.evaluate((t) => {
    const probe = document.createElement('span');
    probe.style.color = getComputedStyle(document.documentElement).getPropertyValue(t).trim();
    document.body.append(probe);
    const c = getComputedStyle(probe).color;
    probe.remove();
    return c;
  }, tok);

  for (const scheme of ['light', 'dark'] as const) {
    await page.emulateMedia({ colorScheme: scheme });
    await openConversation(page, conv.id);
    await openAgents(page);   // RunBlock's "N agents" button: the right panel shows the agent list
    const right = page.getByTestId('right-panel');
    const left = page.getByTestId('running-agents');

    // the word, tone and colour of every status, in the right panel and in the left sidebar
    for (const [i, [status, word, tone]] of STATES.entries()) {
      for (const where of [right.locator(`[data-agent="wag_${i}"] [data-status]`), left.locator(`[data-running="wag_${i}"] [data-status]`)]) {
        await expect(where, `${status} ${scheme}`).toHaveAttribute('data-tone', tone);
        await expect(where).toContainText(word);
        expect(await where.evaluate((el) => getComputedStyle(el).color), `colour of ${status} in ${scheme}`).toBe(await tokenColour(TOKEN[tone]));
      }
    }

    // each word has its own shape: the CSS shape or the icon's path, all different (bare hides the word, not the shape)
    const shapes = await right.locator('[data-status]').evaluateAll((els) => els.map((el) => {
      const path = el.querySelector('svg path')?.getAttribute('d');
      const css = el.querySelector('.dot, .ring, .half')?.className;
      return `${el.getAttribute('data-status')}|${path ?? css ?? 'none'}`;
    }));
    // the same status may repeat (the orchestrator and Topic 1 are both running); two DIFFERENT statuses sharing a shape fail
    const byShape = new Map<string, Set<string>>();
    for (const s of shapes) { const [st, sh] = s.split('|'); byShape.set(sh, (byShape.get(sh) ?? new Set()).add(st)); }
    expect([...byShape.entries()].filter(([, sts]) => sts.size > 1), 'different statuses sharing a shape').toEqual([]);
    expect(shapes.every((s) => !s.endsWith('|none')), 'a status with no shape').toBe(true);

    // the open row: picking an agent in the right panel highlights it there and in the left sidebar, with a bolder name
    const row = right.locator('[data-agent="wag_2"]');
    const other = right.locator('[data-agent="wag_3"]');
    await row.click();
    await expect(row).toHaveClass(/\bon\b/);
    await expect(other).not.toHaveClass(/\bon\b/);
    const openBg = await row.evaluate((el) => getComputedStyle(el).backgroundColor);
    expect(openBg).not.toBe(await other.evaluate((el) => getComputedStyle(el).backgroundColor));
    expect(await row.locator('.name').evaluate((el) => getComputedStyle(el).fontWeight)).toBe('600');
    // hovering the open row keeps its highlight
    await row.hover();
    expect(await row.evaluate((el) => getComputedStyle(el).backgroundColor)).toBe(openBg);
    await expect(left.locator('[data-running="wag_2"]')).toHaveClass(/\bon\b/);
    expect(await left.locator('[data-running="wag_2"] .who').evaluate((el) => getComputedStyle(el).fontWeight)).toBe('600');
    await expect(left.locator('[data-running="wag_3"]')).not.toHaveClass(/\bon\b/);
  }

  // the answer's Markdown is formatted: no raw marks in the page's answer (an agent's chat is still open over it)
  await page.getByTestId('back-to-conversation').click();
  const text = await page.locator('.answer').first().innerText();
  expect(text).not.toMatch(/^#\s/m);
  expect(text).not.toContain('**');
  await expect(page.locator('.answer h1').first()).toContainText('Market summary');
});

// ---- opened tool rows: what agents write for people is formatted, and no internal ID or key shows -------------------------------
type Pg = import('@playwright/test').Page;
type Rt = import('@playwright/test').Route;
const flat = (list: any[]): any[] => list.flatMap((a) => [a, ...flat(a.children ?? [])]);
/** Every agent ID of a finished run, from the API (the list is nested). */
async function internals(person: any, rid: string) {
  const run = await person.api.get(`/api/work/v2/runs/${rid}`);
  const ids: string[] = flat(run.agents ?? []).map((a: any) => a.id).filter(Boolean);
  expect(ids.length, 'the run has an orchestrator and helpers').toBeGreaterThan(2);
  expect(ids.every((i) => /^wa_[0-9a-f]{20}$/.test(i)), 'the IDs have the format the rows look for').toBe(true);
  return ids;
}
/** Open the finished run, then the group of actions and the row of the first call of `tool`. */
async function openTool(page: Pg, tool: string) {
  const act = page.getByTestId('activity').first();
  if ((await act.getAttribute('aria-expanded')) !== 'true') await act.click();
  const group = page.locator(`[data-testid="actions"]:has([data-tool="${tool}"])`).first();
  const head = group.getByRole('button').first();
  if ((await head.getAttribute('aria-expanded')) !== 'true') await head.click();
  const row = group.locator(`.tr[data-tool="${tool}"]`).first();
  await row.locator('button.line').click();
  await expect(row.locator('.body')).toBeVisible();
  return row;
}
/** Change the run's events on their way to the page. `fn` changes an event in place. */
async function editRunEvents(route: Rt, fn: (ev: any) => void) {
  const res = await route.fetch();
  const blocks = (await res.text()).split('\n\n').map((block) => {
    const lines = block.split('\n');
    const i = lines.findIndex((l) => l.startsWith('data: '));
    if (i < 0) return block;
    const ev = JSON.parse(lines[i].slice(6)), was = JSON.stringify(ev);
    fn(ev);
    if (JSON.stringify(ev) !== was) lines[i] = `data: ${JSON.stringify(ev)}`;
    return lines.join('\n');
  });
  await route.fulfill({ response: res, body: blocks.join('\n\n') });
}

for (const width of [1440, 390]) {
  test(`opened rows at ${width}: each helper's result is a heading, a status and formatted text, with no ### or internal IDs`, async ({ page, person }) => {
    const prof = await person.profile('Look tool rows', { mode: 'full' });
    const r = await person.finishedRun({ pid: prof.id, text: '[[watch]] Build the market page and check its numbers' });
    const ids = await internals(person, r.rid);
    // the scripted helpers answer in plain sentences: only the first one's text is changed, in the server's real answer
    const body = ['## Found', '', '**Strong** growth in `__init__.py`.', '', '```py', '# not a heading', 'f(**kwargs)', '```'].join('\n');
    let results = 0, briefs = 0;
    await page.route('**/api/work/v2/tool_calls/*/result', async (route) => {
      const res = await route.fetch(), j = await res.json();
      for (const k of ['output', 'content']) {
        if (typeof j[k] !== 'string' || !/^### .* \(task /.test(j[k])) continue;
        const next = j[k].replace(/^(### [^\n]*\n)[^\n]*/, (_m: string, head: string) => head + body);
        if (next !== j[k]) { j[k] = next; results++; }
      }
      await route.fulfill({ response: res, json: j });
    });
    await page.route(new RegExp(`/api/work/v2/runs/${r.rid}/events`), (route) => editRunEvents(route, (ev) => {
      for (const a of [ev.args, ev.call?.args]) if (a && typeof a.brief === 'string' && a.title === 'Write the page') { a.brief = '## Your job\n\nWrite the **page**.'; briefs++; }
    }));
    await page.setViewportSize({ width, height: 900 });
    await openConversation(page, r.cid);

    const wait = await openTool(page, 'wait_for');
    const opened = wait.locator('.body');
    await expect(opened.getByRole('heading', { level: 4, name: 'Write the page', exact: true })).toBeVisible();
    await expect(opened.getByRole('heading', { level: 4, name: 'Check the numbers', exact: true })).toBeVisible();
    await expect(opened.locator('.part [data-status="succeeded"]')).toHaveCount(2);
    expect(results, 'the changed result was sent').toBeGreaterThan(0);
    await expect(opened.getByRole('heading', { name: 'Found', exact: true })).toBeVisible();
    await expect(opened.locator('strong', { hasText: 'Strong' })).toBeVisible();
    await expect(opened.locator('code', { hasText: '__init__.py' })).toBeVisible();
    expect((await opened.locator('pre code').textContent())!.replace(/\n$/, '')).toBe('# not a heading\nf(**kwargs)');
    await expect(opened.locator('pre.term')).toHaveCount(0);

    const spawn = await openTool(page, 'spawn_agent');
    expect(briefs, 'the changed brief was sent').toBeGreaterThan(0);
    await expect(spawn.locator('dl.args').getByRole('heading', { name: 'Your job', exact: true })).toBeVisible();
    await expect(spawn.locator('dl.args strong', { hasText: 'page' })).toBeVisible();
    await expect(spawn.locator('.body')).toContainText('It starts as soon as a slot is free.');
    await expect(spawn.locator('pre.term')).toHaveCount(0);

    for (const row of [wait, spawn]) {
      const text = await row.innerText();
      expect(text).not.toMatch(/###|\(task |\(agent |wa_[0-9a-f]{6}/);
      for (const id of ids) expect(text, 'no internal ID').not.toContain(id);
      await expect(row.locator('dl.args dt', { hasText: /^(key|ids|agent_id|depends_on)$/ })).toHaveCount(0);
      expect(await row.evaluate((el) => el.scrollWidth - el.clientWidth), 'nothing sticks out of the row').toBeLessThanOrEqual(1);
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);
    await wait.scrollIntoViewIfNeeded();
    await shot(page, `look7-opened-rows-${width}-light`);
    await page.emulateMedia({ colorScheme: 'dark' });
    await shot(page, `look7-opened-rows-${width}-dark`);
  });
}

test('an opened command keeps its exact output, marks and all', async ({ page, person }) => {
  const prof = await person.profile('Look command', { mode: 'full' });
  const r = await person.finishedRun({ pid: prof.id, text: TOPIC });
  const exact = `### Not a part (task x, agent wa_${'0'.repeat(20)}, succeeded)\n# total **42** f(**kwargs)`;
  let sent = 0;
  // live output is never saved, so the row of a finished command loads it from here when it opens
  await page.route('**/api/work/v2/tool_calls/*/result', async (route) => {
    const res = await route.fetch(), j = await res.json();
    for (const k of ['output', 'content']) if (typeof j[k] === 'string' && j[k]) { j[k] = exact; sent++; }
    await route.fulfill({ response: res, json: j });
  });
  await openConversation(page, r.cid);
  const row = await openTool(page, 'run_command');
  await expect(row.locator('pre.term')).toBeVisible();
  await expect.poll(() => sent, { message: 'the changed output was sent' }).toBeGreaterThan(0);
  await expect(row.locator('pre.term')).toContainText('total **42**');
  expect(await row.locator('pre.term').textContent(), 'exactly what the command printed').toBe(exact);
  await expect(row.locator('.md, .part')).toHaveCount(0);
});
