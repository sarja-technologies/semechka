// Development and test double of Semechka Work's browser API (/api/work/v2, docs/work2/PLAN.md section 5.1). It is NOT the
// product: canned profiles, projects and conversations, and a scripted run (a lead, three researchers working in parallel,
// two approvals, sources, a browser session, a command with streamed output, two artifacts and a final answer with
// citations), streamed over SSE with real ids so resume (since= / Last-Event-ID) is exercised. Never deployed; no dependencies.
//
//   node dev/work2-mock/server.mjs [--port 8793] [--static build]
//
// It serves the built web app (vite build) from --static with the SPA fallback and answers just enough of /api/public and
// /api/me for the shell to render. Unsafe methods must carry the CSRF header from /api/me (as the real server requires).
// Test hooks: POST /__mock/reset {empty?, speed?, maxMode?} resets every record; GET /__mock/log lists the mutating calls.
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import { fileURLToPath } from 'node:url';

const arg = (k, d) => { const i = process.argv.indexOf(k); return i > 0 ? process.argv[i + 1] : d; };
const PORT = Number(arg('--port', process.env.MOCK_PORT || 8793));
const STATIC = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..', arg('--static', 'build'));
const CSRF = 'mock-csrf-work2';
const now = () => Date.now() / 1000;
const rid = (p) => `${p}_${Math.random().toString(36).slice(2, 10)}`;

// ---- tiny PNG encoder (browser screenshots) ------------------------------------------------------------------------------
const crcT = new Uint32Array(256).map((_, n) => { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xedb88320 ^ (c >>> 1) : c >>> 1; return c >>> 0; });
const crc = (b) => { let c = 0xffffffff; for (const x of b) c = crcT[(c ^ x) & 255] ^ (c >>> 8); return (c ^ 0xffffffff) >>> 0; };
const chunk = (t, d) => { const l = Buffer.alloc(4); l.writeUInt32BE(d.length); const td = Buffer.concat([Buffer.from(t), d]); const c = Buffer.alloc(4); c.writeUInt32BE(crc(td)); return Buffer.concat([l, td, c]); };
function png(w, h, px) {
  const raw = Buffer.alloc((w * 3 + 1) * h);
  for (let y = 0; y < h; y++) { raw[y * (w * 3 + 1)] = 0; for (let x = 0; x < w; x++) { const [r, g, b] = px(x, y); const o = y * (w * 3 + 1) + 1 + x * 3; raw[o] = r; raw[o + 1] = g; raw[o + 2] = b; } }
  const ih = Buffer.alloc(13); ih.writeUInt32BE(w, 0); ih.writeUInt32BE(h, 4); ih[8] = 8; ih[9] = 2;
  return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk('IHDR', ih), chunk('IDAT', zlib.deflateSync(raw)), chunk('IEND', Buffer.alloc(0))]);
}
// a schematic web page: header bar, a title line, text lines and an image block (what a headless browser capture looks like at a glance)
const pagePng = (seed) => png(640, 400, (x, y) => {
  if (y < 44) return x > 24 && x < 120 && y > 16 && y < 28 ? [40, 70, 90] : [236, 239, 241];
  if (y > 70 && y < 86 && x > 40 && x < 380 + seed * 20) return [50, 50, 50];
  if (y > 110 && y < 330 && x > 420 && x < 600) return [190 - seed * 10, 205, 215];
  for (let i = 0; i < 9; i++) { const ty = 110 + i * 24; if (y > ty && y < ty + 8 && x > 40 && x < 360 - ((i * 37 + seed * 11) % 90)) return [150, 150, 150]; }
  return [255, 255, 255];
});

// ---- records -------------------------------------------------------------------------------------------------------------
let S; // the whole state, rebuilt by reset()
let speed = Number(process.env.MOCK_SPEED || 1);
const log = [];

const MODELS = [
  { id: 'gpt-oss-120b', label: 'gpt-oss-120b', family: 'OpenAI gpt-oss', backend: 'llama.cpp', state: 'loaded', context: 131072, tools: 'native', structured: true, reasoning: true, vision: false, streaming: true, parallel: 4, memory_gib: 63, work_ready: true, limitations: [], evidence: { probe: 'mock' } },
  { id: 'qwen3-30b-a3b-instruct-2507', label: 'Qwen3 30B A3B Instruct', family: 'Qwen3', backend: 'llama.cpp', state: 'loaded', context: 65536, tools: 'native', structured: true, reasoning: false, vision: false, streaming: true, parallel: 8, memory_gib: 19, work_ready: true, limitations: [], evidence: { probe: 'mock' } },
  { id: 'qwen3-vl-32b-instruct', label: 'Qwen3-VL 32B Instruct', family: 'Qwen3-VL', backend: 'llama.cpp', state: 'unloaded', context: 32768, tools: 'json', structured: true, reasoning: false, vision: true, streaming: true, parallel: 2, memory_gib: 21, work_ready: true, limitations: ['Calls tools through JSON, not natively', 'Not loaded: the first request waits for it to load'], evidence: { probe: 'mock' } },
  { id: 'gemma-3-27b-it', label: 'Gemma 3 27B', family: 'Gemma 3', backend: 'llama.cpp', state: 'unavailable', context: 8192, tools: 'none', structured: false, reasoning: false, vision: true, streaming: true, parallel: 1, memory_gib: null, work_ready: false, limitations: ['No tool calling', 'Context too short for agent work'], evidence: {} }
];

function reset(o = {}) {
  for (const r of S?.runs?.values() ?? []) { r.dead = true; for (const s of r.subs) try { s.res.end(); } catch { /* closed */ } }
  if (o.speed) speed = Number(o.speed);
  const t = now();
  S = { profiles: [], projects: [], convs: [], messages: new Map(), runs: new Map(), events: 0, knowledge: [], memories: [], decisions: [], findings: [], artifacts: [], sources: [], ws: new Map(), execs: new Map(), browser: new Map(), toolResults: new Map(), maxMode: o.maxMode || 'full' };
  if (o.empty) return;
  const pf = { id: 'wp_northwind', name: 'Northwind research', description: 'Market and policy research for Northwind Energy', identity: 'Research desk of Northwind Energy, a Nordic installer of heat pumps.', instructions: 'Answer in plain English. Cite every claim. Prefer primary sources: agencies, statutes, statistics offices.', background: 'Northwind sells air-to-water heat pumps in Finland, Sweden and Norway.', model_prefs: { orchestrator: 'gpt-oss-120b', research: 'qwen3-30b-a3b-instruct-2507' }, research_prefs: { depth: 'standard', max_sources: 20, academic: false, languages: ['en', 'fi', 'sv'] }, exec_prefs: { network: 'egress', mem_mb: 2048, cpus: 2, browser: true }, permission_mode: 'auto', created_at: t - 86400 * 9, updated_at: t - 3600 };
  const pf2 = { id: 'wp_personal', name: 'Personal', description: '', model_prefs: {}, permission_mode: 'ask', created_at: t - 86400 * 20, updated_at: t - 86400 };
  S.profiles.push(pf, pf2);
  const pj = { id: 'wpj_heat', profile_id: pf.id, name: 'Heat pump market 2026', brief: 'Where subsidies, prices and installer capacity make air-to-water heat pumps easiest to sell in 2026.', objectives: 'A ranked list of the three Nordic markets with the evidence behind each.', instructions: 'Use 2025 and 2026 figures only.', permission_mode: null, model_prefs: null, status: 'active', created_at: t - 86400 * 6, updated_at: t - 7200 };
  const pj2 = { id: 'wpj_install', profile_id: pf.id, name: 'Installer onboarding', brief: 'Training material for new installers.', status: 'active', created_at: t - 86400 * 3, updated_at: t - 86400 };
  S.projects.push(pj, pj2);
  // a finished conversation with a full run, for review and screenshots
  const c1 = conv(pf.id, pj.id, 'Compare heat pump subsidies in the Nordics', t - 5400);
  const c2 = conv(pf.id, null, 'Clean up the installer price list', t - 86400 * 2);
  conv(pf.id, pj.id, 'Installer capacity in Norway', t - 86400 * 4);
  conv(pf2.id, null, 'Plan a weekend in Turku', t - 86400 * 5);
  ws('p:' + pj.id, { 'README.md': '# Heat pump market 2026\n\nShared workspace of the project.\n', 'data/subsidies.csv': 'country,programme,max_eur\nFinland,Household deduction,3500\nSweden,ROT deduction,5000\nNorway,Enova support,1900\n', 'notes/sources.md': '- Vero.fi household deduction\n- Skatteverket ROT\n- Enova\n', 'chart.py': 'import csv\nrows = list(csv.DictReader(open("data/subsidies.csv")))\nprint(len(rows), "rows")\n' });
  ws('c:' + c2.id, { 'uploads/prices.csv': 'sku,price\nAW-8,6490\nAW-12,7890\n', 'clean.py': 'print("cleaned")\n' });
  const r1 = finishedRun(c1, 'What are the 2026 subsidies for air-to-water heat pumps in Finland, Sweden and Norway, and which market is easiest to sell into?');
  S.convs.find((c) => c.id === c1.id).last_run_id = r1.id;
  const r2 = finishedCoderRun(c2, 'Clean up uploads/prices.csv: remove duplicates and add VAT-inclusive prices.');
  S.convs.find((c) => c.id === c2.id).last_run_id = r2.id;

  S.knowledge.push(
    { id: 'wpk_1', owner: 'profile:' + pf.id, kind: 'file', title: 'Northwind product sheet 2026.pdf', filename: 'Northwind product sheet 2026.pdf', mime: 'application/pdf', size: 482113, status: 'indexed', text_chars: 18420, created_at: t - 86400 * 8 },
    { id: 'wpk_2', owner: 'profile:' + pf.id, kind: 'note', title: 'Brand voice', status: 'indexed', text_chars: 640, created_at: t - 86400 * 7 },
    { id: 'wpk_3', owner: 'project:' + pj.id, kind: 'file', title: 'Installer survey Q3.xlsx', filename: 'Installer survey Q3.xlsx', size: 93211, status: 'indexed', created_at: t - 86400 * 5 },
    { id: 'wpk_4', owner: 'project:' + pj.id, kind: 'file', title: 'Competitor price scan.csv', filename: 'Competitor price scan.csv', size: 12004, status: 'failed', error: 'The file has no header row.', created_at: t - 86400 * 2 }
  );
  S.memories.push(
    { id: 'wpm_1', profile_id: pf.id, project_id: null, scope: 'profile', kind: 'preference', text: 'Give prices in euros, VAT included, unless asked otherwise.', status: 'active', provenance: { by: 'user' }, created_at: t - 86400 * 6 },
    { id: 'wpm_2', profile_id: pf.id, project_id: null, scope: 'profile', kind: 'fact', text: 'Northwind does not install ground-source heat pumps.', status: 'active', provenance: { by: 'agent', conversation_id: c1.id }, created_at: t - 86400 * 3 },
    { id: 'wpm_3', profile_id: pf.id, project_id: null, scope: 'profile', kind: 'lesson', text: 'Skatteverket publishes ROT limits per person, not per household: check both.', status: 'proposed', provenance: { by: 'agent', run_id: r1.id, conversation_id: c1.id }, created_at: t - 4000 },
    { id: 'wpm_4', profile_id: pf.id, project_id: null, scope: 'profile', kind: 'preference', text: 'Prefers tables over long paragraphs for comparisons.', status: 'proposed', provenance: { by: 'agent', run_id: r1.id, conversation_id: c1.id }, created_at: t - 3900 },
    { id: 'wpm_5', profile_id: pf.id, project_id: pj.id, scope: 'project', kind: 'context', text: 'Norway figures are in NOK in the sources; convert at the Norges Bank rate of the publication date.', status: 'proposed', provenance: { by: 'agent', run_id: r1.id }, created_at: t - 3800 }
  );
  S.decisions.push(
    { id: 'wpd_1', project_id: pj.id, title: 'Markets in scope', decision: 'Finland, Sweden and Norway only; Denmark later.', rationale: 'Installer network exists only in these three.', status: 'active', created_at: t - 86400 * 5 },
    { id: 'wpd_2', project_id: pj.id, title: 'Currency', decision: 'Report all amounts in EUR.', status: 'proposed', created_at: t - 86400 }
  );
}

