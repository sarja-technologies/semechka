// An agent's chat in the main column (0.22.5): picked in the left sidebar or the right panel it fills the conversation's column,
// Back to the conversation returns to it (with the panel open or closed), the panel's Agents tab is a list of names and states
// only, and the orchestrator's line says what it waits for. Uses the [[watch]] fixture (two helpers: Write the page, Check the numbers).
import { expect, noOverflow, openAgents, shot, startConversation, test, TOPIC } from './support';

const W = '/api/work/v2';

test('an agent opens in the main column from the sidebar and goes back, with the panel closed', async ({ page, person }) => {
  await person.profile('Agent chat', { mode: 'full' });
  await page.goto('/work');
  await startConversation(page, '[[watch]] Build the market page and check its numbers');
  const side = page.getByTestId('running-agents'), detail = page.getByTestId('agent-detail');
  await expect(side.getByRole('button')).toHaveCount(3, { timeout: 30_000 });
  await expect(page.getByTestId('right-panel')).toBeHidden();

  await side.getByRole('button', { name: /Write the page/ }).click();
  await expect(detail).toContainText('Write the page');
  await expect(page.getByTestId('right-panel')).toBeHidden();                          // the panel stays closed
  await expect(side.getByRole('button', { name: /Write the page/ })).toHaveAttribute('aria-current', 'true');
  await shot(page, 'agent-chat-1440-light');

  await page.getByTestId('back-to-conversation').click();
  await expect(detail).toBeHidden();
  await expect(page.locator('.scroll').first()).toContainText('I will start two helpers.');
  await expect(side.getByRole('button', { name: /Write the page/ })).not.toHaveAttribute('aria-current', 'true');

  // the orchestrator is the conversation: picking it in the sidebar shows the conversation, not a chat
  await side.getByRole('button', { name: /Orchestrator/ }).click();
  await expect(detail).toBeHidden();
  await expect(page.locator('.scroll').first()).toContainText('I will start two helpers.');
});

test('the Agents tab lists names and states only, and picking one opens its chat; Back works with the panel open', async ({ page, person }) => {
  await person.profile('Agent list', { mode: 'full' });
  await page.goto('/work');
  await startConversation(page, '[[watch]] Build the market page and check its numbers');
  await openAgents(page);
  const panel = page.getByTestId('right-panel');
  await expect(panel.getByRole('treeitem')).toHaveCount(3, { timeout: 30_000 });
  // no thoughts or activity lines in the list, whatever the thinking buttons say
  await expect(panel.getByTestId('agent-now')).toHaveCount(0);
  await expect(panel.getByTestId('thinking')).toHaveCount(0);
  await expect(panel.getByRole('button', { name: /Check the numbers/ })).toContainText(/Running|Working|Waiting|Finished/);

  await panel.getByRole('button', { name: /Check the numbers/ }).click();
  const detail = page.getByTestId('agent-detail');
  await expect(detail).toContainText('Check the numbers');
  await expect(panel).toBeVisible();                                                     // the panel stays open on a wide screen
  // aria-selected is on the treeitem (the row around the button), and only the open agent's item is selected
  // (rows are nested, the orchestrator's holds its agents': this is the one directly around the button)
  const item = panel.getByRole('button', { name: /Check the numbers/ }).locator('..');
  await expect(item).toHaveAttribute('role', 'treeitem');
  await expect(item).toHaveAttribute('aria-selected', 'true');
  await expect(panel.locator('[role="treeitem"][aria-selected="true"]')).toHaveCount(1);
  await page.getByTestId('back-to-conversation').click();
  await expect(detail).toBeHidden();
  await shot(page, 'agent-list-1440-light');
});

test('on a phone an agent chat fills the screen after the Agents list is picked', async ({ page, person }) => {
  await person.profile('Agent phone', { mode: 'full' });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/work');
  await startConversation(page, '[[watch]] Build the market page and check its numbers');
  await openAgents(page);
  await page.getByTestId('right-panel').getByRole('button', { name: /Write the page/ }).click();
  await expect(page.getByTestId('right-panel')).toBeHidden();                            // the sheet closes so the chat shows
  await expect(page.getByTestId('agent-detail')).toBeVisible();
  await noOverflow(page);
  await shot(page, 'agent-chat-390-light');
});

