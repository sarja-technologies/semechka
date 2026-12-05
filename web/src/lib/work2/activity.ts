// Structured, concise ChatGPT Work-style activity grouping and live status headlines built strictly from real execution events.
// Never exposes private chain-of-thought or raw tool JSON, and never shows an indefinite "Thinking" indicator when identifiable
// operations (tool calls, subagent tasks, workspace edits, searches, tests) are occurring.
import { agentActive, agentName, leadId, runningCall, type AgentView, type RunFold, type ToolView } from './fold.ts';
import { partialArgs } from './doing.ts';
import { baseName, site, toolTitle } from './format.ts';
import { stateWord } from './status.ts';
import type { SourceRec } from './types';

export type ActivityCategory =
  | 'inspect'
  | 'search_web'
  | 'read_docs'
  | 'search_library'
  | 'verify'
  | 'edit_files'
  | 'test_exec'
  | 'deliverables'
  | 'delegate'
  | 'other';

export type ActivitySource = SourceRec & {
  domain: string;
  title: string;
  url: string;
  favicon_url: string | null;
  snippet?: string;
};

export type ActivityGroup = {
  key: string;
  category: ActivityCategory;
  icon: string;
  label: string;
  detail: string;
  tools: ToolView[];
  sources: ActivitySource[];
  running: boolean;
  failed: number;
};

const TEST_CMD = /\b(pytest|vitest|jest|playwright|cargo\s+test|go\s+test|npm\s+(run\s+)?test|pnpm\s+(run\s+)?test|unittest|ruff|mypy|svelte-check|eslint)\b/i;
const DEPLOY_CMD = /\b(systemctl|journalctl|deploy|podman|docker|gh\s+(run|pr|deploy)|git\s+(status|log|diff|remote)|curl\s+.*(health|status|8788|8080))\b/i;
const INSPECT_CMD = /^\s*(ls|find|rg|grep|cat|head|tail|wc|tree|stat|pwd|git\s+(status|log|diff|branch|show))\b/i;
const CONFIG_PATH = /(deploy|systemd|\.service|docker|Containerfile|Dockerfile|pyproject\.toml|package\.json|tsconfig|vite\.config|\.ya?ml|\.toml|\.ini|\.conf|\.env)/i;
const DOMAIN_RX = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$/;
const LOCAL_SUFFIXES = ['.localhost', '.local', '.internal', '.localdomain', '.lan', '.home', '.home.arpa', '.intranet', '.corp', '.private', '.onion'];

export function categorizeTool(t: ToolView): ActivityCategory {
  const n = (t.tool || '').toLowerCase();
  const cmd = String(t.args?.command ?? t.args?.cmd ?? '');
  if (n === 'web_search' || n === 'search_web' || n === 'academic_search') return 'search_web';
  if (n === 'fetch_url' || n === 'read_pdf' || n === 'read_docs' || n.startsWith('browser_')) return 'read_docs';
  if (n === 'search_knowledge') return 'search_library';
  if (n === 'cross_reference' || n === 'record_finding' || n === 'list_sources') return 'verify';
  if (n === 'write_file' || n === 'edit_file' || n === 'delete_file') return 'edit_files';
  if (n === 'list_files' || n === 'read_file' || n === 'search_files') return 'inspect';
  if (n === 'compile_report' || n === 'publish_artifact' || n === 'create_document' || n === 'create_spreadsheet' || n === 'create_presentation' || n === 'generate_image' || n === 'generate_video') return 'deliverables';
  if (n === 'plan_revise' || n === 'plan_get' || n === 'spawn_agent' || n === 'wait_for' || n === 'get_result' || n === 'message_agent' || n === 'cancel_agent') return 'delegate';
  if (n === 'run_command' || n === 'run_python' || n === 'run_code' || n === 'exec' || n === 'bash') {
    if (INSPECT_CMD.test(cmd) && !cmd.includes('&&') && !cmd.includes('>')) return 'inspect';
    return 'test_exec';
  }
  return 'other';
}

