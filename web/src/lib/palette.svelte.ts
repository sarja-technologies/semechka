// Universal Ctrl+Space Spotlight Command Centre registry & helpers.
// Contributes synchronous local commands (quick settings, navigation, Work, actions, session),
// fuzzy + token-order matching, per-user recent actions persistence, org policy checks,
// and canonical /api/search routing for both plural and singular hit kinds.
import { goto } from '$app/navigation';
import { app, can, loadMe, logout } from './session.svelte';
import { patch, post, ApiError } from './api';
import { primaryNav, secondaryNav } from './nav';
import { ADMIN_PAGES } from './components/admin/util';
import { toast } from './toast.svelte';
import { gate } from './work2/gate.svelte';
import { panel, savePanel } from './work2/panel.svelte';
import { fileIcon, iconOfArtifact } from './work2/format';
import { clearPersonalisationPreview } from './theme/personalise';
import { THEME_LABELS } from './theme/theme';
import type { UniversalSearchHit } from './work2/client';

export type PaletteViewId =
  | 'theme'
  | 'accent_color'
  | 'chat_bg'
  | 'message_colors'
  | 'layout_typography'
  | 'default_model'
  | 'default_permission_mode'
  | 'default_reasoning'
  | 'default_research_depth'
  | 'plugins'
  | 'notifications'
  | 'shortcuts'
  | 'reset_prefs';

export type SearchHit = UniversalSearchHit & {
  subtype?: string;
  meta?: Record<string, unknown>;
};

export type Command = {
  id: string;
  group: string;
  label: string;
  hint?: string;
  keywords?: string;
  icon?: string;
  badge?: string;
  locked?: boolean;
  swatch?: string;
  view?: PaletteViewId;
  keepsOpen?: boolean;
  run: () => void | Promise<void>;
};

export type Source = {
  id: string;
  commands?: () => Command[];
  search?: (q: string, signal: AbortSignal) => Promise<Command[]>;
};

export type RecentAction = {
  id: string;
  label: string;
  group: string;
  icon: string;
  subtitle?: string;
  kind: 'command' | 'href' | 'view';
  href?: string;
  view?: PaletteViewId;
  ts: number;
};

export const palette = $state<{ open: boolean; view: PaletteViewId | null }>({
  open: false,
  view: null
});

const sources: Source[] = [];

export function registerSource(s: Source) {
  const i = sources.findIndex((x) => x.id === s.id);
  if (i >= 0) sources[i] = s;
  else sources.push(s);
}

export const openPalette = () => {
  palette.view = null;
  palette.open = true;
};

export const openPaletteView = (view: PaletteViewId) => {
  palette.view = view;
  palette.open = true;
};

export const allCommands = () => sources.flatMap((s) => s.commands?.() ?? []);
export const searchers = () => sources.filter((s) => s.search);

export const SPOTLIGHT_SHORTCUTS = [
  { id: 'Ctrl+Space', label: 'Ctrl + Space' },
  { id: 'Alt+Space', label: 'Alt + Space' },
  { id: 'Ctrl+Shift+Space', label: 'Ctrl + Shift + Space' },
  { id: 'Ctrl+K', label: 'Ctrl / Cmd + K' },
  { id: 'Meta+Space', label: 'Super / Cmd + Space' }
] as const;

export const SHORTCUT_RX =
  /^(?:Ctrl|Alt|Meta)(?:\+(?:Shift|Alt))?\+(?:Space|Enter|Tab|Slash|Period|Comma|Backslash|[A-Z0-9]|F(?:[1-9]|1[0-2])|[/\\.,])$/;

export const DEFAULT_SHORTCUTS: Record<string, string> = {
  spotlight: 'Ctrl+Space',
  new_chat: 'Ctrl+Shift+O',
  new_work: 'Ctrl+Shift+W',
  toggle_sidebar: 'Ctrl+Shift+S',
  toggle_panel: 'Ctrl+Shift+P',
  mode_switch: 'Ctrl+M'
};

export const SHORTCUT_ACTION_META: { key: string; label: string; hint: string }[] = [
  { key: 'spotlight', label: 'Spotlight Command Centre', hint: 'Open search and quick settings' },
  { key: 'new_chat', label: 'New Chat conversation', hint: 'Start a fresh chat thread' },
  { key: 'new_work', label: 'New Work conversation', hint: 'Start a fresh Work task' },
  { key: 'toggle_sidebar', label: 'Toggle sidebar', hint: 'Show or collapse the sidebar' },
  { key: 'toggle_panel', label: 'Toggle Work panel', hint: 'Show or hide outputs and sources' },
  { key: 'mode_switch', label: 'Switch Chat / Work mode', hint: 'Toggle between Chat and Work' }
];

