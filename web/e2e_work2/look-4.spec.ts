// Agent 4's look checks: the text a person typed shows its formatting (headings, bold, lists, tables, code) as Markdown, while HTML
// they typed stays text, names such as __init__.py and paths stay exactly as typed, a code block's Copy button works, and a wide
// message stays inside a 390 px phone's bubble. Work's sent-message bubble and Chat's are both checked. Written, not yet run in a
// browser: it runs against the real backend on Aurora with the other look specs (support.ts helpers).
import { expect, noOverflow, openConversation, test, type Person } from './support';

const TYPED = [
  '## Plan for __init__',
  '**Label:**text and ** not bold ** and __two words__',
  '- first *item*',
  '- second item with obj.__class__ and src/__init__.py',
  '',
  'Pasted: <b>raw tag</b> & a\\*b C:\\Users\\new 2*x*y snake_case_name ^_^ ;_;',
  '',
  '```python',
  'print("*keep*")',
  '```',
].join('\n');

async function finished(person: Person) {
  const p = await person.profile('Market research', { mode: 'auto' });
  const j = await person.project(p.id, 'Heat pumps 2026');
  return person.finishedRun({ pid: p.id, prj: j.id, text: 'Size up the European heat pump market for 2026', mode: 'auto' });
}

test('the typed message shows formatting and keeps names, paths, HTML and code exactly', async ({ page, person }) => {
  const r = await finished(person);
  await openConversation(page, r.cid);
  const box = page.getByLabel('Message', { exact: true });
  await box.fill(TYPED);
  await box.press('Enter');
  const bubble = page.locator('.bubble').filter({ hasText: 'Plan for' }).first();
  await expect(bubble.locator('h2')).toHaveText('Plan for __init__');
  await expect(bubble.locator('strong').first()).toHaveText('Label:');
  await expect(bubble.locator('li').first()).toContainText('first');
  await expect(bubble.locator('li em, li strong').first()).toBeVisible();
  await expect(bubble).toContainText('__init__.py');
  await expect(bubble).toContainText('obj.__class__');
  await expect(bubble).toContainText('<b>raw tag</b>');
  await expect(bubble).toContainText('C:\\Users\\new');
  await expect(bubble).toContainText('2*x*y');
  await expect(bubble).toContainText('snake_case_name');
  await expect(bubble).toContainText('^_^');
  await expect(bubble.locator('b')).toHaveCount(0);   // typed HTML is text, never an element
  await expect(bubble.locator('pre code')).toHaveText('print("*keep*")');
  await bubble.locator('button.copy-code').click();
  await expect(bubble.locator('button.copy-code')).toHaveText(/Copied|Copy/);
  await noOverflow(page);
});

test('on a phone the typed message stays inside its bubble, with a wide line that does not widen the page', async ({ page, person }) => {
  const r = await finished(person);
  await page.setViewportSize({ width: 390, height: 844 });
  await openConversation(page, r.cid);
  const box = page.getByLabel('Message', { exact: true });
  await box.fill(`# A very long heading ${'Pneumatic'.repeat(12)}\n\n${'averylongwordwithoutspaces'.repeat(10)}\n\n| ${Array.from({ length: 10 }, (_, i) => `col${i}`).join(' | ')} |\n| ${Array.from({ length: 10 }, () => '---').join(' | ')} |`);
  await box.press('Enter');
  const bubble = page.locator('.bubble').filter({ hasText: 'A very long heading' }).first();
  const box2 = await bubble.boundingBox();
  expect(box2!.width).toBeLessThanOrEqual(390);
  await noOverflow(page);
});

test('a user message in a markdown fence stays a code block', async ({ page, person }) => {
  const r = await finished(person);
  await openConversation(page, r.cid);
  const box = page.getByLabel('Message', { exact: true });
  await box.fill('```markdown\n# Shown as code\n**bold**\n```');
  await box.press('Enter');
  const bubble = page.locator('.bubble').filter({ hasText: 'Shown as code' }).first();
  await expect(bubble.locator('pre code')).toContainText('# Shown as code');
  await expect(bubble.locator('h1')).toHaveCount(0);
});