/** Return a safe public favicon URL only for public http/https hostnames (never localhost, local suffixes, or IP literals). */
export function publicFaviconUrl(rawUrl: string): string | null {
  const raw = (rawUrl || '').trim();
  if (!raw) return null;
  try {
    const u = new URL(raw);
    if (u.protocol !== 'http:' && u.protocol !== 'https:') return null;
    const host = u.hostname.toLowerCase().replace(/\.$/, '');
    if (!host || host === 'localhost' || LOCAL_SUFFIXES.some((sfx) => host.endsWith(sfx))) return null;
    if (/^\d+\.\d+\.\d+\.\d+$/.test(host) || host.includes(':') || !DOMAIN_RX.test(host)) return null;
    const domain = host.replace(/^www\./, '');
    return `/api/work/v2/favicon?domain=${encodeURIComponent(domain)}`;
  } catch {
    return null;
  }
}

function canonicalSourceKey(s: SourceRec): string {
  const raw = (s.final_url || s.url || '').trim();
  if (!raw) return `id:${s.id}`;
  try {
    const u = new URL(raw);
    const host = u.hostname.toLowerCase().replace(/^www\./, '');
    const path = u.pathname === '/' ? '' : u.pathname;
    return `${u.protocol}//${host}${path}${u.search}`;
  } catch {
    return raw.toLowerCase();
  }
}

/** Deduplicate research sources cleanly while preserving domain, title, url, favicon_url, snippet, and citation n. */
export function dedupeSources(sources: SourceRec[]): ActivitySource[] {
  const map = new Map<string, ActivitySource>();
  for (const s of sources) {
    if (!s) continue;
    const url = (s.final_url || s.url || '').trim();
    const key = canonicalSourceKey(s);
    const domain = ((s.domain || (url ? site(url) : '') || '').replace(/^www\./, '')).trim();
    const rawFav = s.favicon_url;
    const favicon = rawFav !== undefined
      ? (rawFav && rawFav.startsWith('https://www.google.com/s2/favicons') ? (url ? publicFaviconUrl(url) : null) : rawFav)
      : (url ? publicFaviconUrl(url) : null);
    const title = (s.title || domain || url || s.id).trim();
    const prev = map.get(key);
    if (!prev) {
      map.set(key, {
        ...s,
        url,
        domain,
        title,
        favicon_url: favicon,
        snippet: s.snippet ?? '',
        n: s.n
      });
    } else {
      map.set(key, {
        ...prev,
        n: prev.n ?? s.n,
        title: prev.title && prev.title !== prev.domain && prev.title !== prev.url ? prev.title : title,
        snippet: prev.snippet || s.snippet || '',
        favicon_url: prev.favicon_url ?? favicon,
        domain: prev.domain || domain
      });
    }
  }
  return Array.from(map.values());
}

function iconOfCategory(cat: ActivityCategory): string {
  switch (cat) {
    case 'inspect': return 'folder';
    case 'search_web': return 'globe';
    case 'read_docs': return 'log';
    case 'search_library': return 'knowledge';
    case 'verify': return 'check';
    case 'edit_files': return 'edit';
    case 'test_exec': return 'terminal';
    case 'deliverables': return 'file';
    case 'delegate': return 'network';
    default: return 'sliders';
  }
}

function searchSiteCount(tools: ToolView[]): number {
  let hits = 0;
  for (const t of tools) {
    const m = /(\d+)\s+results?\b/i.exec(t.summary ?? '') ?? /\bfound\s+(\d+)\b/i.exec(t.output ?? '');
    if (m) hits += Number(m[1]);
  }
  return hits > 0 ? hits : tools.length;
}

function uniqueStrings(vals: (string | undefined | null)[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const v of vals) {
    const s = (v ?? '').trim();
    if (s && !seen.has(s)) { seen.add(s); out.push(s); }
  }
  return out;
}