export const NOTIFICATION_META: { key: string; label: string; hint: string }[] = [
  { key: 'work_complete', label: 'Work run completed', hint: 'Notify when an autonomous run finishes' },
  { key: 'approvals', label: 'Approval requests', hint: 'Alert when Work pauses for confirmation' },
  { key: 'errors', label: 'Errors & failures', hint: 'Notify on failed runs or tool errors' },
  { key: 'sound', label: 'Notification sound', hint: 'Play a subtle chime on alerts' },
  { key: 'desktop', label: 'Desktop notifications', hint: 'Use browser notifications when tabbed away' }
];

export const PERMISSION_MODE_META: { id: 'ask' | 'auto' | 'full'; label: string; hint: string }[] = [
  { id: 'ask', label: 'Ask before acting', hint: 'Confirm file edits, commands and browser actions' },
  { id: 'auto', label: 'Auto-approve safe tools', hint: 'Run workspace edits automatically; confirm risky tools' },
  { id: 'full', label: 'Full workspace autonomy', hint: 'Execute enabled tools without per-step prompts' }
];

export const REASONING_LEVEL_META: { id: string; label: string; hint: string }[] = [
  { id: 'default', label: 'Default', hint: 'Use the model default reasoning behaviour' },
  { id: 'low', label: 'Light', hint: 'Brief reasoning for quick responses' },
  { id: 'medium', label: 'Medium', hint: 'Balanced reasoning depth and speed' },
  { id: 'high', label: 'High', hint: 'Deep reasoning for complex problems' },
  { id: 'xhigh', label: 'Extra High', hint: 'Extended thinking budget where supported' },
  { id: 'max', label: 'Max', hint: 'Maximum reasoning effort available' },
  { id: 'on', label: 'On', hint: 'Enable reasoning for toggle models' },
  { id: 'off', label: 'Off', hint: 'Respond directly without extended thinking' }
];

export const RESEARCH_DEPTH_META: { id: 'quick' | 'standard' | 'deep'; label: string; hint: string }[] = [
  { id: 'quick', label: 'Quick', hint: 'Fast lookup with fewer sources' },
  { id: 'standard', label: 'Standard', hint: 'Balanced multi-source synthesis' },
  { id: 'deep', label: 'Deep', hint: 'Thorough research and cross-referencing' }
];

export const TOOL_OPTION_META: { id: string; label: string }[] = [
  { id: 'web_search', label: 'Web search' },
  { id: 'web_fetch', label: 'Web page fetch' },
  { id: 'browser', label: 'Interactive browser' },
  { id: 'files', label: 'Workspace files' },
  { id: 'terminal', label: 'Terminal commands' },
  { id: 'image_gen', label: 'Image generation' },
  { id: 'python', label: 'Python sandbox' }
];

export const PREF_HIT_TO_VIEW: Record<string, PaletteViewId> = {
  'pref:theme': 'theme',
  'pref:accent': 'accent_color',
  'pref:background': 'chat_bg',
  'pref:messages': 'message_colors',
  'pref:layout': 'layout_typography',
  'pref:density': 'layout_typography',
  'pref:landing_mode': 'layout_typography',
  'pref:default_model': 'default_model',
  'pref:permission_mode': 'default_permission_mode',
  'pref:reasoning': 'default_reasoning',
  'pref:notifications': 'notifications',
  'pref:shortcuts': 'shortcuts',
  'pref:spotlight_shortcut': 'shortcuts',
  'pref:reset': 'reset_prefs'
};

export function configuredSpotlightShortcut(): string {
  return (
    app.me?.ui?.personalisation?.resolved?.shortcuts?.spotlight ??
    app.me?.user?.prefs?.spotlight_shortcut ??
    'Ctrl+Space'
  );
}

/** Matches either the user's configured Spotlight shortcut or secondary Ctrl/Cmd+K. */
export function matchesSpotlightShortcut(e: KeyboardEvent, shortcut = configuredSpotlightShortcut()): boolean {
  if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === 'k') {
    return true;
  }
  const isSpace = e.code === 'Space' || e.key === ' ';
  switch (shortcut) {
    case 'Ctrl+Space':
      return isSpace && e.ctrlKey && !e.shiftKey && !e.altKey && !e.metaKey;
    case 'Alt+Space':
      return isSpace && e.altKey && !e.ctrlKey && !e.shiftKey && !e.metaKey;
    case 'Ctrl+Shift+Space':
      return isSpace && e.ctrlKey && e.shiftKey && !e.altKey && !e.metaKey;
    case 'Meta+Space':
      return isSpace && e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey;
    case 'Ctrl+K':
      return false;
    default:
      return isSpace && e.ctrlKey && !e.shiftKey && !e.altKey && !e.metaKey;
  }
}

