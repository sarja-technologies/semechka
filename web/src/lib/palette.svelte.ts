// Spotlight & command palette registry.
// Contributes synchronous local commands (navigation, theme, density, right panel, sign out)
// and tracks Spotlight shortcut matching + user-scoped cache invalidation.
import { goto } from '$app/navigation';
import { app, can, loadMe, logout } from './session.svelte';
import { patch } from './api';
import { primaryNav, secondaryNav } from './nav';
import { ADMIN_PAGES } from './components/admin/util';
import { toast } from './toast.svelte';
import { gate } from './work2/gate.svelte';
import { panel, savePanel } from './work2/panel.svelte';
import type { UniversalSearchHit } from './work2/client';

export type Command = {
  id: string;
  group: string;
  label: string;
  hint?: string;
  keywords?: string;
  icon?: string;
  run: () => void | Promise<void>;
};

export type Source = {
  id: string;
  commands?: () => Command[];
  search?: (q: string, signal: AbortSignal) => Promise<Command[]>;
};

export const palette = $state({ open: false });
const sources: Source[] = [];

export function registerSource(s: Source) {
  const i = sources.findIndex((x) => x.id === s.id);
  if (i >= 0) sources[i] = s;
  else sources.push(s);
}

export const openPalette = () => { palette.open = true; };
export const allCommands = () => sources.flatMap((s) => s.commands?.() ?? []);
export const searchers = () => sources.filter((s) => s.search);

export const SPOTLIGHT_SHORTCUTS = [
  { id: 'Ctrl+Space', label: 'Ctrl + Space' },
  { id: 'Alt+Space', label: 'Alt + Space' },
  { id: 'Ctrl+Shift+Space', label: 'Ctrl + Shift + Space' },
  { id: 'Ctrl+K', label: 'Ctrl / Cmd + K' },
  { id: 'Meta+Space', label: 'Super / Cmd + Space' }
] as const;

export function configuredSpotlightShortcut(): string {
  return app.me?.user?.prefs?.spotlight_shortcut ?? 'Ctrl+Space';
}

