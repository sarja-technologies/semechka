// State of the resizable, collapsible Work sidebar beside a conversation.
// Primary switchable views: 'artifacts' | 'files' | 'agents'.
// Contextual views ('sources' | 'terminal' | 'browser') open from inline citations or command links and return to the active primary view.
import { app } from '../session.svelte';
import { readSaved } from './sidebar.ts';

export type PrimaryTab = 'overview' | 'artifacts' | 'files' | 'agents';
export type Tab = PrimaryTab | 'terminal' | 'browser' | 'sources' | 'inspector';
export const PRIMARY_TABS: { id: PrimaryTab; label: string; icon: string }[] = [
  { id: 'overview', label: 'Overview', icon: 'panel' },
  { id: 'artifacts', label: 'Outputs', icon: 'file' },
  { id: 'files', label: 'Files', icon: 'folder' },
  { id: 'agents', label: 'Subagents', icon: 'network' }
];
export const VIEW_TITLE: Record<Tab, string> = {
  overview: 'Context',
  artifacts: 'Outputs',
  files: 'Files',
  agents: 'Subagents',
  terminal: 'Terminal',
  browser: 'Browser',
  sources: 'Sources',
  inspector: 'Execution Inspector'
};
export const PANEL_MIN = 290, PANEL_MAX = 820, PANEL_DEFAULT = 310;

export const panel = $state({
  open: false,
  /** Active view tab: defaults to compact Overview ('Outputs | Sources | Subagents'), or splits out full view. */
  tab: 'overview' as Tab | null,
  /** Remembered primary view ('overview' | 'artifacts' | 'files' | 'agents') when opening contextual views. */
  primary: 'overview' as PrimaryTab,
  /** Whether the user explicitly picked a primary tab in this conversation. */
  userPickedTab: false,
  width: PANEL_DEFAULT,
  /** Expanded panel width when viewing/editing artifacts or inspecting code/terminal. */
  wide: false,
  /** Toggle to view provider reasoning summaries ONLY when real reasoning exists. Never fabricated. */
  thinking: true,
  /** Subagent whose detailed execution view is open in the main column, if any. */
  agent: null as string | null,
  /** Source number highlighted in Sources. */
  source: null as number | null,
  artifact: null as string | null,
  file: null as string | null,
  /** Run scoped in the panel (e.g. from an older answer's citation); null = conversation's latest run. */
  run: null as string | null,
  deep: false,
  row: null as string | null,
  fromLink: false,
  artifactRun: null as string | null
});

const key = () => `sem.work2.panel.${app.me?.user?.id ?? 'anon'}`;
let loadedFor = '';
export function loadPanel() {
  const k = key();
  if (loadedFor === k) return;
  loadedFor = k;
  try {
    const v = JSON.parse(localStorage.getItem(k) ?? 'null');
    const s = readSaved(v);
    const isMobile = typeof matchMedia === 'function' && matchMedia('(max-width: 899px)').matches;
    if (s.width != null) panel.width = clampWidth(s.width);
    panel.open = isMobile ? false : (s.open ?? true);
    if (v && typeof v === 'object' && (v.primaryTab === 'overview' || v.primaryTab === 'artifacts' || v.primaryTab === 'files' || v.primaryTab === 'agents')) {
      panel.primary = v.primaryTab;
      panel.tab = v.primaryTab;
    }
  } catch { /* storage unavailable or unreadable: defaults */ }
}

function stored(): Record<string, unknown> {
  try { const v = JSON.parse(localStorage.getItem(key()) ?? 'null'); return v && typeof v === 'object' ? v : {}; } catch { return {}; }
}

export function savePanel() {
  const { thinking: _old, sideThinking: _sideOld, showThoughts: _st, tab: _tab, ...rest } = stored() as Record<string, unknown>;
  try {
    localStorage.setItem(key(), JSON.stringify({ ...rest, width: panel.width, open: panel.open, primaryTab: panel.primary }));
  } catch { /* storage unavailable */ }
}

export const clampWidth = (w: number) => Math.round(Math.max(PANEL_MIN, Math.min(PANEL_MAX, w)));

export function isPrimaryTab(t: Tab | null | undefined): t is PrimaryTab {
  return t === 'overview' || t === 'artifacts' || t === 'files' || t === 'agents';
}

/** Switch directly to one of the primary Work right-panel views. */
export function selectPrimaryTab(t: PrimaryTab) {
  panel.primary = t;
  panel.tab = t;
  panel.userPickedTab = true;
  panel.open = true;
  panel.deep = false;
  panel.wide = false;
  panel.row = null;
  if (t !== 'files') panel.file = null;
  if (t !== 'artifacts') { panel.artifact = null; panel.artifactRun = null; }
  if (t !== 'agents') panel.agent = null;
  panel.source = null;
  savePanel();
}

/** Open any view (primary or contextual like 'sources' / 'terminal') and optionally select an item inside it. */
export function showTab(t: Tab, sel: Partial<Pick<typeof panel, 'agent' | 'source' | 'artifact' | 'file' | 'run' | 'deep' | 'row'>> = {}) {
  if (!panel.open) panel.fromLink = true;
  if (isPrimaryTab(t)) {
    panel.primary = t;
    panel.userPickedTab = true;
  }
  panel.tab = t;
  panel.open = true;
  panel.deep = false;
  panel.row = null;
  const { run, ...rest } = sel;
  if (t === 'artifacts') panel.artifactRun = run ?? null;
  else if (run !== undefined) panel.run = run;
  Object.assign(panel, rest);
  savePanel();
}

/** Back one level: from an open file to Files tree, from an open artifact to Artifacts list, or from a contextual view to the primary tab. */
export function backOne() {
  if (panel.tab === 'files' && panel.file) { panel.file = null; panel.deep = false; return; }
  if (panel.tab === 'artifacts' && panel.artifact) { panel.artifact = null; panel.deep = false; panel.wide = false; panel.tab = panel.primary; return; }
  panel.tab = panel.primary;
  panel.file = null;
  panel.artifact = null;
  panel.agent = null;
  panel.deep = false;
  panel.wide = false;
  panel.source = null;
  panel.artifactRun = null;
}

export function showAllArtifacts() { panel.artifactRun = null; }

export function resetView(defaultPrimary?: PrimaryTab) {
  if (defaultPrimary && !panel.userPickedTab) panel.primary = defaultPrimary;
  panel.tab = panel.primary;
  panel.file = null;
  panel.artifact = null;
  panel.deep = false;
  panel.source = null;
  panel.row = null;
  panel.fromLink = false;
  panel.artifactRun = null;
}

let asked: { cid: string; agent: string; run: string } | null = null;
export const askFor = (cid: string, agent: string, run: string) => void (asked = { cid, agent, run });
export function takeAsked(cid: string) { const a = asked?.cid === cid ? asked : null; asked = null; return a; }
export function closePanel() { panel.open = false; savePanel(); }

export function openAgent(run: string, agent: string | null) { panel.open = true; panel.run = run; panel.agent = agent; panel.tab = agent ? 'agents' : panel.primary; }
export function backToConversation() { panel.agent = null; panel.run = null; panel.tab = 'overview'; panel.wide = false; }