function conv(pid, prj, title, at) {
  const c = { id: rid('wc'), profile_id: pid, project_id: prj, title, permission_mode: null, model_overrides: null, last_run_id: null, archived: false, created_at: at, updated_at: at, last_active_at: at };
  S.convs.push(c); S.messages.set(c.id, []); return c;
}
function ws(key, files) {
  const m = S.ws.get(key) ?? new Map(); S.ws.set(key, m);
  for (const [p, c] of Object.entries(files)) m.set(p, { data: Buffer.isBuffer(c) ? c : Buffer.from(c), mime: mimeOf(p), mtime: now() - 3600 });
  return m;
}
const mimeOf = (p) => ({ md: 'text/markdown', csv: 'text/csv', py: 'text/x-python', json: 'application/json', html: 'text/html', png: 'image/png', txt: 'text/plain', pdf: 'application/pdf' })[p.split('.').pop()] ?? 'application/octet-stream';
const wsOf = (o) => S.ws.get(o) ?? ws(o, {});

// ---- runs and their events -----------------------------------------------------------------------------------------------
function newRun(c, mode) {
  const r = { id: rid('wr'), conversation_id: c.id, profile_id: c.profile_id, project_id: c.project_id, title: c.title, mode, status: 'planning', plan_version: 0, tasks: [], agents: [], events: [], subs: new Set(),
    used_tokens_in: 0, used_tokens_out: 0, used_tool_calls: 0, used_agents: 0, created_at: now(), started_at: now(), finished_at: null, paused: false, cancelled: false, waits: new Map() };
  S.runs.set(r.id, r); return r;
}
function emit(r, type, body = {}) {
  const e = { id: ++S.events, type, run_id: r.id, ts: now(), agent_id: null, task_id: null, ...body };
  r.events.push(e); fold(r, e);
  for (const s of r.subs) send(s.res, e);
  if (type === 'run_status' && ['succeeded', 'partial_success', 'failed', 'cancelled'].includes(e.status)) setTimeout(() => { for (const s of r.subs) try { s.res.end(); } catch { /* closed */ } r.subs.clear(); }, 300);
  return e;
}
function delta(r, agent_id, kind, text) {
  for (const s of r.subs) if (s.focus.has(agent_id)) send(s.res, { type: 'delta', run_id: r.id, agent_id, kind, text }, false);
}
const send = (res, e, durable = true) => { try { res.write(`${durable ? `id: ${e.id}\n` : ''}event: ${e.type}\ndata: ${JSON.stringify(e)}\n\n`); } catch { /* closed */ } };
function fold(r, e) {
  if (e.type === 'run_status') { r.status = e.status; if (e.finished_at) r.finished_at = e.finished_at; if (e.error) r.error = e.error; }
  if (e.type === 'plan_updated') { r.tasks = e.tasks.map((x) => ({ ...x })); r.plan_version = e.version; }
  if (e.type === 'task_status') { const t = r.tasks.find((x) => x.id === e.task_id); if (t) Object.assign(t, { status: e.status }); }
  if (e.type === 'agent_started') { r.agents.push({ id: e.agent_id, run_id: r.id, parent_agent_id: e.parent_agent_id ?? null, depth: e.depth ?? 0, role: e.role, title: e.title, model_id: e.model_id, model_label: e.model_label, status: 'running', task_id: e.task_id, started_at: e.ts, used_tokens_in: 0, used_tokens_out: 0, used_tool_calls: 0 }); r.used_agents = r.agents.length; }
  if (e.type === 'agent_status' || e.type === 'agent_finished') { const a = r.agents.find((x) => x.id === e.agent_id); if (a) { Object.assign(a, { status: e.status ?? a.status }); if (e.result_summary) a.result_summary = e.result_summary; if (e.type === 'agent_finished') { a.finished_at = e.ts; a.used_wall_ms = Math.round((e.ts - a.started_at) * 1000); } } }
  if (e.type === 'budget') { const a = r.agents.find((x) => x.id === e.agent_id); if (a) for (const k of ['used_tokens_in', 'used_tokens_out', 'used_tool_calls']) if (e[k] != null) a[k] = e[k]; r.used_tokens_in = r.agents.reduce((n, x) => n + x.used_tokens_in, 0); r.used_tokens_out = r.agents.reduce((n, x) => n + x.used_tokens_out, 0); r.used_tool_calls = r.agents.reduce((n, x) => n + x.used_tool_calls, 0); }
  if (e.type === 'source_added') S.sources.push({ ...e.source, run_id: r.id, project_id: r.project_id });
  if (e.type === 'artifact_added') S.artifacts.push({ ...e.artifact, run_id: r.id, project_id: r.project_id, conversation_id: r.conversation_id });
  if (e.type === 'browser_update') { const b = S.browser.get(e.session.id) ?? { id: e.session.id, run_id: r.id, agent_id: e.agent_id, shots: 0 }; Object.assign(b, e.session, { updated_at: e.ts }); if (e.screenshot) b.shots++; S.browser.set(b.id, b); }
  if (e.type === 'message') { const m = { id: e.message_id, conversation_id: r.conversation_id, role: 'assistant', content: e.content, run_id: r.id, citations: e.citations, attachments: e.attachments ?? [], created_at: e.ts }; S.messages.get(r.conversation_id)?.push(m); const c = S.convs.find((x) => x.id === r.conversation_id); if (c) { c.last_active_at = e.ts; c.updated_at = e.ts; } }
  if (e.type === 'tool_result') S.toolResults.set(e.tool_call_id, { status: e.status, summary: e.summary, output: e.output_full ?? e.output ?? '', error: e.error });
}
const runOut = (r) => { const { events, subs, waits, paused, cancelled, dead, ...o } = r; return { ...o, last_event_id: events.at(-1)?.id ?? 0, pending_approvals: [...waits.values()].length, plan: { tasks: r.tasks } }; };