export function groupLabel(cat: ActivityCategory, tools: ToolView[], running: boolean): { label: string; detail: string } {
  const n = tools.length;
  switch (cat) {
    case 'inspect': {
      const paths = uniqueStrings(tools.map((t) => (typeof t.args?.path === 'string' && t.args.path ? baseName(t.args.path) : '')));
      const hasConfig = tools.some((t) => CONFIG_PATH.test(String(t.args?.path ?? t.args?.command ?? '')));
      const hasGit = tools.some((t) => /\bgit\b|\bgh\b/i.test(String(t.args?.command ?? '')));
      if (hasGit && hasConfig) {
        return {
          label: running ? 'Checking repository and deployment configuration' : 'Checked repository and deployment configuration',
          detail: paths.slice(0, 3).join(', ')
        };
      }
      if (hasConfig) {
        return {
          label: running ? 'Inspecting the repository and configuration' : `Inspected ${Math.max(n, paths.length)} workspace item${Math.max(n, paths.length) === 1 ? '' : 's'}`,
          detail: paths.slice(0, 3).join(', ')
        };
      }
      if (n === 1 && tools[0].tool === 'list_files') {
        return { label: running ? 'Inspecting project files' : 'Inspected project files', detail: paths[0] ?? '' };
      }
      if (n === 1 && paths.length === 1) {
        return { label: running ? `Reading ${paths[0]}` : `Read ${paths[0]}`, detail: '' };
      }
      const count = paths.length || n;
      return {
        label: running ? `Inspecting ${count} project file${count === 1 ? '' : 's'}` : `Inspected ${count} project file${count === 1 ? '' : 's'}`,
        detail: paths.slice(0, 3).join(', ')
      };
    }
    case 'search_web': {
      const sites = searchSiteCount(tools);
      const queries = uniqueStrings(tools.map((t) => String(t.args?.q ?? t.args?.query ?? '')));
      if (running) {
        return {
          label: sites > 1 ? `Searching ${sites} websites` : (queries[0] ? `Researching ${queries[0].slice(0, 64)}` : 'Searching the web'),
          detail: sites > 1 ? queries.slice(0, 2).join(' · ') : queries.slice(1, 3).join(' · ')
        };
      }
      return {
        label: sites > 1 ? `Searched ${sites} websites` : 'Searched the web',
        detail: queries.slice(0, 2).join(' · ')
      };
    }
    case 'read_docs': {
      const urls = uniqueStrings(tools.map((t) => String(t.args?.url ?? '')));
      const hosts = uniqueStrings(urls.map((u) => site(u)));
      const count = urls.length || n;
      const anyPdf = tools.some((t) => t.tool === 'read_pdf' || /\.pdf(\?|$)/i.test(String(t.args?.url ?? '')));
      const noun = anyPdf || count > 1 ? `document${count === 1 ? '' : 's'}` : 'page';
      if (count === 1 && hosts[0] && !anyPdf) {
        return { label: running ? `Reading ${hosts[0]}` : `Read ${hosts[0]}`, detail: '' };
      }
      return {
        label: running ? `Reading ${count} ${noun}` : `Read ${count} ${noun}`,
        detail: hosts.slice(0, 3).join(', ')
      };
    }
    case 'search_library': {
      const queries = uniqueStrings(tools.map((t) => String(t.args?.q ?? t.args?.query ?? '')));
      return {
        label: running ? 'Searching your library' : 'Searched your library',
        detail: queries.slice(0, 2).join(' · ')
      };
    }
    case 'verify': {
      return {
        label: running ? 'Comparing research findings' : `Compared research findings (${n} check${n === 1 ? '' : 's'})`,
        detail: ''
      };
    }
    case 'edit_files': {
      const paths = uniqueStrings(tools.map((t) => (typeof t.args?.path === 'string' && t.args.path ? baseName(t.args.path) : '')));
      const count = paths.length || n;
      if (count === 1 && paths[0]) {
        const verb = tools[0].tool === 'delete_file' ? (running ? 'Deleting' : 'Deleted')
          : tools[0].tool === 'write_file' ? (running ? 'Writing' : 'Wrote')
          : (running ? 'Editing' : 'Edited');
        return { label: `${verb} ${paths[0]}`, detail: '' };
      }
      return {
        label: running ? `Editing ${count} files` : `Edited ${count} files`,
        detail: paths.slice(0, 3).join(', ')
      };
    }
    case 'test_exec': {
      const cmds = tools.map((t) => String(t.args?.command ?? t.args?.cmd ?? '')).filter(Boolean);
      const anyTest = cmds.some((c) => TEST_CMD.test(c));
      const anyDeploy = cmds.some((c) => DEPLOY_CMD.test(c));
      if (anyTest) {
        return {
          label: running ? 'Running automated tests' : 'Ran automated tests',
          detail: cmds[0]?.slice(0, 56) ?? ''
        };
      }
      if (anyDeploy) {
        const gh = cmds.some((c) => /\bgh\b|\bgit\b/i.test(c));
        return {
          label: gh
            ? (running ? 'Checking GitHub deployment status' : 'Checked GitHub deployment status')
            : (running ? 'Verifying deployment status' : 'Verified deployment status'),
          detail: cmds[0]?.slice(0, 56) ?? ''
        };
      }
      if (tools.every((t) => t.tool === 'run_python' || t.tool === 'run_code')) {
        return { label: running ? 'Running Python analysis' : 'Ran Python analysis', detail: '' };
      }
      return {
        label: n === 1 ? (running ? 'Running workspace command' : 'Ran workspace command') : (running ? `Running ${n} commands` : `Ran ${n} commands`),
        detail: cmds[0]?.slice(0, 56) ?? ''
      };
    }
    case 'deliverables': {
      const titles = uniqueStrings(tools.map((t) => String(t.args?.title ?? (typeof t.args?.path === 'string' ? baseName(t.args.path) : ''))));
      if (n === 1 && titles[0]) {
        return { label: running ? `Preparing ${titles[0]}` : `Created ${titles[0]}`, detail: '' };
      }
      return {
        label: running ? `Creating ${n} artifacts` : `Created ${n} artifacts`,
        detail: titles.slice(0, 3).join(', ')
      };
    }
    case 'delegate': {
      const spawns = tools.filter((t) => t.tool === 'spawn_agent');
      const plans = tools.filter((t) => t.tool === 'plan_revise');
      if (spawns.length) {
        const names = uniqueStrings(spawns.map((t) => String(t.args?.title ?? '')));
        return {
          label: running ? `Starting ${spawns.length} subagent${spawns.length === 1 ? '' : 's'}` : `Delegated to ${spawns.length} subagent${spawns.length === 1 ? '' : 's'}`,
          detail: names.slice(0, 2).join(', ')
        };
      }
      if (plans.length && n === plans.length) {
        const count = Array.isArray(plans[plans.length - 1].args?.tasks) ? (plans[plans.length - 1].args!.tasks as unknown[]).length : 0;
        return {
          label: count ? (running ? `Planning ${count} tasks` : `Planned ${count} tasks`) : (running ? 'Updating task plan' : 'Updated task plan'),
          detail: ''
        };
      }
      return {
        label: running ? 'Coordinating subagents' : 'Consolidated subagent results',
        detail: ''
      };
    }
    default: {
      const first = tools[0];
      return {
        label: n === 1 && first ? toolTitle(first.tool, first.args) : `${running ? 'Running' : 'Completed'} ${n} actions`,
        detail: ''
      };
    }
  }
}