const THEMES: [string, string][] = [
  ['light', 'Light'],
  ['dark', 'Dark'],
  ['graphite', 'Graphite (dark grey)'],
  ['custom', 'Custom (your organisation)'],
  ['system', 'Match device']
];

export function personalisationPolicies(): Record<string, any> {
  return app.me?.ui?.personalisation?.policies ?? {};
}

export function personalisationResolved(): Record<string, any> {
  return app.me?.ui?.personalisation?.resolved ?? {};
}

export async function updateUserPrefs(body: Record<string, unknown>, okMessage?: string): Promise<void> {
  await patch('/api/me', body);
  clearPersonalisationPreview();
  await loadMe();
  if (okMessage) toast(okMessage);
}

export async function resetUserPrefs(keys?: string[], okMessage = 'Personalisation reset to defaults.'): Promise<void> {
  await post('/api/me/prefs/reset', keys?.length ? { keys } : {});
  if (!keys || keys.includes('sidebar_width')) {
    try {
      localStorage.removeItem('sem.sidebar.w');
    } catch {
      /* storage unavailable */
    }
  }
  clearPersonalisationPreview();
  await loadMe();
  toast(okMessage);
}

async function setPref(body: Record<string, unknown>, okMessage?: string) {
  try {
    await updateUserPrefs(body, okMessage);
  } catch (e) {
    const msg = e instanceof ApiError ? e.message : 'Could not save that preference.';
    toast(msg, 'bad');
  }
}

let cacheUser = '';
let settingsCache: { id: string; label: string; category: string }[] | null = null;
const searchCache = new Map<string, { ts: number; data: unknown }>();

export function clearPaletteCaches() {
  settingsCache = null;
  searchCache.clear();
}

export function syncPaletteUser(): string {
  const uid = app.me?.user?.id ?? '';
  if (uid !== cacheUser) {
    cacheUser = uid;
    clearPaletteCaches();
  }
  return uid;
}

export function getCachedSearch<T>(key: string, maxAgeMs = 15_000): T | null {
  syncPaletteUser();
  const hit = searchCache.get(key);
  if (!hit) return null;
  if (Date.now() - hit.ts > maxAgeMs) {
    searchCache.delete(key);
    return null;
  }
  return hit.data as T;
}

export function setCachedSearch(key: string, data: unknown) {
  syncPaletteUser();
  if (searchCache.size >= 32) {
    const first = searchCache.keys().next().value;
    if (first !== undefined) searchCache.delete(first);
  }
  searchCache.set(key, { ts: Date.now(), data });
}

const MAX_RECENT = 6;

function recentStorageKey(): string | null {
  const uid = app.me?.user?.id;
  return uid ? `sem.palette.recent.${uid}` : null;
}

export function getRecentActions(): RecentAction[] {
  const key = recentStorageKey();
  if (!key || typeof localStorage === 'undefined') return [];
  try {
    const raw = localStorage.getItem(key);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter((x) => x && typeof x.id === 'string' && typeof x.label === 'string')
      .slice(0, MAX_RECENT);
  } catch {
    return [];
  }
}

export function recordRecentAction(entry: Omit<RecentAction, 'ts'>) {
  const key = recentStorageKey();
  if (!key || typeof localStorage === 'undefined') return;
  try {
    const prev = getRecentActions().filter((x) => x.id !== entry.id);
    const next: RecentAction[] = [{ ...entry, ts: Date.now() }, ...prev].slice(0, MAX_RECENT);
    localStorage.setItem(key, JSON.stringify(next));
  } catch {
    /* storage unavailable */
  }
}

function stripPrefix(id: string, prefix: string): string {
  return id.startsWith(prefix) ? id.slice(prefix.length) : id;
}