const SOURCES = [
  { url: 'https://www.vero.fi/en/individuals/deductions/Tax-credit-for-household-expenses/', title: 'Tax credit for household expenses', site: 'vero.fi', kind: 'web', snippet: 'You can get a tax credit for work done in your home, including installing a heat pump.' },
  { url: 'https://www.motiva.fi/en/', title: 'Heat pumps in Finnish homes', site: 'motiva.fi', kind: 'web', snippet: 'Air-to-water heat pumps replace oil heating in detached houses.' },
  { url: 'https://www.skatteverket.se/privat/fastigheter/rotochrutarbete.4.2e56d4ba1202f95012080002966.html', title: 'ROT and RUT work', site: 'skatteverket.se', kind: 'web', snippet: 'The tax reduction for ROT work is a share of the labour cost.' },
  { url: 'https://www.energimyndigheten.se/', title: 'Heat pumps: market statistics', site: 'energimyndigheten.se', kind: 'web', snippet: 'Sales statistics of heat pumps in Sweden by type.' },
  { url: 'https://www.enova.no/privat/alle-energitiltak/varmepumper/', title: 'Support for heat pumps', site: 'enova.no', kind: 'web', snippet: 'Enova supports air-to-water and liquid-to-water heat pumps in homes.' },
  { url: 'https://www.ssb.no/en/energi-og-industri/energi', title: 'Energy use in households', site: 'ssb.no', kind: 'web', snippet: 'Household electricity use and heating by source.' }
];
const ANSWER = `All three countries support air-to-water heat pumps in 2026, through different mechanisms.

| Country | Support | How it is paid |
|---|---|---|
| Finland | Tax credit for household expenses on the labour share [1] | Deducted from income tax |
| Sweden | ROT deduction on the labour cost [3] | Deducted at invoice by the installer |
| Norway | Enova support for air-to-water pumps [5] | Paid after installation |

**Easiest market: Sweden.** The deduction is applied on the invoice, so the customer never waits for the money [3], and the market is the largest of the three [4].

Finland comes second: the credit is familiar and replaces oil heating in detached houses [1][2]. Norway's support is smaller and paid afterwards [5], and household heating is already mostly electric [6].

The full comparison is in the report, with a chart of the maximum support per household.`;

// The scripted run. Every wait honours pause and cancel; approvals hold the agent that asked until someone decides.
async function script(r, prompt) {
  const L = rid('wa'), R = [rid('wa'), rid('wa'), rid('wa')];
  const lm = { model_id: 'gpt-oss-120b', model_label: 'gpt-oss-120b' }, rm = { model_id: 'qwen3-30b-a3b-instruct-2507', model_label: 'Qwen3 30B A3B Instruct' };
  const tok = { [L]: [0, 0, 0], [R[0]]: [0, 0, 0], [R[1]]: [0, 0, 0], [R[2]]: [0, 0, 0] };
  const spend = (a, i, o, calls = 0) => { tok[a][0] += i; tok[a][1] += o; tok[a][2] += calls; emit(r, 'budget', { agent_id: a, used_tokens_in: tok[a][0], used_tokens_out: tok[a][1], used_tool_calls: tok[a][2] }); };
  const stream = async (a, kind, text, step = 18) => { for (let i = 0; i < text.length; i += step) { await wait(r, 40); delta(r, a, kind, text.slice(i, i + step)); } };

  emit(r, 'run_status', { status: 'planning' });
  emit(r, 'agent_started', { agent_id: L, role: 'orchestrator', title: prompt.slice(0, 120), depth: 0, ...lm });
  await stream(L, 'reasoning', 'Three countries, three different support schemes. One researcher per country can work in parallel; then I compare and write the report.');
  await wait(r, 300);
  emit(r, 'step', { agent_id: L, n: 1, text: 'I will split this into three research tracks, one per country, then compare the schemes and write a short report.' });
  spend(L, 2400, 310);
  const tasks = [['t_fi', 'Finland: household deduction for heat pump installation'], ['t_se', 'Sweden: ROT deduction and market size'], ['t_no', 'Norway: Enova support for air-to-water heat pumps']]
    .map(([id, title]) => ({ id, title, role: 'research', status: 'pending' }));
  emit(r, 'plan_updated', { version: 1, tasks });
  emit(r, 'run_status', { status: 'running' });
  const titles = ['Find the 2026 Finnish household deduction rules for heat pumps', 'Find the Swedish ROT rules and heat pump sales figures', 'Find Enova support levels for air-to-water heat pumps'];
  R.forEach((a, i) => { emit(r, 'agent_started', { agent_id: a, parent_agent_id: L, depth: 1, role: 'research', title: titles[i], task_id: tasks[i].id, ...rm }); emit(r, 'task_status', { task_id: tasks[i].id, status: 'running' }); });

  const researcher = async (i) => {
    const a = R[i];
    await wait(r, 200 + i * 150);
    const q = ['kotitalousvähennys ilmalämpöpumppu 2026', 'ROT-avdrag värmepump 2026', 'Enova støtte luft-vann varmepumpe'][i];
    const tc = rid('wt');
    emit(r, 'tool_call', { agent_id: a, tool_call_id: tc, tool: 'web_search', title: `Searched for “${q}”`, effect: 'read', args: { query: q } });
    await wait(r, 500);
    emit(r, 'tool_result', { agent_id: a, tool_call_id: tc, tool: 'web_search', status: 'succeeded', summary: '8 results', seconds: 1.4 });
    spend(a, 3100, 220, 1);
    for (const k of [0, 1]) {
      const s = SOURCES[i * 2 + k];
      const fc = rid('wt');
      emit(r, 'tool_call', { agent_id: a, tool_call_id: fc, tool: 'fetch', title: `Read ${s.site}`, effect: 'read', args: { url: s.url } });
      if (i === 1 && k === 0) {
        const bid = 'wb_' + r.id.slice(3);
        emit(r, 'browser_update', { agent_id: a, session: { id: bid, agent_id: a, url: s.url, title: s.title }, action: { action: 'goto', url: s.url }, screenshot: true });
        await wait(r, 300);
        emit(r, 'browser_update', { agent_id: a, session: { id: bid, url: s.url, title: s.title }, action: { action: 'click', target: 'Hur mycket får jag i ROT-avdrag?' }, screenshot: true });
        await wait(r, 300);
        emit(r, 'browser_update', { agent_id: a, session: { id: bid, url: s.url, title: s.title }, action: { action: 'extract' }, screenshot: false });
      }
      await wait(r, 400 + k * 200);
      emit(r, 'tool_result', { agent_id: a, tool_call_id: fc, tool: 'fetch', status: 'succeeded', summary: `${(14 + i * 3 + k).toFixed(0)} KB of text`, seconds: 0.8 + k });
      const n = i * 2 + k + 1; // the number the canned steps and answer cite; the real server numbers by first retrieval
      emit(r, 'source_added', { agent_id: a, source: { id: rid('wps'), n, ...s, retrieved_at: now(), status_code: 200 } });
      spend(a, 5200, 340, 1);
    }
    if (i === 2) {
      // this researcher wants to keep its notes in the project workspace: an approval in Ask (or a write the mode allows)
      const wc = rid('wt');
      const args = { path: 'notes/norway.md', bytes: 912 };
      if (r.mode === 'ask') {
        emit(r, 'tool_call', { agent_id: a, tool_call_id: wc, tool: 'write_file', title: 'Write notes/norway.md', effect: 'write', args, status: 'awaiting_approval' });
        emit(r, 'agent_status', { agent_id: a, status: 'waiting_approval' });
        emit(r, 'approval_request', { agent_id: a, tool_call_id: wc, tool: 'write_file', title: 'Write notes/norway.md in the workspace', effect: 'write', reason: 'Keep the Norwegian support levels for the lead to compare.', args });
        const d = await decision(r, wc);
        emit(r, 'agent_status', { agent_id: a, status: 'running' });
        if (d.decision === 'approve') { wsOf(wsKey(r)).set('notes/norway.md', { data: Buffer.from('# Norway\n\nEnova supports air-to-water heat pumps.\n'), mime: 'text/markdown', mtime: now() }); emit(r, 'tool_result', { agent_id: a, tool_call_id: wc, tool: 'write_file', status: 'succeeded', summary: 'Wrote 912 bytes', seconds: 0.1, diff: { path: 'notes/norway.md', unified: '--- /dev/null\n+++ notes/norway.md\n@@ -0,0 +1,3 @@\n+# Norway\n+\n+Enova supports air-to-water heat pumps.\n' } }); }
        else emit(r, 'tool_result', { agent_id: a, tool_call_id: wc, tool: 'write_file', status: 'denied', summary: 'Not written: you denied it', error: d.note || undefined });
      } else {
        emit(r, 'tool_call', { agent_id: a, tool_call_id: wc, tool: 'write_file', title: 'Write notes/norway.md', effect: 'write', args });
        await wait(r, 200);
        emit(r, 'tool_result', { agent_id: a, tool_call_id: wc, tool: 'write_file', status: 'succeeded', summary: 'Wrote 912 bytes', seconds: 0.1 });
      }
    }
    await stream(a, 'text', ['Finland: the household expenses credit covers the labour share of an installation.', 'Sweden: ROT is deducted on the invoice; the market is the largest in the region.', 'Norway: Enova pays support after installation; amounts are smaller.'][i]);
    emit(r, 'step', { agent_id: a, n: 4, text: ['The Finnish credit applies to the labour share of the installation [1][2].', 'ROT is applied on the invoice by the installer [3]; Sweden sells the most heat pumps of the three [4].', 'Enova pays a fixed support after installation [5]; heating is already mostly electric [6].'][i] });
    emit(r, 'task_status', { task_id: tasks[i].id, status: 'succeeded' });
    emit(r, 'agent_finished', { agent_id: a, status: 'succeeded', result_summary: ['Credit for the labour share, claimed in the tax return.', 'ROT deduction at invoice; largest market.', 'Fixed Enova support, paid afterwards.'][i] });
  };
  await Promise.all(R.map((_, i) => researcher(i)));
  if (r.cancelled) return;

  // the lead draws the chart with a command: an approval unless the mode runs commands on its own
  const ec = rid('wt');
  const cmd = 'python3 chart.py --input data/subsidies.csv --out report/chart.html';
  emit(r, 'step', { agent_id: L, n: 2, text: 'The three researchers are done. I will chart the maximum support per household and write the report.' });
  if (r.mode !== 'full') {
    emit(r, 'tool_call', { agent_id: L, tool_call_id: ec, tool: 'exec', title: 'Run python3 chart.py', effect: 'exec', args: { command: cmd }, status: 'awaiting_approval' });
    emit(r, 'agent_status', { agent_id: L, status: 'waiting_approval' });
    emit(r, 'approval_request', { agent_id: L, tool_call_id: ec, tool: 'exec', title: 'Run a command in the workspace', effect: 'exec', reason: 'Draw the comparison chart for the report.', args: { command: cmd }, risk: r.mode === 'auto' ? 'Runs code with network access' : undefined });
    const d = await decision(r, ec);
    emit(r, 'agent_status', { agent_id: L, status: 'running' });
    if (d.decision !== 'approve') {
      emit(r, 'tool_result', { agent_id: L, tool_call_id: ec, tool: 'exec', status: 'denied', summary: 'Not run: you denied it' });
      emit(r, 'notice', { agent_id: L, level: 'info', text: 'The lead writes the report without the chart.' });
    }
    if (d.decision === 'approve') await runChart(r, L, ec, cmd, false);
  } else await runChart(r, L, ec, cmd, true);
  if (r.cancelled) return;
  spend(L, 9800, 1400, 1);
  emit(r, 'artifact_added', { agent_id: L, artifact: { id: rid('wpa'), title: 'Nordic heat pump support 2026', kind: 'report', mime: 'text/markdown', size: 4210, workspace_path: 'report/nordic-support-2026.md', created_at: now() } });
  emit(r, 'artifact_added', { agent_id: L, artifact: { id: rid('wpa'), title: 'Maximum support per household', kind: 'chart', mime: 'text/html', size: 2380, workspace_path: 'report/chart.html', interactive: false, created_at: now() } });
  await stream(L, 'text', ANSWER, 24);
  emit(r, 'step', { agent_id: L, n: 3, text: ANSWER, final: true });
  const cites = S.sources.filter((s) => s.run_id === r.id).map((s) => ({ n: s.n, source_id: s.id, url: s.url, title: s.title }));
  const arts = S.artifacts.filter((a) => a.run_id === r.id).map((a) => ({ artifact_id: a.id, title: a.title }));
  emit(r, 'message', { agent_id: L, message_id: rid('wm'), content: ANSWER, citations: cites, attachments: arts });
  emit(r, 'agent_finished', { agent_id: L, status: 'succeeded', result_summary: 'Compared the three schemes; Sweden is the easiest market.' });
  emit(r, 'run_status', { status: 'succeeded', finished_at: now() });
}
async function runChart(r, L, ec, cmd, announce) {
  if (announce) emit(r, 'tool_call', { agent_id: L, tool_call_id: ec, tool: 'exec', title: 'Run python3 chart.py', effect: 'exec', args: { command: cmd } });
  else emit(r, 'tool_call', { agent_id: L, tool_call_id: ec, tool: 'exec', title: 'Run python3 chart.py', effect: 'exec', args: { command: cmd }, status: 'running' });
  const out = ['Reading data/subsidies.csv', '3 rows', 'Finland   3500 EUR', 'Sweden    5000 EUR', 'Norway    1900 EUR', 'Wrote report/chart.html'];
  for (const l of out) { await wait(r, 160); for (const s of r.subs) send(s.res, { type: 'delta', run_id: r.id, agent_id: L, kind: 'stdout', tool_call_id: ec, text: l + '\n' }, false); }
  emit(r, 'tool_result', { agent_id: L, tool_call_id: ec, tool: 'exec', status: 'succeeded', exit_code: 0, seconds: 1.2, summary: 'Exit code 0', output: out.join('\n') + '\n' });
}
const wsKey = (r) => (r.project_id ? 'p:' + r.project_id : 'c:' + r.conversation_id);