function collectGroupSources(cat: ActivityCategory, tools: ToolView[], allSources: SourceRec[]): ActivitySource[] {
  if (!allSources.length || (cat !== 'search_web' && cat !== 'read_docs')) return [];
  const toolIds = new Set(tools.map((t) => t.id).filter(Boolean));
  const urls = new Set(tools.map((t) => String(t.args?.url ?? '')).filter(Boolean));
  const queries = new Set(tools.map((t) => String(t.args?.q ?? t.args?.query ?? '').trim().toLowerCase()).filter(Boolean));
  const agentIds = new Set(tools.map((t) => t.agent_id).filter(Boolean));
  const matched = allSources.filter((s) => {
    if (s.tool_call_id && toolIds.has(s.tool_call_id)) return true;
    if (urls.has(s.url) || (s.final_url && urls.has(s.final_url))) return true;
    const sq = String(s.query ?? s.meta?.query ?? '').trim().toLowerCase();
    if (sq && queries.has(sq)) return true;
    if (cat === 'search_web' && !s.tool_call_id && !sq && s.agent_id && agentIds.has(s.agent_id) && (!s.kind || s.kind === 'web' || s.kind === 'academic')) {
      return true;
    }
    return false;
  });
  return dedupeSources(matched);
}

/** Group a list of ToolView items into consecutive ChatGPT Work-style collapsible activity groups. */
export function groupTools(tools: ToolView[], allSources: SourceRec[] = []): ActivityGroup[] {
  const groups: ActivityGroup[] = [];
  for (const t of tools) {
    if (!t || t.tool === 'finish' || t.tool === 'publish_section') continue;
    const cat = categorizeTool(t);
    const prev = groups[groups.length - 1];
    if (prev && prev.category === cat) {
      prev.tools.push(t);
    } else {
      groups.push({
        key: `grp:${t.id}`,
        category: cat,
        icon: iconOfCategory(cat),
        label: '',
        detail: '',
        tools: [t],
        sources: [],
        running: false,
        failed: 0
      });
    }
  }
  for (const g of groups) {
    g.running = g.tools.some((t) => t.status === 'running' || t.status === 'approved' || t.status === 'requested');
    g.failed = g.tools.filter((t) => t.status === 'failed').length;
    const { label, detail } = groupLabel(g.category, g.tools, g.running);
    g.label = label;
    g.detail = detail;
    g.sources = collectGroupSources(g.category, g.tools, allSources);
  }
  return groups;
}