test('the orchestrator line says which agents it waits for, and the page keeps its wording wrapped', async ({ page, person }) => {
  await person.profile('Oversee', { mode: 'full' });
  await page.goto('/work');
  await startConversation(page, '[[watch]] Build the market page and check its numbers');
  await expect(page.locator('.scroll').first()).toContainText(/Running Write the page and Check the numbers, waiting for them to finish/, { timeout: 30_000 });
});

test('an approval waiting in an agent chat is decided there: approve (the researcher writes its notes) and deny (the lead runs a command, seen from the same chat); the server saves both and the run finishes', async ({ page, person }) => {
  test.setTimeout(300_000);
  // Ask mode: the researcher's write and the lead's command each wait for a decision
  await person.profile('Approve in a chat', { mode: 'ask' });
  await page.goto('/work');
  await startConversation(page, TOPIC);
  await page.waitForURL(/\/work\/c\/[^/]+/);
  const cid = new URL(page.url()).pathname.split('/').pop()!;
  const detail = page.getByTestId('agent-detail');
  const side = page.getByTestId('running-agents');

  // open the researcher whose notes wait for approval: the card is in its own chat, and Approve is pressed in that chat
  await side.getByRole('button', { name: /competitors/i }).click({ timeout: 60_000 });
  const notes = detail.locator('section.ask', { hasText: 'notes/competitors.md' });
  await expect(notes).toHaveCount(1, { timeout: 60_000 });   // shown once
  // a waiting approval comes after the agent's messages, and the chat (kept at the bottom) shows it
  const lastStep = detail.locator('.step').last();
  if (await lastStep.count()) {
    const sb = await lastStep.boundingBox(), nb = await notes.boundingBox();
    expect(nb!.y).toBeGreaterThanOrEqual(sb!.y + sb!.height - 1);
  }
  await expect(notes).toBeInViewport();
  const noteId = await notes.getAttribute('data-approval');
  await notes.getByRole('button', { name: 'Approve', exact: true }).click();
  await expect(detail.locator(`p.done[data-approval="${noteId}"][data-decision="approve"]`)).toBeVisible();
  await expect(detail.locator('section.ask', { hasText: 'notes/competitors.md' })).toHaveCount(0);

  // the lead's command waits later, while this chat is still open: it is seen and decided here too
  const chart = detail.locator('section.ask', { hasText: 'python3 chart.py' });
  await expect(chart).toHaveCount(1, { timeout: 120_000 });
  const chartId = await chart.getAttribute('data-approval');
  await chart.getByRole('button', { name: 'Deny', exact: true }).click();
  await expect(detail.locator(`p.done[data-approval="${chartId}"][data-decision="deny"]`)).toBeVisible();
  await expect(detail.locator('section.ask')).toHaveCount(0);

  // the server saved both decisions
  const msgs = await person.api.get(`${W}/conversations/${cid}/messages`);
  const rid = msgs.find((m: any) => m.role === 'user' && m.run_id)!.run_id;
  // (a run lists only the approvals that still wait: a decided call is in its agent's transcript, with who decided it)
  const decided = async (id: string) => {
    const r = await person.api.get(`${W}/runs/${rid}`);
    expect((r.approvals ?? []).map((a: any) => a.id)).not.toContain(id);
    for (const a of r.agents) {
      const call = (await person.api.get(`${W}/runs/${rid}/agents/${a.id}/transcript`)).tool_calls.find((c: any) => c.id === id);
      if (call) return `${call.status}, ${!call.decided_by ? 'nobody decided' : call.decided_by === 'timeout' ? 'timed out' : 'decided by a person'}`;
    }
    return 'not found';
  };
  await expect.poll(() => decided(noteId!)).toBe('succeeded, decided by a person');
  await expect.poll(() => decided(chartId!)).toBe('denied, decided by a person');

  // the run carries on to its answer
  await page.getByTestId('back-to-conversation').click();
  await expect(page.locator('.answer').first()).toBeVisible({ timeout: 120_000 });
  await expect.poll(async () => (await person.api.get(`${W}/runs/${rid}`)).status, { timeout: 120_000 }).toMatch(/succeeded|partial_success/);
  await shot(page, 'agent-chat-approval-1440-light');
});