function sleep(ms) { return new Promise((res) => setTimeout(res, Math.max(1, ms / speed))); }
async function wait(r, ms) {
  await sleep(ms);
  while (r.paused && !r.cancelled && !r.dead) await sleep(100);
  if (r.cancelled || r.dead) throw new Error('stopped');
}
function decision(r, tc) {
  return new Promise((resolve, reject) => { r.waits.set(tc, { resolve, reject }); }).then(async (d) => { await wait(r, 50); return d; });
}

function startRun(c, text, client_msg_id, attachments) {
  const mode = effectiveMode(c);
  const r = newRun(c, mode);
  const m = { id: rid('wm'), conversation_id: c.id, role: 'user', content: text, run_id: r.id, attachments: attachments ?? [], client_msg_id, created_at: now() };
  S.messages.get(c.id).push(m);
  c.last_run_id = r.id; c.last_active_at = now(); c.updated_at = now();
  script(r, text).catch(() => { /* cancelled or reset */ }).finally(() => afterRun(c, r));
  return { message_id: m.id, run_id: r.id, delivered: 'new_run' };
}
function afterRun(c, r) {
  if (r.dead) return;
  // a queued message starts the next run once this one has ended
  const msgs = S.messages.get(c.id) ?? [];
  const q = msgs.find((m) => m.role === 'user' && !m.run_id && m.queued && !m.starting);
  if (q && ['succeeded', 'partial_success', 'failed', 'cancelled'].includes(r.status)) {
    q.starting = true;
    setTimeout(() => {
      const nr = newRun(c, effectiveMode(c)); q.run_id = nr.id; delete q.queued; delete q.starting; c.last_run_id = nr.id;
      script(nr, q.content).catch(() => {}).finally(() => afterRun(c, nr));
    }, 400 / speed);
  }
}
const ORDER = { ask: 0, auto: 1, full: 2 };
function effectiveMode(c) {
  const pf = S.profiles.find((p) => p.id === c.profile_id), pj = S.projects.find((p) => p.id === c.project_id);
  let m = c.permission_mode ?? pj?.permission_mode ?? pf?.permission_mode ?? 'ask';
  for (const cap of [S.maxMode, pf?.permission_mode, pj?.permission_mode]) if (cap && ORDER[cap] < ORDER[m]) m = cap;
  return m;
}