export function resolveSearchHref(hit: SearchHit): string {
  const k = hit.kind;
  const sub = hit.subtype ?? '';
  const isWork = sub === 'work' || k === 'work' || k === 'work_message';

  if (k === 'chat' || (k === 'conversations' && !isWork)) {
    const cid = hit.conversation_id ?? stripPrefix(hit.id, 'conv:');
    if (cid) return `/chat/${encodeURIComponent(cid)}`;
  }
  if (k === 'chat_message' || (k === 'messages' && !isWork)) {
    const cid = hit.conversation_id;
    if (cid) return `/chat/${encodeURIComponent(cid)}${hit.message_id ? `?m=${encodeURIComponent(hit.message_id)}` : ''}`;
  }
  if (k === 'work' || (k === 'conversations' && isWork)) {
    if (hit.href && hit.href.startsWith('/work?session=')) return hit.href;
    const cid = hit.conversation_id ?? stripPrefix(stripPrefix(hit.id, 'wconv:'), 'wsess:');
    if (cid) return `/work/c/${encodeURIComponent(cid)}`;
  }
  if (k === 'work_message' || (k === 'messages' && isWork)) {
    if (hit.href && hit.href.startsWith('/work?session=')) return hit.href;
    if (hit.conversation_id) {
      return `/work/c/${encodeURIComponent(hit.conversation_id)}${hit.message_id ? `?m=${encodeURIComponent(hit.message_id)}` : ''}`;
    }
  }
  if (k === 'project' || k === 'projects') {
    const pid = hit.project_id ?? stripPrefix(hit.id, 'proj:');
    if (pid) return `/work/p/${encodeURIComponent(pid)}`;
  }
  if (k === 'artifact' || k === 'artifacts') {
    if (hit.href) return hit.href;
    const aid = hit.artifact_id ?? stripPrefix(stripPrefix(hit.id, 'art:'), 'lart:');
    if (hit.conversation_id) {
      return `/work/c/${encodeURIComponent(hit.conversation_id)}?artifact=${encodeURIComponent(aid)}`;
    }
    if (hit.project_id) {
      return `/work/p/${encodeURIComponent(hit.project_id)}?artifact=${encodeURIComponent(aid)}`;
    }
    return `/work?artifact=${encodeURIComponent(aid)}`;
  }
  if (k === 'knowledge') {
    if (hit.href) return hit.href;
    if (hit.project_id) return `/work/p/${encodeURIComponent(hit.project_id)}`;
    return '/work';
  }
  return hit.href || '/';
}

function extractPathAndMime(hit: SearchHit): { path: string; mime: string } {
  const meta = hit.meta ?? {};
  let path =
    typeof meta.workspace_path === 'string'
      ? meta.workspace_path
      : typeof meta.path === 'string'
        ? meta.path
        : hit.title || '';
  let mime = typeof meta.mime === 'string' ? meta.mime : '';
  if (hit.subtitle) {
    const parts = hit.subtitle.split('·').map((s) => s.trim()).filter(Boolean);
    for (const part of parts) {
      if (!mime && part.includes('/')) mime = part;
      else if (part.includes('.') && !part.includes(' ')) path = part;
    }
    if (!mime) {
      const lower = parts.map((p) => p.toLowerCase());
      if (lower.includes('pdf')) mime = 'application/pdf';
      else if (lower.includes('csv')) mime = 'text/csv';
      else if (lower.includes('markdown')) mime = 'text/markdown';
      else if (lower.includes('html')) mime = 'text/html';
      else if (lower.includes('json')) mime = 'application/json';
      else if (lower.includes('xlsx') && !path.includes('.')) path = `${path}.xlsx`;
      else if (lower.includes('docx') && !path.includes('.')) path = `${path}.docx`;
      else if (lower.includes('pptx') && !path.includes('.')) path = `${path}.pptx`;
    }
  }
  return { path, mime };
}

export function hitIconOf(hit: SearchHit): string {
  const k = hit.kind;
  const sub = hit.subtype ?? '';
  switch (k) {
    case 'chat':
    case 'chat_message':
      return 'chat';
    case 'work':
    case 'work_message':
      return 'work';
    case 'conversations':
    case 'messages':
      return sub === 'work' ? 'work' : 'chat';
    case 'project':
    case 'projects':
      return 'folder';
    case 'artifact':
    case 'artifacts': {
      const { path, mime } = extractPathAndMime(hit);
      return iconOfArtifact({
        kind: sub === 'artifact' ? undefined : sub,
        workspace_path: path,
        title: hit.title,
        mime
      });
    }
    case 'file':
    case 'files': {
      if (sub === 'media:image') return 'image';
      if (sub === 'media:video') return 'video';
      if (sub === 'media:audio') return 'audio';
      const { path, mime } = extractPathAndMime(hit);
      return fileIcon(path || hit.title || '', 'file', mime);
    }
    case 'library':
      return 'library';
    case 'knowledge':
      return 'knowledge';
    case 'model':
    case 'models':
      return 'cpu';
    case 'plugin':
    case 'plugins':
      return 'plugin';
    case 'setting':
    case 'settings':
      return sub === 'user_pref' ? 'sliders' : 'settings';
    default:
      return 'search';
  }
}

export function hitBadgeOf(hit: SearchHit): string {
  const k = hit.kind;
  const sub = hit.subtype ?? '';
  switch (k) {
    case 'chat':
      return 'Chat';
    case 'chat_message':
      return 'Chat message';
    case 'work':
      return 'Work';
    case 'work_message':
      return 'Work message';
    case 'conversations':
      return sub === 'work' ? 'Work' : sub === 'code' ? 'Code' : 'Chat';
    case 'messages':
      return sub === 'work' ? 'Work message' : 'Chat message';
    case 'project':
    case 'projects':
      return 'Project';
    case 'artifact':
    case 'artifacts':
      return 'Artifact';
    case 'file':
    case 'files':
      if (sub === 'ws_file') return 'Workspace file';
      if (sub.startsWith('media:')) return 'Media';
      return 'File';
    case 'library':
      return 'Library';
    case 'knowledge':
      if (sub.startsWith('work_memory')) return 'Memory';
      if (sub === 'work_finding') return 'Finding';
      return 'Knowledge';
    case 'model':
    case 'models':
      return 'Model';
    case 'plugin':
    case 'plugins':
      if (sub === 'mcp_server') return 'MCP';
      if (sub === 'skill') return 'Skill';
      return 'Plugin';
    case 'setting':
    case 'settings':
      return sub === 'user_pref' ? 'Quick setting' : 'Admin setting';
    default:
      return k;
  }
}