/** Matches either the user's configured Spotlight shortcut or secondary Ctrl/Cmd+K. */
export function matchesSpotlightShortcut(e: KeyboardEvent, shortcut = configuredSpotlightShortcut()): boolean {
  // Always keep Ctrl+K / Cmd+K compatible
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
      return false; // already matched above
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

async function setPref(body: Record<string, unknown>) {
  try {
    await patch('/api/me', body);
    await loadMe();
  } catch {
    toast('Could not save that preference.', 'bad');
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

export function resolveSearchHref(hit: UniversalSearchHit): string {
  if (hit.kind === 'chat' && hit.conversation_id) {
    return `/chat/${encodeURIComponent(hit.conversation_id)}`;
  }
  if (hit.kind === 'chat_message' && hit.conversation_id) {
    return `/chat/${encodeURIComponent(hit.conversation_id)}${hit.message_id ? `?m=${encodeURIComponent(hit.message_id)}` : ''}`;
  }
  if (hit.kind === 'work' && (hit.conversation_id || hit.id)) {
    return `/work?c=${encodeURIComponent(hit.conversation_id ?? hit.id)}`;
  }
  if (hit.kind === 'work_message' && hit.conversation_id) {
    return `/work?c=${encodeURIComponent(hit.conversation_id)}${hit.message_id ? `&m=${encodeURIComponent(hit.message_id)}` : ''}`;
  }
  if (hit.kind === 'project' && (hit.project_id || hit.id)) {
    return `/work?project=${encodeURIComponent(hit.project_id ?? hit.id)}`;
  }
  if (hit.kind === 'artifact') {
    if (hit.href) return hit.href;
    const aid = hit.artifact_id ?? hit.id;
    return hit.conversation_id
      ? `/work?c=${encodeURIComponent(hit.conversation_id)}&artifact=${encodeURIComponent(aid)}`
      : `/work?artifact=${encodeURIComponent(aid)}`;
  }
  return hit.href || '/';
}

registerSource({
  id: 'navigate',
  commands: () => {
    if (!app.me) return [];
    const out: Command[] = [];
    for (const n of primaryNav(app.me.ui, { work: gate.enabled })) {
      out.push({ id: `go:${n.id}`, group: 'Go to', label: n.label, icon: n.id === 'work' ? 'work' : 'chat', run: () => goto(n.href) });
    }
    const ops = app.me.ui?.operations ?? {};
    if (ops.image?.enabled || ops.video?.enabled || ops.openjutsu?.enabled) {
      out.push({ id: 'go:exp:studio', group: 'Experiments', label: 'OpenJutsu Studio', keywords: 'studio pictures videos replace', icon: 'video', run: () => goto('/openjutsu') });
    }
    if (ops.editor?.enabled) {
      out.push({ id: 'go:exp:editor', group: 'Experiments', label: 'Video Editor', keywords: 'timeline cut trim crop export', icon: 'film', run: () => goto('/editor') });
    }
    if (ops.studio3d?.enabled) {
      out.push({ id: 'go:exp:studio3d', group: 'Experiments', label: '3D Studio', keywords: '3d model mesh glb photogrammetry trellis hunyuan', icon: 'cube', run: () => goto('/studio3d') });
    }
    for (const n of secondaryNav(app.me.ui)) {
      out.push({ id: `go:${n.id}`, group: 'Go to', label: n.label, icon: n.id, run: () => goto(n.href) });
    }
    out.push({ id: 'go:account', group: 'Go to', label: 'Account and security', keywords: 'password mfa two-factor sessions spotlight shortcut', icon: 'user', run: () => goto('/account') });
    if (can('admin.overview')) {
      for (const p of ADMIN_PAGES.filter((p) => can(p.perm))) {
        out.push({ id: `go:admin:${p.href}`, group: 'Administration', label: p.label, icon: 'settings', run: () => goto(p.href) });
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
    const chat = app.me.ui.modes?.chat?.enabled;
    if (chat) {
      out.push({ id: 'act:new', group: 'Actions', label: 'New chat', keywords: 'start conversation', icon: 'chat', run: () => goto(`/chat?new=${Date.now()}`) });
      if (app.me.ui.composer?.ephemeral) {
        out.push({ id: 'act:new-nosave', group: 'Actions', label: 'New no-save chat', hint: 'Nothing is stored', keywords: 'private ephemeral temporary', icon: 'lock', run: () => goto(`/chat?new=${Date.now()}&nosave=1`) });
      }
    }
    if (gate.enabled) {
      out.push({ id: 'act:new-work', group: 'Actions', label: 'New Work conversation', keywords: 'work agent files terminal task research', icon: 'work', run: () => goto(`/work?new=${Date.now()}`) });
      out.push({
        id: 'act:work-panel',
        group: 'Actions',
        label: panel.open ? 'Hide Work right panel' : 'Show Work right panel',
        keywords: 'right panel outputs sources subagents sidebar',
        icon: 'panel',
        run: () => { panel.open = !panel.open; savePanel(); }
      });
    }
    if (app.me.ui.theme?.user_choice) {
      for (const [v, label] of THEMES) {
        if (v === 'system' || app.me.ui.theme.choices.includes(v)) {
          out.push({ id: `theme:${v}`, group: 'Appearance', label: `Theme: ${label}`, keywords: 'dark light appearance', icon: 'palette', run: () => setPref({ theme: v }) });
        }
      }
    }
    for (const v of ['comfortable', 'compact']) {
      out.push({ id: `dens:${v}`, group: 'Appearance', label: `Density: ${v}`, icon: 'sliders', run: () => setPref({ density: v }) });
    }
    if (app.me.ui.tech?.drawer) {
      out.push({ id: 'act:tech', group: 'Actions', label: app.me.user.prefs.show_tech ? 'Hide technical details' : 'Show technical details', icon: 'info', run: () => setPref({ show_tech: !app.me.user.prefs.show_tech }) });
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
        group: 'Settings',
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
      ? [{
          id: 'act:signout',
          group: 'Account',
          label: 'Sign out',
          icon: 'user',
          run: async () => {
            clearPaletteCaches();
            await logout();
            goto('/login');
          }
        }]
      : []
});