// finished runs, built by replaying the same kinds of events instantly
function finishedRun(c, prompt) {
  const r = newRun(c, 'auto'); const t0 = now() - 5000;
  S.messages.get(c.id).push({ id: rid('wm'), conversation_id: c.id, role: 'user', content: prompt, run_id: r.id, created_at: t0 });
  const L = rid('wa'), R = [rid('wa'), rid('wa'), rid('wa')];
  const at = (s) => t0 + s;
  const E = (type, body, s) => { const e = emit(r, type, body); e.ts = at(s); if (type === 'agent_started') r.agents.at(-1).started_at = e.ts; if (type === 'agent_finished') { const a = r.agents.find((x) => x.id === body.agent_id); a.finished_at = e.ts; a.used_wall_ms = Math.round((e.ts - a.started_at) * 1000); } return e; };
  E('run_status', { status: 'planning' }, 0);
  E('agent_started', { agent_id: L, role: 'orchestrator', title: prompt, depth: 0, model_id: 'gpt-oss-120b', model_label: 'gpt-oss-120b' }, 1);
  E('step', { agent_id: L, n: 1, text: 'I will split this into three research tracks, one per country, then compare the schemes and write a short report.' }, 6);
  E('plan_updated', { version: 1, tasks: [{ id: 't1', title: 'Finland', role: 'research', status: 'succeeded' }, { id: 't2', title: 'Sweden', role: 'research', status: 'succeeded' }, { id: 't3', title: 'Norway', role: 'research', status: 'succeeded' }] }, 7);
  E('run_status', { status: 'running' }, 8);
  const titles = ['Find the 2026 Finnish household deduction rules for heat pumps', 'Find the Swedish ROT rules and heat pump sales figures', 'Find Enova support levels for air-to-water heat pumps'];
  R.forEach((a, i) => E('agent_started', { agent_id: a, parent_agent_id: L, depth: 1, role: 'research', title: titles[i], model_id: 'qwen3-30b-a3b-instruct-2507', model_label: 'Qwen3 30B A3B Instruct' }, 9));
  R.forEach((a, i) => {
    for (const k of [0, 1]) {
      const s = SOURCES[i * 2 + k]; const tc = rid('wt');
      E('tool_call', { agent_id: a, tool_call_id: tc, tool: 'fetch', title: `Read ${s.site}`, effect: 'read', args: { url: s.url } }, 20 + k * 9);
      E('tool_result', { agent_id: a, tool_call_id: tc, tool: 'fetch', status: 'succeeded', summary: '16 KB of text', seconds: 1.1 }, 22 + k * 9);
      E('source_added', { agent_id: a, source: { id: rid('wps'), n: i * 2 + k + 1, ...s, retrieved_at: at(22 + k * 9), status_code: 200 } }, 22 + k * 9);
    }
    E('budget', { agent_id: a, used_tokens_in: 13400 + i * 900, used_tokens_out: 880 + i * 60, used_tool_calls: 3 }, 40);
    E('agent_finished', { agent_id: a, status: 'succeeded', result_summary: ['Credit for the labour share, claimed in the tax return.', 'ROT deduction at invoice; largest market.', 'Fixed Enova support, paid afterwards.'][i] }, 44 + i * 6);
  });
  const ec = rid('wt');
  E('tool_call', { agent_id: L, tool_call_id: ec, tool: 'exec', title: 'Run python3 chart.py', effect: 'exec', args: { command: 'python3 chart.py --input data/subsidies.csv --out report/chart.html' } }, 70);
  E('tool_result', { agent_id: L, tool_call_id: ec, tool: 'exec', status: 'succeeded', exit_code: 0, seconds: 1.2, summary: 'Exit code 0', output: 'Reading data/subsidies.csv\n3 rows\nWrote report/chart.html\n' }, 72);
  E('artifact_added', { agent_id: L, artifact: { id: rid('wpa'), title: 'Nordic heat pump support 2026', kind: 'report', mime: 'text/markdown', size: 4210, workspace_path: 'report/nordic-support-2026.md', created_at: at(90) } }, 90);
  E('artifact_added', { agent_id: L, artifact: { id: rid('wpa'), title: 'Maximum support per household', kind: 'chart', mime: 'text/html', size: 2380, workspace_path: 'report/chart.html', created_at: at(90) } }, 90);
  E('budget', { agent_id: L, used_tokens_in: 21800, used_tokens_out: 2950, used_tool_calls: 2 }, 95);
  E('step', { agent_id: L, n: 3, text: ANSWER, final: true }, 140);
  const cites = S.sources.filter((s) => s.run_id === r.id).map((s) => ({ n: s.n, source_id: s.id, url: s.url, title: s.title }));
  E('message', { agent_id: L, message_id: rid('wm'), content: ANSWER, citations: cites, attachments: S.artifacts.filter((a) => a.run_id === r.id).map((a) => ({ artifact_id: a.id, title: a.title })) }, 141);
  E('agent_finished', { agent_id: L, status: 'succeeded', result_summary: 'Sweden is the easiest market.' }, 142);
  E('run_status', { status: 'succeeded', finished_at: at(142) }, 142);
  r.started_at = at(0); r.finished_at = at(142); r.created_at = at(0);
  const srcIds = S.sources.filter((s) => s.run_id === r.id).map((s) => s.id);
  S.findings.push(
    { id: 'wpf_1', project_id: c.project_id, run_id: r.id, claim: 'Sweden applies the ROT deduction on the installer’s invoice.', status: 'verified', confidence: 0.9, source_ids: [srcIds[2]], created_at: at(100) },
    { id: 'wpf_2', project_id: c.project_id, run_id: r.id, claim: 'Finland’s credit covers only the labour share of the installation.', status: 'verified', confidence: 0.85, source_ids: [srcIds[0], srcIds[1]], created_at: at(100) },
    { id: 'wpf_3', project_id: c.project_id, run_id: r.id, claim: 'Enova’s support level for 2026 differs between two Enova pages.', status: 'conflicting', source_ids: [srcIds[4]], notes: 'Ask Enova which page is current.', created_at: at(101) },
    { id: 'wpf_4', project_id: c.project_id, run_id: r.id, claim: 'Installer capacity is not a constraint in Sweden.', status: 'assumption', created_at: at(102) },
    { id: 'wpf_5', project_id: c.project_id, run_id: r.id, claim: 'How long Norwegian customers wait for the Enova payment.', status: 'open', created_at: at(102) }
  );
  return r;
}
function finishedCoderRun(c, prompt) {
  const r = newRun(c, 'auto'); const t0 = now() - 86400 * 2;
  S.messages.get(c.id).push({ id: rid('wm'), conversation_id: c.id, role: 'user', content: prompt, run_id: r.id, created_at: t0 });
  const L = rid('wa');
  const E = (type, body, s) => { const e = emit(r, type, body); e.ts = t0 + s; if (type === 'agent_started') r.agents.at(-1).started_at = e.ts; if (type === 'agent_finished') { const a = r.agents.find((x) => x.id === body.agent_id); a.finished_at = e.ts; a.used_wall_ms = Math.round((e.ts - a.started_at) * 1000); } return e; };
  E('run_status', { status: 'running' }, 0);
  E('agent_started', { agent_id: L, role: 'orchestrator', title: prompt, depth: 0, model_id: 'qwen3-30b-a3b-instruct-2507', model_label: 'Qwen3 30B A3B Instruct' }, 1);
  const a = rid('wt'), b = rid('wt');
  E('tool_call', { agent_id: L, tool_call_id: a, tool: 'exec', title: 'Run python3 clean.py', effect: 'exec', args: { command: 'python3 clean.py uploads/prices.csv' } }, 4);
  E('tool_result', { agent_id: L, tool_call_id: a, tool: 'exec', status: 'succeeded', exit_code: 0, seconds: 0.4, summary: 'Exit code 0', output: 'Read 2 rows\nRemoved 0 duplicates\nWrote prices-clean.csv\n' }, 5);
  E('tool_call', { agent_id: L, tool_call_id: b, tool: 'exec', title: 'Run wc -l prices-clean.csv', effect: 'exec', args: { command: 'wc -l prices-clean.csv' } }, 6);
  E('tool_result', { agent_id: L, tool_call_id: b, tool: 'exec', status: 'succeeded', exit_code: 0, seconds: 0.1, summary: 'Exit code 0', output: '3 prices-clean.csv\n' }, 6);
  E('budget', { agent_id: L, used_tokens_in: 4100, used_tokens_out: 620, used_tool_calls: 2 }, 7);
  const text = 'The price list had no duplicates. `prices-clean.csv` adds a `price_incl_vat` column at 25.5 % VAT.';
  E('message', { agent_id: L, message_id: rid('wm'), content: text, citations: [] }, 9);
  E('agent_finished', { agent_id: L, status: 'succeeded' }, 9);
  E('run_status', { status: 'succeeded', finished_at: t0 + 9 }, 9);
  r.started_at = t0; r.finished_at = t0 + 9; r.created_at = t0;
  return r;
}

// ---- exec in the workspace: a few honest commands, everything else says it is not available in the mock -------------------
function execOut(key, command) {
  const f = wsOf(key); const [cmd, ...rest] = command.trim().split(/\s+/);
  if (cmd === 'ls') return { lines: [...new Set([...f.keys()].map((p) => p.split('/')[0]))].sort(), code: 0 };
  if (cmd === 'cat') { const x = f.get(rest[0]); return x ? { lines: x.data.toString().split('\n'), code: 0 } : { lines: [`cat: ${rest[0]}: No such file or directory`], code: 1 }; }
  if (cmd === 'echo') return { lines: [rest.join(' ')], code: 0 };
  if (cmd === 'pwd') return { lines: ['/workspace'], code: 0 };
  if (cmd === 'sleep') return { lines: [], code: 0, ms: Math.min(30, Number(rest[0]) || 1) * 1000 };
  if (command.trim() === 'python3 --version') return { lines: ['Python 3.12.3'], code: 0 };
  return { lines: [`${cmd}: not available in the mock workspace`], code: 127 };
}