export function hitGroupOf(hit: SearchHit): string {
  const k = hit.kind;
  const sub = hit.subtype ?? '';
  switch (k) {
    case 'chat':
    case 'work':
    case 'chat_message':
    case 'work_message':
    case 'conversations':
    case 'messages':
      return 'Conversations';
    case 'project':
    case 'projects':
      return 'Projects';
    case 'artifact':
    case 'artifacts':
    case 'file':
    case 'files':
    case 'library':
      return 'Files & Artifacts';
    case 'knowledge':
      return 'Knowledge';
    case 'model':
    case 'models':
      return 'Models';
    case 'plugin':
    case 'plugins':
      return 'Plugins';
    case 'setting':
    case 'settings':
      return sub === 'user_pref' ? 'Quick settings' : 'Admin settings';
    default:
      return 'Results';
  }
}

export function matchesHitFilter(hit: SearchHit, f: string): boolean {
  const k = hit.kind;
  const sub = hit.subtype ?? '';
  switch (f) {
    case 'all':
      return true;
    case 'chats':
      return k === 'chat' || (k === 'conversations' && sub !== 'work');
    case 'work':
      return k === 'work' || (k === 'conversations' && sub === 'work');
    case 'messages':
      return k === 'messages' || k === 'chat_message' || k === 'work_message';
    case 'projects':
      return k === 'projects' || k === 'project';
    case 'artifacts':
      return k === 'artifacts' || k === 'artifact';
    case 'files':
      return k === 'files' || k === 'file' || k === 'library';
    case 'knowledge':
      return k === 'knowledge';
    case 'models':
      return k === 'models' || k === 'model';
    case 'plugins':
      return k === 'plugins' || k === 'plugin';
    case 'settings':
      return k === 'settings' || k === 'setting';
    default:
      return true;
  }
}

function normSpell(s: string): string {
  return s.toLowerCase().replace(/\bcolour(s?)\b/g, 'color$1');
}

function isWordSubsequence(needle: string, word: string): boolean {
  if (needle.length < 3 || word.length > needle.length + 3) return false;
  if (word[0] !== needle[0]) return false;
  let i = 0;
  for (let j = 0; j < word.length && i < needle.length; j++) {
    if (word[j] === needle[i]) i++;
  }
  return i === needle.length;
}

function editDist1(a: string, b: string): boolean {
  if (a.length < 4 || Math.abs(a.length - b.length) > 1) return false;
  let i = 0;
  let j = 0;
  let diffs = 0;
  while (i < a.length && j < b.length) {
    if (a[i] === b[j]) {
      i++;
      j++;
    } else {
      diffs++;
      if (diffs > 1) return false;
      if (a.length > b.length) i++;
      else if (b.length > a.length) j++;
      else {
        i++;
        j++;
      }
    }
  }
  if (i < a.length || j < b.length) diffs++;
  return diffs <= 1;
}

function tokensInOrder(text: string, tokens: string[]): boolean {
  let pos = 0;
  for (const tok of tokens) {
    const idx = text.indexOf(tok, pos);
    if (idx < 0) return false;
    pos = idx + tok.length;
  }
  return true;
}