const COMBINABLE = new Set<ActivityCategory>(['inspect', 'test_exec', 'edit_files', 'search_web', 'read_docs', 'search_library', 'verify']);

function combinedClause(cat: ActivityCategory, tools: ToolView[]): string {
  const n = tools.length;
  switch (cat) {
    case 'inspect': {
      if (tools.every((t) => t.tool === 'list_files')) return 'inspected project files';
      const paths = uniqueStrings(tools.map((t) => (typeof t.args?.path === 'string' && t.args.path ? baseName(t.args.path) : '')));
      const count = paths.length || n;
      if (count === 1 && paths[0]) return `inspected ${paths[0]}`;
      return `inspected ${count} project file${count === 1 ? '' : 's'}`;
    }
    case 'test_exec': {
      const cmds = tools.map((t) => String(t.args?.command ?? t.args?.cmd ?? '')).filter(Boolean);
      if (cmds.length && cmds.every((c) => TEST_CMD.test(c))) return 'ran automated tests';
      return n === 1 ? 'ran 1 command' : `ran ${n} commands`;
    }
    case 'search_web':
      return 'searched the web';
    case 'read_docs': {
      const urls = uniqueStrings(tools.map((t) => String(t.args?.url ?? '')));
      const count = urls.length || n;
      const anyPdf = tools.some((t) => t.tool === 'read_pdf' || /\.pdf(\?|$)/i.test(String(t.args?.url ?? '')));
      const noun = anyPdf || count > 1 ? `document${count === 1 ? '' : 's'}` : 'page';
      return `read ${count} ${noun}`;
    }
    case 'edit_files': {
      const paths = uniqueStrings(tools.map((t) => (typeof t.args?.path === 'string' && t.args.path ? baseName(t.args.path) : '')));
      const count = paths.length || n;
      return count === 1 && paths[0] ? `edited ${paths[0]}` : `edited ${count} file${count === 1 ? '' : 's'}`;
    }
    case 'search_library':
      return 'searched your library';
    case 'verify':
      return 'compared research findings';
    case 'deliverables':
      return n === 1 ? 'created 1 artifact' : `created ${n} artifacts`;
    default:
      return groupLabel(cat, tools, false).label.toLowerCase();
  }
}