// ---- http ----------------------------------------------------------------------------------------------------------------
const json = (res, code, body) => { res.writeHead(code, { 'content-type': 'application/json', 'cache-control': 'no-store' }); res.end(JSON.stringify(body)); };
const fail = (res, code, message, c = 'error') => json(res, code, { detail: { code: c, message } });
const readBody = (req) => new Promise((r) => { const a = []; req.on('data', (c) => a.push(c)); req.on('end', () => r(Buffer.concat(a))); });
const readJson = async (req) => { try { return JSON.parse((await readBody(req)).toString() || '{}'); } catch { return {}; } };
function multipart(buf, ct) {
  const b = '--' + /boundary=(.+)$/.exec(ct ?? '')?.[1];
  const out = { fields: {}, file: null };
  for (const part of buf.toString('latin1').split(b).slice(1, -1)) {
    const [head, ...rest] = part.split('\r\n\r\n'); const body = rest.join('\r\n\r\n').replace(/\r\n$/, '');
    const name = /name="([^"]+)"/.exec(head)?.[1]; const fn = /filename="([^"]*)"/.exec(head)?.[1];
    if (fn !== undefined) out.file = { name: fn, data: Buffer.from(body, 'latin1') }; else if (name) out.fields[name] = Buffer.from(body, 'latin1').toString('utf8');
  }
  return out;
}
function sse(res) { res.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-store', connection: 'keep-alive' }); res.write(': open\n\n'); }

const me = () => ({
  user: { id: 'u_mock', email: 'person@example.test', display_name: 'Test Person', mfa: false, prefs: {} }, roles: [], teams: [], permissions: ['mode.work'],
  admin: false, mfa_enrolment_required: false, can_delete_account: false, csrf: CSRF,
  ui: { brand: {}, theme: { default: 'system', follow_system: true, user_choice: true, choices: ['light', 'dark', 'graphite'], active: 'system', tokens: [] }, ui: { sidebar: true, folders: false, pinning: false, help_links: false },
    pages: [], nav: [], home: 'chat',
    modes: { chat: { enabled: true, reason: '' }, code: { enabled: false, reason: '' }, work: { enabled: true, reason: '' } }, operations: { text: { enabled: true } }, default_models: {}, sidebar_collapsed: false, suggested_prompts: [], density: 'comfortable',
    composer: { attachments: false, branching: false, export: false, max_chars: 20000, ephemeral: false, delete: true, enter_sends: true, prompt_history: false }, tech: { drawer: false, fields: [] }, retention_days: 0, retention: { days: 0, text: '', show: false, place: 'header' }, privacy_notice: '' }
});
const status = () => ({ enabled: !process.env.MOCK_WORK_OFF, ready: true, problems: [], exec: { backend: 'mock', ready: true }, research: { search: true, browser: true, fetch: true },
  modes: ['ask', 'auto', 'full'].map((id) => ({ id, label: { ask: 'Ask', auto: 'Automatic', full: 'Full Workspace Access' }[id], allowed: ORDER[id] <= ORDER[S.maxMode] })), limits: { max_parallel_agents: 4, max_depth: 2 } });

const own = (list, id) => list.find((x) => x.id === id);
async function handle(req, res) {
  const url = new URL(req.url, 'http://x'); const p = url.pathname; const m = req.method; const q = (k) => url.searchParams.get(k);
  if (p === '/__mock/reset' && m === 'POST') { reset(await readJson(req)); return json(res, 200, { ok: true }); }
  if (p === '/__mock/log') return json(res, 200, log);
  if (!p.startsWith('/api/')) return serveStatic(res, p);
  if (p === '/api/public') return json(res, 200, { needs_setup: false, brand: {}, privacy_notice: '', theme: { default: 'system', follow_system: true }, signup: { open: false, needs_invite: false, requires_approval: false, message: '' } });
  if (p === '/api/me') return json(res, 200, me());
  if (p.startsWith('/api/chat/')) return json(res, 200, []);
  if (!p.startsWith('/api/work/v2/')) return fail(res, 404, 'Not part of the Work mock.');
  if (m !== 'GET' && req.headers['x-csrf-token'] !== CSRF) return fail(res, 403, 'The security token is missing. Reload the page.', 'csrf');
  if (m !== 'GET') log.push({ method: m, path: p, at: now() });
  const w = p.slice('/api/work/v2'.length); let g;

  if (w === '/status') return json(res, 200, status());
  if (process.env.MOCK_WORK_OFF) return fail(res, 403, 'Semechka Work is switched off.', 'disabled');
  if (w === '/models') return json(res, 200, MODELS);
  // profiles
  if (w === '/profiles' && m === 'GET') return json(res, 200, S.profiles.filter((x) => !x.archived));
  if (w === '/profiles' && m === 'POST') { const b = await readJson(req); if (!String(b.name ?? '').trim()) return fail(res, 422, 'A profile needs a name.', 'invalid'); const x = { id: rid('wp'), name: b.name.trim(), description: b.description ?? '', model_prefs: {}, research_prefs: {}, exec_prefs: {}, permission_mode: 'ask', created_at: now(), updated_at: now() }; S.profiles.push(x); return json(res, 201, x); }
  if ((g = /^\/profiles\/([^/]+)(\/.*)?$/.exec(w))) {
    const pf = own(S.profiles, g[1]); if (!pf) return fail(res, 404, 'Profile not found.', 'not_found'); const sub = g[2] ?? '';
    if (sub === '' && m === 'GET') return json(res, 200, pf);
    if (sub === '' && m === 'PATCH') { Object.assign(pf, await readJson(req), { updated_at: now() }); return json(res, 200, pf); }
    if (sub === '' && m === 'DELETE') { if (q('purge')) S.profiles.splice(S.profiles.indexOf(pf), 1); else pf.archived = true; return json(res, 200, { ok: true }); }
    if (sub === '/projects' && m === 'GET') return json(res, 200, S.projects.filter((x) => x.profile_id === pf.id && x.status !== 'archived'));
    if (sub === '/projects' && m === 'POST') { const b = await readJson(req); const x = { id: rid('wpj'), profile_id: pf.id, name: String(b.name ?? '').trim() || 'Untitled project', brief: b.brief ?? '', objectives: b.objectives ?? '', instructions: b.instructions ?? '', permission_mode: b.permission_mode ?? null, model_prefs: b.model_prefs ?? null, status: 'active', created_at: now(), updated_at: now() }; S.projects.push(x); return json(res, 201, x); }
    if (sub === '/knowledge') return knowledgeRoute(req, res, 'profile:' + pf.id);
    if (sub === '/memories' && m === 'GET') return json(res, 200, S.memories.filter((x) => x.profile_id === pf.id && (!q('project_id') || x.project_id === q('project_id')) && (!q('status') || x.status === q('status'))));
    if (sub === '/memories' && m === 'POST') { const b = await readJson(req); const x = { id: rid('wpm'), profile_id: pf.id, project_id: b.project_id ?? null, scope: b.scope ?? 'profile', kind: b.kind ?? 'fact', text: b.text, status: 'active', provenance: { by: 'user' }, created_at: now() }; S.memories.unshift(x); return json(res, 201, x); }
  }
  if ((g = /^\/memories\/([^/]+)$/.exec(w))) { const x = own(S.memories, g[1]); if (!x) return fail(res, 404, 'Memory not found.', 'not_found'); if (m === 'PATCH') { Object.assign(x, await readJson(req), { updated_at: now() }); return json(res, 200, x); } if (m === 'DELETE') { S.memories.splice(S.memories.indexOf(x), 1); return json(res, 200, { ok: true }); } }
  if ((g = /^\/knowledge\/([^/]+)$/.exec(w)) && m === 'DELETE') { const x = own(S.knowledge, g[1]); if (!x) return fail(res, 404, 'Not found.', 'not_found'); S.knowledge.splice(S.knowledge.indexOf(x), 1); return json(res, 200, { ok: true }); }
  // projects
  if ((g = /^\/projects\/([^/]+)(\/.*)?$/.exec(w))) {
    const pj = own(S.projects, g[1]); if (!pj) return fail(res, 404, 'Project not found.', 'not_found'); const sub = g[2] ?? '';
    if (sub === '' && m === 'GET') return json(res, 200, pj);
    if (sub === '' && m === 'PATCH') { Object.assign(pj, await readJson(req), { updated_at: now() }); return json(res, 200, pj); }
    if (sub === '' && m === 'DELETE') { S.projects.splice(S.projects.indexOf(pj), 1); return json(res, 200, { ok: true }); }
    if (sub === '/knowledge') return knowledgeRoute(req, res, 'project:' + pj.id);
    if (sub === '/decisions' && m === 'GET') return json(res, 200, S.decisions.filter((x) => x.project_id === pj.id));
    if (sub === '/decisions' && m === 'POST') { const b = await readJson(req); const x = { id: rid('wpd'), project_id: pj.id, title: b.title, decision: b.decision, rationale: b.rationale, status: 'active', created_at: now() }; S.decisions.unshift(x); return json(res, 201, x); }
    if (sub === '/findings') return json(res, 200, S.findings.filter((x) => x.project_id === pj.id));
    if (sub === '/artifacts') return json(res, 200, S.artifacts.filter((x) => x.project_id === pj.id));
    if (sub === '/sources') return json(res, 200, S.sources.filter((x) => x.project_id === pj.id));
    if (sub === '/runs') return json(res, 200, [...S.runs.values()].filter((r) => r.project_id === pj.id).map(runOut).reverse());
    if (sub === '/search') return json(res, 200, []);
    if (sub.startsWith('/workspace')) return workspace(req, res, url, 'p:' + pj.id, sub.slice('/workspace'.length));
  }
  if ((g = /^\/decisions\/([^/]+)$/.exec(w))) { const x = own(S.decisions, g[1]); if (!x) return fail(res, 404, 'Not found.', 'not_found'); if (m === 'PATCH') { Object.assign(x, await readJson(req), { updated_at: now() }); return json(res, 200, x); } if (m === 'DELETE') { S.decisions.splice(S.decisions.indexOf(x), 1); return json(res, 200, { ok: true }); } }
  // artifacts
  if ((g = /^\/artifacts\/([^/]+)(\/content|\/preview)?$/.exec(w))) {
    const a = own(S.artifacts, g[1]); if (!a) return fail(res, 404, 'Artifact not found.', 'not_found');
    if (!g[2]) return json(res, 200, a);
    const body = a.kind === 'chart' ? chartHtml() : reportMd();
    if (g[2] === '/preview') { res.writeHead(200, { 'content-type': a.kind === 'chart' ? 'text/html' : 'text/plain; charset=utf-8', 'content-security-policy': "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox" }); return res.end(body); }
    res.writeHead(200, { 'content-type': a.mime, ...(q('download') ? { 'content-disposition': `attachment; filename="${a.workspace_path?.split('/').pop() ?? 'artifact'}"` } : {}) }); return res.end(body);
  }
  // conversations
  if (w === '/conversations' && m === 'GET') return json(res, 200, S.convs.filter((c) => c.profile_id === q('profile_id') && !c.archived && (!q('project_id') || c.project_id === q('project_id')) && (!q('standalone') || !c.project_id)));
  if (w === '/conversations' && m === 'POST') { const b = await readJson(req); if (!own(S.profiles, b.profile_id)) return fail(res, 404, 'Profile not found.', 'not_found'); const c = conv(b.profile_id, b.project_id ?? null, b.title || 'New conversation', now()); return json(res, 201, c); }
  if ((g = /^\/conversations\/([^/]+)(\/.*)?$/.exec(w))) {
    const c = own(S.convs, g[1]); if (!c) return fail(res, 404, 'Conversation not found.', 'not_found'); const sub = g[2] ?? '';
    if (sub === '' && m === 'GET') return json(res, 200, c);
    if (sub === '' && m === 'PATCH') { const b = await readJson(req); for (const k of ['title', 'permission_mode', 'model_overrides', 'archived']) if (k in b) c[k] = b[k]; c.updated_at = now(); return json(res, 200, c); }
    if (sub === '' && m === 'DELETE') { S.convs.splice(S.convs.indexOf(c), 1); for (const r of S.runs.values()) if (r.conversation_id === c.id) { r.cancelled = true; r.dead = true; } return json(res, 200, { ok: true }); }
    if (sub === '/messages' && m === 'GET') return json(res, 200, (S.messages.get(c.id) ?? []).map(({ queued, starting, ...x }) => x));
    if (sub === '/messages' && m === 'POST') {
      const b = await readJson(req); const text = String(b.text ?? '').trim(); if (!text) return fail(res, 422, 'The message is empty.', 'invalid');
      const msgs = S.messages.get(c.id); const dup = msgs.find((x) => x.client_msg_id && x.client_msg_id === b.client_msg_id); if (dup) return json(res, 200, { message_id: dup.id, run_id: dup.run_id, delivered: 'inbox' });
      const live = [...S.runs.values()].find((r) => r.conversation_id === c.id && !['succeeded', 'partial_success', 'failed', 'cancelled'].includes(r.status));
      if (!live) return json(res, 201, startRun(c, text, b.client_msg_id, b.attachments));
      const kind = b.kind ?? 'message';
      if (kind === 'queue') { const x = { id: rid('wm'), conversation_id: c.id, role: 'user', content: text, run_id: null, queued: true, client_msg_id: b.client_msg_id, attachments: b.attachments ?? [], created_at: now() }; msgs.push(x); return json(res, 201, { message_id: x.id, run_id: null, delivered: 'queued' }); }
      const x = { id: rid('wm'), conversation_id: c.id, role: 'user', content: text, run_id: live.id, client_msg_id: b.client_msg_id, attachments: b.attachments ?? [], created_at: now() }; msgs.push(x);
      const lead = live.agents.find((a) => !a.parent_agent_id);
      setTimeout(() => { if (!live.cancelled) emit(live, 'inbox_delivered', { agent_id: lead?.id, kind, client_msg_id: b.client_msg_id, text }); }, 300 / speed);
      return json(res, 201, { message_id: x.id, run_id: live.id, delivered: 'inbox' });
    }
    if (sub.startsWith('/workspace')) return workspace(req, res, url, 'c:' + c.id, sub.slice('/workspace'.length));
  }
  // runs
  if (w === '/runs' && m === 'GET') return json(res, 200, [...S.runs.values()].filter((r) => (q('active') ? !['succeeded', 'partial_success', 'failed', 'cancelled'].includes(r.status) : true)).map(runOut));
  if ((g = /^\/runs\/([^/]+)(\/.*)?$/.exec(w))) {
    const r = S.runs.get(g[1]); if (!r) return fail(res, 404, 'Run not found.', 'not_found'); const sub = g[2] ?? '';
    if (sub === '' && m === 'GET') return json(res, 200, runOut(r));
    if (sub === '/events') {
      const since = Math.max(Number(q('since') || 0), Number(req.headers['last-event-id'] || 0));
      const focus = new Set(String(q('focus') || '').split(',').filter(Boolean));
      sse(res);
      for (const e of r.events) if (e.id > since) send(res, e);
      if (['succeeded', 'partial_success', 'failed', 'cancelled'].includes(r.status)) return res.end();
      const s = { res, focus }; r.subs.add(s);
      const ping = setInterval(() => { try { res.write(': ping\n\n'); } catch { /* closed */ } }, 15000);
      req.on('close', () => { r.subs.delete(s); clearInterval(ping); });
      return;
    }
    if ((g = /^\/agents\/([^/]+)\/transcript$/.exec(sub))) return json(res, 200, { steps: r.events.filter((e) => e.type === 'step' && e.agent_id === g[1]).map((e) => ({ n: e.n, content: e.text })), tool_calls: r.events.filter((e) => e.type === 'tool_call' && e.agent_id === g[1]) });
    if (sub === '/cancel' && m === 'POST') {
      if (['succeeded', 'partial_success', 'failed', 'cancelled'].includes(r.status)) return fail(res, 409, 'This run has already ended.', 'conflict');
      r.cancelled = true; emit(r, 'run_status', { status: 'cancelling' });
      for (const [tc, w2] of r.waits) { r.waits.delete(tc); w2.reject(new Error('cancelled')); }
      setTimeout(() => { for (const a of r.agents) if (!['succeeded', 'failed', 'cancelled'].includes(a.status)) emit(r, 'agent_finished', { agent_id: a.id, status: 'cancelled' }); emit(r, 'run_status', { status: 'cancelled', finished_at: now() }); afterRun(own(S.convs, r.conversation_id), r); }, 400 / speed);
      return json(res, 200, runOut(r));
    }
    if (sub === '/pause' && m === 'POST') { r.paused = true; emit(r, 'run_status', { status: 'paused' }); return json(res, 200, runOut(r)); }
    if (sub === '/resume' && m === 'POST') { r.paused = false; emit(r, 'run_status', { status: 'running' }); return json(res, 200, runOut(r)); }
    if (sub === '/plan' && m === 'POST') { const b = await readJson(req); emit(r, 'plan_updated', { version: r.plan_version + 1, tasks: b.tasks.map((t, i) => ({ id: t.id ?? `t${i}`, status: 'pending', ...t })) }); return json(res, 200, runOut(r)); }
    if (sub === '/plan/approve' && m === 'POST') { emit(r, 'run_status', { status: 'running' }); return json(res, 200, runOut(r)); }
    if (sub === '/browser') return json(res, 200, [...S.browser.values()].filter((b) => b.run_id === r.id).map(({ shots, ...b }) => b));
  }
  if ((g = /^\/agents\/([^/]+)\/cancel$/.exec(w)) && m === 'POST') {
    const r = [...S.runs.values()].find((x) => x.agents.some((a) => a.id === g[1])); if (!r) return fail(res, 404, 'Agent not found.', 'not_found');
    emit(r, 'agent_status', { agent_id: g[1], status: 'cancelling' }); setTimeout(() => emit(r, 'agent_finished', { agent_id: g[1], status: 'cancelled' }), 200 / speed);
    return json(res, 200, { ok: true });
  }
  if ((g = /^\/tool_calls\/([^/]+)\/(decision|result)$/.exec(w))) {
    if (g[2] === 'result') { const x = S.toolResults.get(g[1]); return x ? json(res, 200, x) : fail(res, 404, 'No result for this tool call yet.', 'not_found'); }
    const r = [...S.runs.values()].find((x) => x.waits.has(g[1]) || x.events.some((e) => e.type === 'approval_request' && e.tool_call_id === g[1]));
    if (!r) return fail(res, 404, 'Approval not found.', 'not_found');
    const wt = r.waits.get(g[1]); if (!wt) return fail(res, 409, 'This approval has already been decided.', 'conflict');
    const b = await readJson(req); if (!['approve', 'deny'].includes(b.decision)) return fail(res, 422, 'Decision must be approve or deny.', 'invalid');
    r.waits.delete(g[1]); emit(r, 'approval_resolved', { tool_call_id: g[1], decision: b.decision, decided_by: 'u_mock', note: b.note }); wt.resolve(b);
    return json(res, 200, { ok: true });
  }
  if ((g = /^\/browser\/([^/]+)\/screenshot$/.exec(w))) { const b = S.browser.get(g[1]); if (!b) return fail(res, 404, 'No screenshot.', 'not_found'); res.writeHead(200, { 'content-type': 'image/png', 'cache-control': 'no-store' }); return res.end(pagePng(b.shots % 3)); }
  if ((g = /^\/exec\/([^/]+)\/(stream|cancel)$/.exec(w))) {
    const x = S.execs.get(g[1]); if (!x) return fail(res, 404, 'No such command.', 'not_found');
    if (g[2] === 'cancel') { x.cancelled = true; return json(res, 200, { ok: true }); }
    sse(res); let i = 0, n = 0;
    const tick = () => {
      if (x.cancelled) { res.write(`id: ${++n}\nevent: exit\ndata: ${JSON.stringify({ exit_code: 130 })}\n\n`); return res.end(); }
      if (i < x.lines.length) { res.write(`id: ${++n}\nevent: output\ndata: ${JSON.stringify({ text: x.lines[i++] + '\n' })}\n\n`); return setTimeout(tick, 120 / speed); }
      if (x.ms && !x.slept) { x.slept = true; return setTimeout(tick, x.ms / speed); }
      res.write(`id: ${++n}\nevent: exit\ndata: ${JSON.stringify({ exit_code: x.code })}\n\n`); res.end();
    };
    setTimeout(tick, 100 / speed); return;
  }
  return fail(res, 404, 'Unknown route in the Work mock.', 'not_found');
}

async function knowledgeRoute(req, res, owner) {
  if (req.method === 'GET') return json(res, 200, S.knowledge.filter((x) => x.owner === owner));
  const ct = req.headers['content-type'] ?? '';
  let x;
  if (ct.startsWith('multipart/')) { const mp = multipart(await readBody(req), ct); if (!mp.file) return fail(res, 422, 'No file was sent.', 'invalid'); x = { id: rid('wpk'), owner, kind: 'file', title: mp.file.name, filename: mp.file.name, size: mp.file.data.length, status: 'pending', created_at: now() }; setTimeout(() => { x.status = 'indexed'; }, 1500 / speed); }
  else { const b = await readJson(req); x = { id: rid('wpk'), owner, kind: 'note', title: b.title, status: 'indexed', text_chars: String(b.text ?? '').length, created_at: now() }; }
  S.knowledge.unshift(x); return json(res, 201, x);
}
async function workspace(req, res, url, key, sub) {
  const f = wsOf(key); const pth = url.searchParams.get('path') ?? ''; const m = req.method;
  if (pth.includes('..')) return fail(res, 400, 'That path leaves the workspace.', 'invalid');
  if (sub === '/tree') {
    const prefix = pth ? pth.replace(/\/$/, '') + '/' : ''; const seen = new Map();
    for (const [p, x] of f) { if (!p.startsWith(prefix)) continue; const rest = p.slice(prefix.length); const i = rest.indexOf('/');
      if (i < 0) seen.set(p, { path: p, kind: 'file', size: x.data.length, mtime: x.mtime, mime: x.mime }); else seen.set(prefix + rest.slice(0, i), { path: prefix + rest.slice(0, i), kind: 'dir' }); }
    return json(res, 200, [...seen.values()]);
  }
  if (sub === '/file' && m === 'GET') { const x = f.get(pth); if (!x) return fail(res, 404, 'No such file.', 'not_found'); res.writeHead(200, { 'content-type': x.mime, 'content-length': x.data.length, ...(url.searchParams.get('download') ? { 'content-disposition': `attachment; filename="${pth.split('/').pop()}"` } : {}) }); return res.end(x.data); }
  if (sub === '/file' && m === 'PUT') { const mp = multipart(await readBody(req), req.headers['content-type']); if (!mp.file) return fail(res, 422, 'No file was sent.', 'invalid'); f.set(pth || mp.file.name, { data: mp.file.data, mime: mimeOf(pth || mp.file.name), mtime: now() }); return json(res, 200, { path: pth, kind: 'file', size: mp.file.data.length }); }
  if (sub === '/file' && m === 'DELETE') { let n = 0; for (const k of [...f.keys()]) if (k === pth || k.startsWith(pth + '/')) { f.delete(k); n++; } return n ? json(res, 200, { ok: true }) : fail(res, 404, 'No such file.', 'not_found'); }
  if (sub === '/exec' && m === 'POST') { const b = await readJson(req); if (!String(b.command ?? '').trim()) return fail(res, 422, 'The command is empty.', 'invalid'); const id = rid('wx'); S.execs.set(id, { id, ...execOut(key, b.command) }); return json(res, 201, { exec_id: id }); }
  return fail(res, 404, 'Unknown workspace route.', 'not_found');
}

function reportMd() { return `# Nordic heat pump support 2026\n\n${ANSWER}\n\n## Method\n\nThree researchers read the agencies' own pages; the lead compared the schemes.\n`; }
function chartHtml() {
  const rows = [['Finland', 3500], ['Sweden', 5000], ['Norway', 1900]]; const max = 5000;
  const bars = rows.map(([c, v], i) => `<g transform="translate(${70 + i * 130},0)"><rect y="${230 - (v / max) * 190}" width="80" height="${(v / max) * 190}" fill="${i === 1 ? '#0B6E69' : '#7a96a8'}"/><text x="40" y="252" text-anchor="middle">${c}</text><text x="40" y="${222 - (v / max) * 190}" text-anchor="middle">${v} EUR</text></g>`).join('');
  return `<!doctype html><meta charset="utf-8"><title>Maximum support per household</title><style>body{font:14px system-ui,sans-serif;margin:16px;color:#1f1f1f;background:#fff}h1{font-size:16px}text{font-size:12px;fill:#3a3a3a}</style><h1>Maximum support per household, 2026</h1><svg viewBox="0 0 460 270" width="100%" role="img" aria-label="Bar chart">${bars}<line x1="50" y1="230" x2="450" y2="230" stroke="#8a8a87"/></svg><p>Canned mock data for UI tests.</p>`;
}

const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.mjs': 'text/javascript', '.css': 'text/css', '.svg': 'image/svg+xml', '.woff2': 'font/woff2', '.woff': 'font/woff', '.json': 'application/json', '.png': 'image/png', '.ico': 'image/x-icon', '.webmanifest': 'application/manifest+json' };
function serveStatic(res, p) {
  let f = path.join(STATIC, decodeURIComponent(p)); if (!f.startsWith(STATIC)) f = STATIC;
  if (!fs.existsSync(f) || fs.statSync(f).isDirectory()) f = path.join(STATIC, 'index.html');
  if (!fs.existsSync(f)) return fail(res, 500, `No build at ${STATIC}: run vite build first.`);
  res.writeHead(200, { 'content-type': TYPES[path.extname(f)] ?? 'application/octet-stream' }); fs.createReadStream(f).pipe(res);
}

reset();
const server = http.createServer((req, res) => handle(req, res).catch((e) => { console.error(e); if (!res.headersSent) fail(res, 500, 'Mock server error: ' + e.message); }));
server.listen(PORT, '127.0.0.1', () => console.log(`work2 mock on http://127.0.0.1:${PORT} (static: ${STATIC})`));
// exit promptly on SIGTERM / SIGINT (Playwright stops its web server this way)
for (const sig of ['SIGTERM', 'SIGINT']) process.on(sig, () => { server.close(); process.exit(0); });