/** Score a command against a query with exact, ordered-token, synonym, and safe word-fuzzy matching. */
export function scoreCommandMatch(cmd: Command, rawQuery: string): number {
  const q = normSpell(rawQuery.trim());
  if (!q) return 1;
  const tokens = q.split(/[\s:]+/).filter(Boolean);
  if (!tokens.length) return 1;

  const lbl = normSpell(cmd.label);
  const hint = normSpell(cmd.hint ?? '');
  const kw = normSpell(cmd.keywords ?? '');
  const grp = normSpell(cmd.group);
  const hay = `${lbl} ${hint} ${kw} ${grp}`;
  const hayWords = hay.split(/[^a-z0-9]+/).filter(Boolean);
  const lblWords = lbl.split(/[^a-z0-9]+/).filter(Boolean);

  if (lbl === q) return 1000;
  if (lbl.startsWith(q)) return 700;
  if (lbl.includes(q)) return 520;

  // All tokens present as substrings across label / hint / keywords / group
  const allExactSub = tokens.every((t) => hay.includes(t));
  if (allExactSub) {
    let score = 150;
    if (tokens.every((t) => lbl.includes(t))) {
      score += tokensInOrder(lbl, tokens) ? 260 : 180;
    } else {
      const lblHits = tokens.filter((t) => lbl.includes(t)).length;
      score += lblHits * 45;
      if (tokensInOrder(hay, tokens)) score += 40;
    }
    if (tokens.every((t) => lblWords.some((w) => w.startsWith(t)))) score += 60;
    return score;
  }

  // Word-level fuzzy fallback (typo tolerance or prefix-anchored subsequence on words, never across whole strings)
  let fuzzyScore = 0;
  for (const t of tokens) {
    if (hay.includes(t)) {
      fuzzyScore += lbl.includes(t) ? 55 : 30;
      continue;
    }
    const wordHit = hayWords.some((w) => editDist1(t, w) || isWordSubsequence(t, w));
    if (!wordHit) return 0;
    fuzzyScore += lblWords.some((w) => editDist1(t, w) || isWordSubsequence(t, w)) ? 28 : 16;
  }
  return fuzzyScore;
}

function quickSettingEffective(id: PaletteViewId): { badge: string; locked: boolean; swatch?: string } {
  const pol = personalisationPolicies();
  const res = personalisationResolved();

  switch (id) {
    case 'theme': {
      const t = res.theme || app.themePref || 'light';
      return {
        badge: THEME_LABELS[t] ?? t,
        locked: pol.theme === false
      };
    }
    case 'accent_color': {
      const hex = res.accent_color;
      return {
        badge: hex || 'Default',
        locked: pol.accent === false,
        swatch: hex || undefined
      };
    }
    case 'chat_bg': {
      const img = res.chat_bg_image || '';
      let badge = 'Default';
      if (img.startsWith('preset:')) {
        const name = String(img).slice(7).replace(/-/g, ' ');
        badge = name.replace(/\b\w/g, (c: string) => c.toUpperCase());
      } else if (img) {
        badge = 'Custom image';
      } else if (res.chat_bg_color) {
        badge = res.chat_bg_color;
      }
      return {
        badge,
        locked: pol.background === false && pol.background_image === false,
        swatch: !img && res.chat_bg_color ? res.chat_bg_color : undefined
      };
    }
    case 'message_colors': {
      const align = res.user_align === 'left' ? 'Left' : 'Right';
      const asst =
        res.assistant_appearance === 'card'
          ? 'Card'
          : res.assistant_appearance === 'tinted'
            ? 'Tinted'
            : 'Flat';
      return {
        badge: `${align} · ${asst}`,
        locked: pol.accent === false,
        swatch: res.user_bubble_color || undefined
      };
    }
    case 'layout_typography': {
      const dens = res.density === 'compact' ? 'Compact' : 'Comfortable';
      const fs = res.font_size ?? 14;
      return {
        badge: `${dens} · ${fs}px`,
        locked: pol.typography === false && pol.landing_mode === false
      };
    }
    case 'default_model': {
      const cm = res.default_model_chat;
      const wm = res.default_model_work;
      return {
        badge: cm || wm ? 'Custom' : 'Org default',
        locked: pol.model_defaults === false
      };
    }
    case 'default_permission_mode': {
      const m = res.default_permission_mode || 'ask';
      const label = m === 'full' ? 'Full' : m === 'auto' ? 'Auto' : 'Ask';
      return {
        badge: label,
        locked: pol.work_defaults === false
      };
    }
    case 'default_reasoning': {
      const r = res.default_reasoning;
      const found = REASONING_LEVEL_META.find((x) => x.id === r);
      return {
        badge: found ? found.label : 'Org default',
        locked: pol.work_defaults === false
      };
    }
    case 'default_research_depth': {
      const d = res.default_research_depth || 'standard';
      const label = d === 'deep' ? 'Deep' : d === 'quick' ? 'Quick' : 'Standard';
      return {
        badge: label,
        locked: pol.work_defaults === false
      };
    }
    case 'plugins': {
      const disabled = (res.default_disabled_tools as string[] | undefined)?.length ?? 0;
      return {
        badge: disabled ? `${disabled} muted` : 'Active',
        locked: false
      };
    }
    case 'notifications': {
      const n = (res.notifications ?? {}) as Record<string, boolean>;
      const active = NOTIFICATION_META.filter((x) => !!n[x.key]).length;
      return {
        badge: `${active} active`,
        locked: false
      };
    }
    case 'shortcuts':
      return {
        badge: configuredSpotlightShortcut(),
        locked: false
      };
    case 'reset_prefs':
      return {
        badge: 'Defaults',
        locked: false
      };
  }
}