function finalizeCombined(buf: ActivityGroup[]): ActivityGroup {
  if (buf.length === 1) return buf[0];
  const cats: ActivityCategory[] = [];
  const byCat = new Map<ActivityCategory, ToolView[]>();
  const allTools: ToolView[] = [];
  const allSources: ActivitySource[] = [];
  let failed = 0;
  for (const g of buf) {
    failed += g.failed;
    allTools.push(...g.tools);
    allSources.push(...g.sources);
    if (!byCat.has(g.category)) {
      byCat.set(g.category, []);
      cats.push(g.category);
    }
    byCat.get(g.category)!.push(...g.tools);
  }
  const deduped = dedupeSources(allSources);
  if (cats.length === 1) {
    const cat = cats[0];
    const { label, detail } = groupLabel(cat, allTools, false);
    return {
      key: buf[0].key,
      category: cat,
      icon: iconOfCategory(cat),
      label,
      detail,
      tools: allTools,
      sources: deduped,
      running: false,
      failed
    };
  }
  const clauses = cats.map((c) => combinedClause(c, byCat.get(c)!));
  const joined = clauses.length === 2
    ? `${clauses[0]} and ${clauses[1]}`
    : `${clauses.slice(0, -1).join(', ')}, and ${clauses[clauses.length - 1]}`;
  const label = joined.charAt(0).toUpperCase() + joined.slice(1);
  const detail = uniqueStrings(buf.map((g) => g.detail)).slice(0, 2).join(' · ');
  return {
    key: buf[0].key,
    category: buf[0].category,
    icon: buf[0].icon,
    label,
    detail,
    tools: allTools,
    sources: deduped,
    running: false,
    failed
  };
}

/** Merge adjacent completed execution groups into crisp combined summaries while preserving every underlying tool & source. */
export function combineActivityGroups(groups: ActivityGroup[]): ActivityGroup[] {
  const out: ActivityGroup[] = [];
  let buf: ActivityGroup[] = [];
  let bufCats = new Set<ActivityCategory>();

  const flush = () => {
    if (!buf.length) return;
    out.push(finalizeCombined(buf));
    buf = [];
    bufCats = new Set<ActivityCategory>();
  };

  for (const g of groups) {
    if (g.running) {
      flush();
      out.push(g);
      continue;
    }
    const prev = buf[buf.length - 1];
    if (!prev) {
      buf.push(g);
      bufCats.add(g.category);
      continue;
    }
    const sameCat = prev.category === g.category;
    const bothCombinable = COMBINABLE.has(prev.category) && COMBINABLE.has(g.category);
    const nextCatCount = bufCats.has(g.category) ? bufCats.size : bufCats.size + 1;
    if (sameCat || (bothCombinable && nextCatCount <= 3)) {
      buf.push(g);
      bufCats.add(g.category);
    } else {
      flush();
      buf.push(g);
      bufCats.add(g.category);
    }
  }
  flush();
  return out;
}

/** Build all activity groups across a RunFold (including subagent tool executions when the orchestrator delegates). */
export function runActivityGroups(f: RunFold): ActivityGroup[] {
  const ids = f.allToolOrder.length ? f.allToolOrder : Object.keys(f.tools);
  const tools = ids.map((id) => f.tools[id]).filter((t): t is ToolView => !!t && t.status !== 'awaiting_approval');
  return groupTools(tools, f.sources);
}

