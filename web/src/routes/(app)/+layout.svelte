<script lang="ts">
  // The signed-in shell: one unified conversation sidebar across Chat and Work on the left; a slim 48px header on top.
  import { page } from '$app/state';
  import { goto } from '$app/navigation';
  import { onMount, untrack } from 'svelte';
  import { patch } from '$lib/api';
  import { app } from '$lib/session.svelte';
  import { setCustomCss } from '$lib/theme/theme';
  import { list, loadList, loadFolders, resetCatalogs, setPendingProject } from '$lib/chat/store.svelte';
  import { openPalette } from '$lib/palette.svelte';
  import AppHeader from '$lib/components/chat/AppHeader.svelte';
  import UnifiedSidebar from '$lib/components/UnifiedSidebar.svelte';
  import BottomNav from '$lib/components/BottomNav.svelte';
  import Palette from '$lib/components/Palette.svelte';
  import MediaViewer from '$lib/components/media/MediaViewer.svelte';
  import { gate } from '$lib/work2/gate.svelte';
  import { panel, savePanel } from '$lib/work2/panel.svelte';
  import { ensureWork, w2 } from '$lib/work2/store.svelte';
  import { plainTitle } from '$lib/mdfix';
  let { children } = $props();

  const path = $derived(page.url.pathname);
  const base = '/chat';
  const flags = $derived(app.me?.ui.ui ?? {});
  const brand = $derived<any>({ ...app.brand, ...(app.me?.ui.brand ?? {}) });

  const isWork = $derived(path === '/work' || path.startsWith('/work/'));
  const isChat = $derived(path === '/chat' || path.startsWith('/chat/'));
  const hasSidebar = $derived(
    flags.sidebar !== false && ((isChat && !!app.me?.ui.modes?.chat?.enabled) || (isWork && gate.enabled))
  );
  const activeChatId = $derived(path.startsWith(base + '/') ? page.params.id ?? null : null);
  const activeWorkId = $derived(
    path.startsWith('/work/c/')
      ? (page.params.cid ?? null)
      : path === '/work'
        ? page.url.searchParams.get('c')
        : null
  );

  // Preserve ?project=<pid> when launching a new Chat inside a project so the first sent message attaches it.
  $effect.pre(() => {
    if (isChat) {
      const p = page.url.searchParams.get('project');
      if (p) setPendingProject(p);
      else if (activeChatId) setPendingProject(null);
    } else {
      setPendingProject(null);
    }
  });

  function newChat(project?: string | null) {
    setPendingProject(project ?? null);
    goto(`${base}?new=${Date.now()}${project ? `&project=${encodeURIComponent(project)}` : ''}`);
  }
  function newWork(project?: string | null) {
    goto(`/work?new=${Date.now()}${project ? `&project=${encodeURIComponent(project)}` : ''}`);
  }
  function deleted(id: string) { if (id === activeChatId) goto(base); }

  // Remember the active conversation in Chat and Work so switching modes preserves conversation, workspace and execution state.
  // Only track Work conversation destinations (/work/c/...) so project workspaces (/work/p/...) never hijack mode switching.
  let lastChatHref = $state(''), lastWorkHref = $state('');
  $effect(() => {
    const uid = app.me?.user.id;
    if (!uid) return;
    untrack(() => {
      try {
        lastChatHref = sessionStorage.getItem(`sem.last.chat.${uid}`) ?? '';
        const storedWork = sessionStorage.getItem(`sem.last.work.${uid}`) ?? '';
        lastWorkHref = storedWork.startsWith('/work/c/') ? storedWork : '';
      } catch { /* sessionStorage unavailable */ }
    });
  });
  $effect(() => {
    const uid = app.me?.user.id, p = path;
    if (!uid) return;
    if (p.startsWith('/chat/')) {
      lastChatHref = p;
      try { sessionStorage.setItem(`sem.last.chat.${uid}`, p); } catch { /* ignore */ }
    } else if (p.startsWith('/work/c/')) {
      lastWorkHref = p;
      try { sessionStorage.setItem(`sem.last.work.${uid}`, p); } catch { /* ignore */ }
    } else if (p === '/work' && page.url.searchParams.get('c')) {
      const target = `/work/c/${encodeURIComponent(page.url.searchParams.get('c')!)}`;
      lastWorkHref = target;
      try { sessionStorage.setItem(`sem.last.work.${uid}`, target); } catch { /* ignore */ }
    }
  });
  const modeHrefs = $derived({
    chat: !isChat && lastChatHref ? lastChatHref : '/chat',
    work: !isWork && lastWorkHref ? lastWorkHref : '/work'
  });

  // collapsed on wide screens: synced across devices via /api/me and cached locally
  function readBool(k: string): boolean | null { try { const v = localStorage.getItem(k); return v === null ? null : v === '1'; } catch { return null; } }
  let collapsed = $state(readBool('sem.sidebar') ?? false);
  $effect(() => {
    if (!app.me) return;
    const srv = app.me.ui?.personalisation?.resolved?.sidebar_collapsed ?? app.me.ui?.sidebar_collapsed;
    if (typeof srv === 'boolean') {
      untrack(() => {
        collapsed = srv;
        try { localStorage.setItem('sem.sidebar', srv ? '1' : '0'); } catch { /* storage unavailable */ }
      });
    }
  });
  function toggle() {
    if (matchMedia('(max-width: 899px)').matches) {
      const next = !(list.sidebarOpen || w2.sheet);
      list.sidebarOpen = next;
      w2.sheet = next;
      return;
    }
    collapsed = !collapsed;
    try { localStorage.setItem('sem.sidebar', collapsed ? '1' : '0'); } catch { /* storage unavailable */ }
    if (app.me?.ui) {
      app.me.ui.sidebar_collapsed = collapsed;
      if (app.me.ui.personalisation?.resolved) app.me.ui.personalisation.resolved.sidebar_collapsed = collapsed;
    }
    void patch('/api/me', { sidebar_collapsed: collapsed }).catch(() => undefined);
  }

  // Load both Chat and Work sidebar catalogs smoothly once per account so mode switching never flickers.
  let loadedChatFor = '';
  $effect(() => {
    const uid = app.me?.user.id;
    if (!uid || !hasSidebar) return;
    const chatOn = !!app.me?.ui.modes?.chat?.enabled;
    const workOn = gate.enabled;
    const foldersOn = !!flags.folders;
    untrack(() => {
      if (chatOn && loadedChatFor !== uid) {
        loadedChatFor = uid;
        list.workspace = 'chat';
        list.q = '';
        list.archived = false;
        void loadList(true);
        if (foldersOn) void loadFolders();
      }
      if (workOn) void ensureWork();
    });
  });
  $effect(() => { app.me?.user.id; untrack(() => { loadedChatFor = ''; resetCatalogs(); }); });

  // Administrator CSS styles the conversation pages only; account and security pages always look standard.
  $effect(() => { setCustomCss(path.startsWith('/account') ? null : app.me?.ui.theme?.css); });
  $effect(() => () => setCustomCss(null));
  $effect(() => { if (app.me?.mfa_enrolment_required && path !== '/account') goto('/account', { replaceState: true }); });

  function matchShortcut(e: KeyboardEvent, spec: string | undefined, fallback: string): boolean {
    const raw = (spec || fallback || '').trim();
    if (!raw) return false;
    const parts = raw.split('+').map((x) => x.trim()).filter(Boolean);
    if (!parts.length) return false;
    const keyTok = parts[parts.length - 1].toLowerCase();
    const mods = new Set(parts.slice(0, -1).map((m) => m.toLowerCase()));
    const wantCtrl = mods.has('ctrl');
    const wantMeta = mods.has('meta');
    const wantAlt = mods.has('alt');
    const wantShift = mods.has('shift');
    if (wantCtrl || wantMeta) {
      if (wantCtrl && wantMeta) { if (!(e.ctrlKey && e.metaKey)) return false; }
      else if (wantMeta) { if (!e.metaKey || e.ctrlKey) return false; }
      else { if (!(e.ctrlKey || e.metaKey)) return false; }
    } else if (e.ctrlKey || e.metaKey) {
      return false;
    }
    if (wantAlt !== e.altKey || wantShift !== e.shiftKey) return false;
    const k = e.key.toLowerCase();
    if (keyTok === 'space') return k === ' ' || e.code === 'Space';
    if (keyTok === 'slash') return k === '/' || e.code === 'Slash';
    if (keyTok === 'period') return k === '.' || e.code === 'Period';
    if (keyTok === 'comma') return k === ',' || e.code === 'Comma';
    if (keyTok === 'backslash') return k === '\\' || e.code === 'Backslash';
    return k === keyTok;
  }

  onMount(() => {
    try { const w = localStorage.getItem('sem.sidebar.w'); if (w) document.documentElement.style.setProperty('--sidebar-user-w', w); } catch { /* storage unavailable */ }
    let gkey = false;
    const keys = (e: KeyboardEvent) => {
      const sc: Record<string, string> = app.me?.ui?.personalisation?.resolved?.shortcuts ?? {};
      const chatOn = !!app.me?.ui?.modes?.chat?.enabled;
      if (matchShortcut(e, sc.toggle_sidebar, 'Ctrl+Shift+S')) {
        if (hasSidebar) { e.preventDefault(); toggle(); }
        return;
      }
      if (matchShortcut(e, sc.new_work, 'Ctrl+Shift+W') && gate.enabled) {
        e.preventDefault();
        newWork();
        return;
      }
      if (matchShortcut(e, sc.new_chat, 'Ctrl+Shift+O')) {
        e.preventDefault();
        if (chatOn) newChat();
        else if (gate.enabled) newWork();
        return;
      }
      if (matchShortcut(e, sc.toggle_panel, 'Ctrl+Shift+P') && isWork && gate.enabled) {
        e.preventDefault();
        panel.open = !panel.open;
        savePanel();
        return;
      }
      if (matchShortcut(e, sc.mode_switch, 'Ctrl+M') && gate.enabled && chatOn) {
        e.preventDefault();
        goto(isWork ? modeHrefs.chat : modeHrefs.work);
        return;
      }

      const mod = e.ctrlKey || e.metaKey;
      const t = e.target as HTMLElement;
      if (t.matches('input, textarea, select, [contenteditable]') || mod || e.altKey) return;
      if (e.key === '/') {
        e.preventDefault();
        const s = document.querySelector<HTMLElement>('[data-search]');
        if (s) { if (collapsed) toggle(); s.focus(); } else { openPalette(); }
      }
      else if (gkey) { gkey = false; if (e.key === 'c') goto(modeHrefs.chat); else if (e.key === 'w' && gate.enabled) goto(modeHrefs.work); else if (e.key === 'a' && app.me?.admin) goto('/admin'); else if (e.key === 'u') goto('/usage'); }
      else if (e.key === 'g') { gkey = true; setTimeout(() => (gkey = false), 900); }
    };
    addEventListener('keydown', keys);
    return () => removeEventListener('keydown', keys);
  });
