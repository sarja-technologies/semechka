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
  /** what the agents think is shown; hidden, the conversation lists the agents and what each one does */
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
      if (typeof v.thinking === 'boolean') panel.thinking = v.thinking;
      if (TABS.some((t) => t.id === v.tab)) panel.tab = v.tab;
    }
  } catch { /* storage unavailable or unreadable: defaults */ }
}
export function savePanel() {
  try { localStorage.setItem(key(), JSON.stringify({ width: panel.width, open: panel.open, tab: panel.tab, thinking: panel.thinking })); } catch { /* storage unavailable */ }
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