/** Concise, truthful live activity headline for an agent without ever leaking private chain-of-thought. */
export function agentActivityLabel(f: RunFold, a: AgentView): string {
  switch (a.status) {
    case 'queued': return 'Queued';
    case 'waiting_approval': return 'Waiting for your approval';
    case 'waiting_input': return 'Waiting for your input';
    case 'paused': return 'Paused';
    case 'cancelling': return 'Stopping…';
    case 'cancelled': return 'Stopped';
    case 'succeeded': return 'Completed';
    case 'failed': return a.error ? `Failed: ${a.error.slice(0, 72)}` : 'Failed';
  }
  const activeCall = runningCall(f, a);
  if (activeCall) return groupLabel(categorizeTool(activeCall), [activeCall], true).label;
  if (a.live.draft) {
    const fake: ToolView = {
      id: 'draft', agent_id: a.id, tool: a.live.draft.tool,
      title: toolTitle(a.live.draft.tool, partialArgs(a.live.draft.args).args),
      args: partialArgs(a.live.draft.args).args, status: 'running', output: ''
    };
    return groupLabel(categorizeTool(fake), [fake], true).label;
  }
  if (a.status === 'waiting_children') {
    const kids = f.order.map((id) => f.agents[id]).filter((x) => x && x.parent_agent_id === a.id && agentActive(x));
    if (kids.length === 1) return `${agentName(kids[0])}: ${agentActivityLabel(f, kids[0])}`;
    if (kids.length > 1) return `Coordinating ${kids.length} subagents`;
    return 'Consolidating subagent results';
  }
  if (a.live.status) return a.live.status;
  if (a.live.text.trim()) return 'Writing response';
  return 'Preparing next step';
}

/** Top-level run headline: reflects identifiable real operations instead of an indefinite "Thinking" spinner. */
export function liveRunHeadline(f: RunFold, took: string): string {
  const st = String(f.run.status ?? '');
  if (st === 'succeeded') return `Worked for ${took || 'a moment'}`;
  if (st === 'partial_success') return `Partly done${took ? ` after ${took}` : ''}`;
  if (st === 'failed') return `Failed${took ? ` after ${took}` : ''}`;
  if (st === 'cancelled') return `Stopped${took ? ` after ${took}` : ''}`;
  if (st === 'cancelling') {
    if (f.run.cancel_mode === 'graceful' || f.run.graceful_stop) return 'Stopping gracefully…';
    if (f.run.cancel_mode === 'hard') return 'Stopping immediately…';
    return 'Stopping…';
  }
  if (st === 'paused') return 'Paused';
  if (st === 'planned') return 'Plan ready';
  if (st === 'wrapping_up') return `Writing final response${took ? ` · ${took}` : ''}`;

  // Check active tool groups across orchestrator + subagents first so identifiable operations always show!
  const groups = runActivityGroups(f);
  const activeGroup = [...groups].reverse().find((g) => g.running);
  if (activeGroup) return `${activeGroup.label}${took ? ` · ${took}` : ''}`;

  const lead = leadId(f);
  const leadAgent = lead ? f.agents[lead] : null;
  if (leadAgent) {
    if (leadAgent.status === 'waiting_approval') return 'Needs your approval';
    const act = agentActivityLabel(f, leadAgent);
    if (act && act !== 'Preparing next step') return `${act}${took ? ` · ${took}` : ''}`;
    if (leadAgent.live.status) return leadAgent.live.status;
  }

  const latestEv = f.activities[f.activities.length - 1];
  if (latestEv?.label) return `${latestEv.label}${took ? ` · ${took}` : ''}`;

  const word = stateWord(st || 'running');
  return `${word}${took ? ` · ${took}` : ''}`;
}