</script>

{#if app.me}
  <div class="app">
    {#if hasSidebar}
      <UnifiedSidebar
        {activeChatId}
        {activeWorkId}
        {isWork}
        {collapsed}
        onnewchat={newChat}
        onnewwork={newWork}
        ondeletedchat={deleted}
        oncollapse={toggle}
      />
    {/if}
    <div class="col">
      <AppHeader
        sidebar={hasSidebar}
        {collapsed}
        ontoggle={toggle}
        onnew={isWork ? () => newWork() : () => newChat()}
        title={plainTitle(isWork ? w2.title : (isChat ? list.title : ''))}
        {modeHrefs}
        {activeChatId}
        {activeWorkId}
      />
      <main id="main" class="main" tabindex="-1">{@render children()}</main>
      <BottomNav {modeHrefs} />
      {#if brand.footer_text || brand.powered_by}
        <footer class="tiny muted">
          {#if brand.footer_text}<span>{brand.footer_text}</span>{/if}
          {#if brand.powered_by}<span>Powered by Semechka</span>{/if}
        </footer>
      {/if}
    </div>
  </div>
{/if}
<Palette />
<MediaViewer />

<style>
  /* the sidebar runs the full height; the page column carries its own slim top bar */
  .app { display: flex; height: 100dvh; min-height: 0; }
  .col { flex: 1; min-width: 0; display: flex; flex-direction: column; min-height: 0; }
  .main { flex: 1; min-width: 0; min-height: 0; overflow: auto; display: flex; flex-direction: column; }
  .main:focus { outline: none; }
  footer { flex: none; display: flex; gap: 16px; flex-wrap: wrap; justify-content: center; padding: 4px 16px; background: var(--bg); }
</style>