registerSource({
  id: 'quick-settings',
  commands: () => {
    if (!app.me) return [];
    const out: Command[] = [];
    const workOn = gate.enabled;

    const addQS = (
      id: string,
      view: PaletteViewId,
      label: string,
      hint: string,
      icon: string,
      keywords: string
    ) => {
      const st = quickSettingEffective(view);
      out.push({
        id,
        group: 'Quick settings',
        label,
        hint,
        keywords,
        icon,
        badge: st.badge,
        locked: st.locked,
        swatch: st.swatch,
        view,
        keepsOpen: true,
        run: () => {
          palette.view = view;
        }
      });
    };

    addQS(
      'qs:theme',
      'theme',
      'Theme',
      'Switch Light, Dark, Graphite, Custom or System',
      'palette',
      'appearance color scheme mode system'
    );
    addQS(
      'qs:accent',
      'accent_color',
      'Accent colour',
      'Pick a WCAG-safe accent swatch or custom hex',
      'palette',
      'accent color colour highlight swatch hex button'
    );
    addQS(
      'qs:bg',
      'chat_bg',
      'Chat background',
      'Choose background texture, surface colour, or image',
      'image',
      'background wallpaper texture pattern grid dots scrim upload color colour'
    );
    addQS(
      'qs:messages',
      'message_colors',
      'Message colours & alignment',
      'User bubble colour, alignment, and assistant card style',
      'chat',
      'user message bubble color colour align left right assistant card flat tinted'
    );
    addQS(
      'qs:layout',
      'layout_typography',
      'Layout & typography',
      'Density, font size, conversation width, reduced motion, landing mode, sidebar',
      'sliders',
      'density compact comfortable font size text conversation width narrow wide normal reduced motion animation landing mode home start page sidebar'
    );
    if (app.me.ui?.ui?.model_chooser !== false) {
      addQS(
        'qs:model',
        'default_model',
        'Default model',
        'Choose your personal default Chat or Work model',
        'cpu',
        'default model llm provider override'
      );
    }
    if (workOn) {
      addQS(
        'qs:perm',
        'default_permission_mode',
        'Default permission mode',
        'Choose Ask, Auto, or Full autonomy within org limits',
        'shield',
        'permission mode yolo ask auto full autonomy approval'
      );
      addQS(
        'qs:reasoning',
        'default_reasoning',
        'Reasoning effort',
        'Set default thinking and reasoning effort level',
        'bolt',
        'reasoning effort thinking depth light medium high max'
      );
      addQS(
        'qs:depth',
        'default_research_depth',
        'Research depth',
        'Choose Quick, Standard, or Deep research defaults',
        'globe',
        'research depth quick standard deep search'
      );
      addQS(
        'qs:plugins',
        'plugins',
        'Plugins & tools',
        'Inspect skills, MCP servers, and toggle default Work tools',
        'plugin',
        'plugins skills mcp tools capabilities disable enable'
      );
    }
    addQS(
      'qs:notif',
      'notifications',
      'Notifications',
      'Configure Work completion, approvals, errors, sound, desktop alerts',
      'info',
      'notifications alerts sound desktop chime'
    );
    addQS(
      'qs:shortcuts',
      'shortcuts',
      'Keyboard shortcuts',
      'Customise Spotlight, sidebar, panel, and mode hotkeys',
      'key',
      'keyboard shortcuts hotkeys keybinds spotlight'
    );
    addQS(
      'qs:reset',
      'reset_prefs',
      'Reset personalisation',
      'Restore appearance, layout, and preferences to defaults',
      'refresh',
      'reset personalisation preferences defaults clear'
    );

    return out;
  }
});

registerSource({
  id: 'navigate',
  commands: () => {
    if (!app.me) return [];
    const out: Command[] = [];
    for (const n of primaryNav(app.me.ui, { work: gate.enabled })) {
      out.push({
        id: `go:${n.id}`,
        group: 'Go to',
        label: n.label,
        icon: n.icon || (n.id === 'work' ? 'work' : n.id === 'experimental' ? 'sliders' : 'chat'),
        run: () => goto(n.href)
      });
    }
    const ops = app.me.ui?.operations ?? {};
    if (ops.image?.enabled || ops.video?.enabled || ops.openjutsu?.enabled) {
      out.push({
        id: 'go:exp:studio',
        group: 'Go to',
        label: 'OpenJutsu Studio',
        keywords: 'studio pictures videos replace',
        icon: 'video',
        run: () => goto('/openjutsu')
      });
    }
    if (ops.editor?.enabled) {
      out.push({
        id: 'go:exp:editor',
        group: 'Go to',
        label: 'Video Editor',
        keywords: 'timeline cut trim crop export',
        icon: 'film',
        run: () => goto('/editor')
      });
    }
    if (ops.studio3d?.enabled) {
      out.push({
        id: 'go:exp:studio3d',
        group: 'Go to',
        label: '3D Studio',
        keywords: '3d model mesh glb photogrammetry trellis hunyuan',
        icon: 'cube',
        run: () => goto('/studio3d')
      });
    }
    for (const n of secondaryNav(app.me.ui)) {
      out.push({
        id: `go:${n.id}`,
        group: 'Go to',
        label: n.label,
        icon: n.icon || n.id,
        run: () => goto(n.href)
      });
    }
    out.push({
      id: 'go:account',
      group: 'Go to',
      label: 'Account & security',
      keywords: 'account profile password mfa two-factor sessions export',
      icon: 'user',
      run: () => goto('/account')
    });
    if (can('admin.overview')) {
      for (const p of ADMIN_PAGES.filter((p) => can(p.perm))) {
        out.push({
          id: `go:admin:${p.href}`,
          group: 'Admin settings',
          label: p.label,
          icon: p.icon || 'settings',
          run: () => goto(p.href)
        });
      }
    }
    return out;
  }
});

