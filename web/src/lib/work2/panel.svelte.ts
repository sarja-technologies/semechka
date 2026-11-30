// The right-hand panel of a Work conversation: open or closed, which tab, how wide, and what is selected in it.
// Width, open state and tab are remembered per person in this browser (localStorage, wrapped: private windows and blocked
// storage simply start from the defaults).
import { app } from '../session.svelte';

export type Tab = 'agents' | 'files' | 'terminal' | 'browser' | 'artifacts' | 'sources';
export const TABS: { id: Tab; label: string; icon: string }[] = [
  { id: 'agents', label: 'Agents', icon: 'network' },
  { id: 'files', label: 'Files', icon: 'folder' },
  { id: 'terminal', label: 'Terminal', icon: 'terminal' },
  { id: 'browser', label: 'Browser', icon: 'globe' },
  { id: 'artifacts', label: 'Artifacts', icon: 'file' },
  { id: 'sources', label: 'Sources', icon: 'link' }
];
export const PANEL_MIN = 320, PANEL_MAX = 760, PANEL_DEFAULT = 420;

export const panel = $state({
  open: false,
  tab: 'agents' as Tab,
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
  run: null as string | null
});

const key = () => `sem.work2.panel.${app.me?.user?.id ?? 'anon'}`;
let loadedFor = '';
export function loadPanel() {
  const k = key();
  if (loadedFor === k) return;
  loadedFor = k;
  try {
    const v = JSON.parse(localStorage.getItem(k) ?? 'null');
    if (v && typeof v === 'object') {
      if (typeof v.width === 'number') panel.width = clampWidth(v.width);
      if (typeof v.open === 'boolean') panel.open = v.open;
      if (typeof v.showThoughts === 'boolean') panel.thinking = v.showThoughts;   // an older `thinking` value is not read
      if (TABS.some((t) => t.id === v.tab)) panel.tab = v.tab;
    }
  } catch { /* storage unavailable or unreadable: defaults */ }
}
/** What is stored for this person, so a save writes only its own fields and keeps the rest (the sidebar saves on pages where
 *  no conversation, and so no loadPanel, has run). */
function stored(): Record<string, unknown> {
  try { const v = JSON.parse(localStorage.getItem(key()) ?? 'null'); return v && typeof v === 'object' ? v : {}; } catch { return {}; }
}
export function savePanel() {
  // the older keys (`thinking`, `sideThinking`) are dropped: they are not read any more
  const { thinking: _old, sideThinking: _sideOld, ...rest } = stored() as Record<string, unknown>;
  try { localStorage.setItem(key(), JSON.stringify({ ...rest, width: panel.width, open: panel.open, tab: panel.tab, showThoughts: panel.thinking })); } catch { /* storage unavailable */ }
}
export const clampWidth = (w: number) => Math.round(Math.max(PANEL_MIN, Math.min(PANEL_MAX, w)));

export function showTab(t: Tab, sel: Partial<Pick<typeof panel, 'agent' | 'source' | 'artifact' | 'file' | 'run'>> = {}) {
  panel.tab = t; panel.open = true;
  Object.assign(panel, sel);
  savePanel();
}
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
