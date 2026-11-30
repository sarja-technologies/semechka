// The right-hand panel of a Work conversation: open or closed, which view (null = the list), how wide, and what is selected.
// Width, open state and thinking are remembered per person in this browser (localStorage, wrapped: private windows and blocked
// storage simply start from the defaults). The view is not remembered: the panel always opens on its list.
import { app } from '../session.svelte';
import { readSaved } from './sidebar.ts';

/** The full views the panel can show. `null` is the list; 'agents' is the list with its Agents section in view. */
export type Tab = 'agents' | 'files' | 'terminal' | 'browser' | 'artifacts' | 'sources';
export const VIEW_TITLE: Record<Tab, string> = { agents: 'Agents', files: 'Files', terminal: 'Terminal', browser: 'Browser', artifacts: 'Artifacts', sources: 'Sources' };
export const PANEL_MIN = 320, PANEL_MAX = 760, PANEL_DEFAULT = 420;

export const panel = $state({
  open: false,
  /** the full view, or null for the list */
  tab: null as Tab | null,
  width: PANEL_DEFAULT,
  /** whether thinking is shown in the main column: the conversation's orchestrator and every agent's chat. The sidebars and the
   *  panel never show thinking. Saved as `showThoughts`; shown by default. */
  thinking: true,
  /** the agent whose steps and live output are shown */
  agent: null as string | null,
  /** the source to scroll to and mark in Sources */
  source: null as number | null,
  artifact: null as string | null,
  file: null as string | null,
  /** the run the panel shows (a citation of an older answer opens that run's sources); null = the conversation's latest */
  run: null as string | null,
  /** the open file or artifact came from a full list (Show all), so Back returns to that list rather than to the list */
  deep: false,
  /** the row that opened the current view; Back returns the focus to it */
  row: null as string | null,
  /** a link chose the view before the panel was open: the opening keeps it instead of showing the list */
  fromLink: false,
  /** the run an answer's Files link limits Artifacts to; not the chat's run (`run`). null = every run of the chat */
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
    if (s.width != null) panel.width = clampWidth(s.width);
    if (s.open != null) panel.open = s.open;
    if (v && typeof v === 'object' && typeof v.showThoughts === 'boolean') panel.thinking = v.showThoughts;   // an older `thinking` value is not read
  } catch { /* storage unavailable or unreadable: defaults */ }
}
/** What is stored for this person, so a save writes only its own fields and keeps the rest (the sidebar saves on pages where
 *  no conversation, and so no loadPanel, has run). */
function stored(): Record<string, unknown> {
  try { const v = JSON.parse(localStorage.getItem(key()) ?? 'null'); return v && typeof v === 'object' ? v : {}; } catch { return {}; }
}
export function savePanel() {
  // the older keys (`thinking`, `sideThinking`) and the old saved view (`tab`) are dropped: they are not read any more
  const { thinking: _old, sideThinking: _sideOld, tab: _tab, ...rest } = stored() as Record<string, unknown>;
  try { localStorage.setItem(key(), JSON.stringify({ ...rest, width: panel.width, open: panel.open, showThoughts: panel.thinking })); } catch { /* storage unavailable */ }
}
export const clampWidth = (w: number) => Math.round(Math.max(PANEL_MIN, Math.min(PANEL_MAX, w)));

/** Shows a full view (or, for 'agents', the list at its Agents section). `row` names the row the person opened it from. */
export function showTab(t: Tab, sel: Partial<Pick<typeof panel, 'agent' | 'source' | 'artifact' | 'file' | 'run' | 'deep' | 'row'>> = {}) {
  if (!panel.open) panel.fromLink = true;   // a closed panel opens on what the link chose; an open one shows it now
  panel.tab = t; panel.open = true; panel.deep = false; panel.row = null;
  const { run, ...rest } = sel;
  // Artifacts opened with a run (an answer's Files link) are limited to that run; the chat's run does not change
  if (t === 'artifacts') panel.artifactRun = run ?? null;
  else if (run !== undefined) panel.run = run;
  Object.assign(panel, rest);
  savePanel();
}
/** Back, one level: from a file to the Files tree (wherever the file was opened from), from an artifact opened from its list to that
 *  list; otherwise to the list of the panel. */
export function backOne() {
  // a file always goes back to the tree it belongs to: the tree is the Files view, and the list is one level above it
  if (panel.tab === 'files' && panel.file) { panel.file = null; panel.deep = false; return; }
  const onItem = panel.tab === 'artifacts' ? panel.artifact : null;
  if (onItem && panel.deep) {
    if (panel.tab === 'files') panel.file = null; else panel.artifact = null;
    panel.deep = false;
    return;
  }
  panel.tab = null; panel.file = null; panel.artifact = null; panel.deep = false; panel.source = null; panel.artifactRun = null;
}
/** Artifacts of every run again ("Show all artifacts"). */
export function showAllArtifacts() { panel.artifactRun = null; }
/** The list, with nothing open. */
export function resetView() { panel.tab = null; panel.file = null; panel.artifact = null; panel.deep = false; panel.source = null; panel.row = null; panel.fromLink = false; panel.artifactRun = null; }
/** An agent picked in the sidebar that works in another conversation: shown once that conversation has opened. */
let asked: { cid: string; agent: string; run: string } | null = null;
export const askFor = (cid: string, agent: string, run: string) => void (asked = { cid, agent, run });
export function takeAsked(cid: string) { const a = asked?.cid === cid ? asked : null; asked = null; return a; }
export function closePanel() { panel.open = false; savePanel(); }

/** Opens an agent's chat in the main column (the panel may stay closed). The orchestrator is the normal conversation, so
 *  choosing it shows the conversation again; an agent of another run in this conversation is opened in that run. */
export function openAgent(run: string, agent: string | null) { panel.run = run; panel.agent = agent; }
/** Back to the normal conversation (the composer's messages go to the orchestrator and do this too). */
export function backToConversation() { panel.agent = null; panel.run = null; }