registerSource({
  id: 'actions',
  commands: () => {
    if (!app.me) return [];
    const out: Command[] = [];
    const pol = personalisationPolicies();
    const chat = app.me.ui.modes?.chat?.enabled;
    if (chat) {
      out.push({
        id: 'act:new',
        group: 'Actions',
        label: 'New chat',
        keywords: 'start conversation',
        icon: 'chat',
        run: () => goto(`/chat?new=${Date.now()}`)
      });
      if (app.me.ui.composer?.ephemeral) {
        out.push({
          id: 'act:new-nosave',
          group: 'Actions',
          label: 'New no-save chat',
          hint: 'Nothing is stored',
          keywords: 'private ephemeral temporary',
          icon: 'lock',
          run: () => goto(`/chat?new=${Date.now()}&nosave=1`)
        });
      }
    }
    if (gate.enabled) {
      out.push({
        id: 'act:new-work',
        group: 'Work',
        label: 'New Work conversation',
        keywords: 'work agent files terminal task research',
        icon: 'work',
        run: () => goto(`/work?new=${Date.now()}`)
      });
      out.push({
        id: 'act:work-panel',
        group: 'Work',
        label: panel.open ? 'Hide Work right panel' : 'Show Work right panel',
        keywords: 'right panel outputs sources subagents sidebar',
        icon: 'panel',
        run: () => {
          panel.open = !panel.open;
          savePanel();
        }
      });
    }
    if (app.me.ui.theme?.user_choice) {
      for (const [v, label] of THEMES) {
        if (v === 'system' || app.me.ui.theme.choices.includes(v)) {
          out.push({
            id: `theme:${v}`,
            group: 'Quick settings',
            label: `Theme: ${label}`,
            keywords: `theme ${v} ${label.toLowerCase()} appearance`,
            icon: 'palette',
            run: () => setPref({ theme: v }, `Theme set to ${THEME_LABELS[v] ?? label}.`)
          });
        }
      }
    }
    if (pol.typography !== false) {
      for (const v of ['comfortable', 'compact']) {
        out.push({
          id: `dens:${v}`,
          group: 'Quick settings',
          label: `Density: ${v}`,
          keywords: `density ${v} spacing`,
          icon: 'sliders',
          run: () => setPref({ density: v }, `Density set to ${v}.`)
        });
      }
    }
    if (app.me.ui.tech?.drawer) {
      out.push({
        id: 'act:tech',
        group: 'Actions',
        label: app.me.user.prefs.show_tech ? 'Hide technical details' : 'Show technical details',
        icon: 'info',
        run: () => setPref({ show_tech: !app.me.user.prefs.show_tech })
      });
    }
    return out;
  }
});

registerSource({
  id: 'settings',
  search: async (q, signal) => {
    syncPaletteUser();
    if (!can('admin.settings.view')) return [];
    if (!settingsCache) {
      const res = await fetch('/api/admin/settings', { credentials: 'same-origin', signal });
      if (!res.ok) return [];
      settingsCache = (await res.json()).settings;
    }
    const t = q.toLowerCase();
    return (settingsCache ?? [])
      .filter((s) => s.label.toLowerCase().includes(t) || s.id.toLowerCase().includes(t))
      .slice(0, 8)
      .map((s) => ({
        id: `set:${s.id}`,
        group: 'Admin settings',
        label: s.label,
        hint: s.category,
        icon: 'settings',
        run: () => goto(`/admin/settings?q=${encodeURIComponent(s.id)}`)
      }));
  }
});

registerSource({
  id: 'session',
  commands: () =>
    app.me
      ? [
          {
            id: 'act:signout',
            group: 'Actions',
            label: 'Sign out',
            icon: 'logout',
            run: async () => {
              clearPaletteCaches();
              await logout();
              goto('/login');
            }
          }
        ]
      : []
});
