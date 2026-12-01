<script lang="ts">
  // The signed-in shell: the conversation sidebar runs the full height on the left; the page beside it has a slim top bar.
  import { page } from '$app/state';
  import { goto } from '$app/navigation';
  import { onMount, untrack } from 'svelte';
  import { app } from '$lib/session.svelte';
  import { setCustomCss } from '$lib/theme/theme';
  import { list, loadList, loadFolders, resetCatalogs } from '$lib/chat/store.svelte';
  import AppHeader from '$lib/components/chat/AppHeader.svelte';
  import Sidebar from '$lib/components/chat/Sidebar.svelte';
  import BottomNav from '$lib/components/BottomNav.svelte';
  import Palette from '$lib/components/Palette.svelte';
  import MediaViewer from '$lib/components/media/MediaViewer.svelte';
  // ---- work2:web ---- Work has its own sidebar (profiles, projects, conversations) in the same place as Chat's
  import WorkSidebar from '$lib/components/work2/WorkSidebar.svelte';
  import { gate } from '$lib/work2/gate.svelte';
  import { w2 } from '$lib/work2/store.svelte';
  import { plainTitle } from '$lib/mdfix';
  let { children } = $props();

  const path = $derived(page.url.pathname);
  const base = '/chat';
  const flags = $derived(app.me?.ui.ui ?? {});
  // The conversation list belongs to Chat (which also makes pictures and videos); Experiments has its own screens, and the Library holds what any of them made.
  const hasSidebar = $derived(flags.sidebar !== false && (path === '/chat' || path.startsWith('/chat/')) && !!app.me?.ui.modes?.chat?.enabled);
  const brand = $derived<any>({ ...app.brand, ...(app.me?.ui.brand ?? {}) });
  // ---- work2:web ----
  const isWork = $derived(path === '/work' || path.startsWith('/work/'));
  const isChat = $derived(path === '/chat' || path.startsWith('/chat/'));
  const hasWorkSidebar = $derived(flags.sidebar !== false && isWork && gate.enabled);
  const workId = $derived(path.startsWith('/work/c/') ? page.params.cid ?? null : null);
  function newWork(project?: string | null) { goto(`/work?new=${Date.now()}${project ? `&project=${encodeURIComponent(project)}` : ''}`); }

  // Remember the active conversation in Chat and Work so switching modes preserves conversation, workspace and execution state.
  let lastChatHref = $state(''), lastWorkHref = $state('');
  $effect(() => {
    const uid = app.me?.user.id;
    if (!uid) return;
    untrack(() => {
      try {
        lastChatHref = sessionStorage.getItem(`sem.last.chat.${uid}`) ?? '';
        lastWorkHref = sessionStorage.getItem(`sem.last.work.${uid}`) ?? '';
      } catch { /* sessionStorage unavailable */ }
    });
  });
  $effect(() => {
    const uid = app.me?.user.id, p = path;
    if (!uid) return;
    if (p.startsWith('/chat/')) {
      lastChatHref = p;
      try { sessionStorage.setItem(`sem.last.chat.${uid}`, p); } catch { /* ignore */ }
    } else if (p.startsWith('/work/c/') || p.startsWith('/work/p/')) {
      lastWorkHref = p;
      try { sessionStorage.setItem(`sem.last.work.${uid}`, p); } catch { /* ignore */ }
    }
  });
  const modeHrefs = $derived({
    chat: !isChat && lastChatHref ? lastChatHref : '/chat',
    work: !isWork && lastWorkHref ? lastWorkHref : '/work'
  });

  // collapsed on wide screens: the person's last choice, else the administrator's default
  let collapsed = $state(false);
  $effect(() => { if (app.me) untrack(() => { collapsed = readBool('sem.sidebar') ?? !!app.me.ui.sidebar_collapsed; }); });
  function readBool(k: string): boolean | null { try { const v = localStorage.getItem(k); return v === null ? null : v === '1'; } catch { return null; } }
  function toggle() {
    if (matchMedia('(max-width: 899px)').matches) { if (isWork) w2.sheet = !w2.sheet; else list.sidebarOpen = !list.sidebarOpen; return; }
    collapsed = !collapsed;
    try { localStorage.setItem('sem.sidebar', collapsed ? '1' : '0'); } catch { /* storage unavailable */ }
  }

  // the list follows the account
  $effect(() => {
    const uid = app.me?.user.id;
    if (!uid || !hasSidebar) return;
    untrack(() => { list.workspace = 'chat'; list.q = ''; list.archived = false; loadList(true); if (flags.folders) loadFolders(); });
  });
  $effect(() => { app.me?.user.id; untrack(resetCatalogs); }); // another account sees other models

  // Administrator CSS styles the conversation pages only; account and security pages always look standard.
  $effect(() => { setCustomCss(path.startsWith('/account') ? null : app.me?.ui.theme?.css); });
  $effect(() => () => setCustomCss(null));
  $effect(() => { if (app.me?.mfa_enrolment_required && path !== '/account') goto('/account', { replaceState: true }); });

  const activeId = $derived(path.startsWith(base + '/') ? page.params.id ?? null : null);
  const newChat = () => goto(`${base}?new=${Date.now()}`);
  function deleted(id: string) { if (id === activeId) goto(base); }

  onMount(() => {
    try { const w = localStorage.getItem('sem.sidebar.w'); if (w) document.documentElement.style.setProperty('--sidebar-user-w', w); } catch { /* storage unavailable */ }
    let gkey = false;
    const keys = (e: KeyboardEvent) => {
      const mod = e.ctrlKey || e.metaKey;
      if (mod && e.shiftKey && e.key.toLowerCase() === 'o') { e.preventDefault(); if (isWork && gate.enabled) newWork(); else newChat(); return; }
      if (mod && e.shiftKey && e.key.toLowerCase() === 's') { e.preventDefault(); toggle(); return; }
      const t = e.target as HTMLElement;
      if (t.matches('input, textarea, select, [contenteditable]') || mod || e.altKey) return;
      if (e.key === '/') { const s = document.querySelector<HTMLElement>('[data-search]'); if (s) { e.preventDefault(); if (collapsed) toggle(); s.focus(); } }
      else if (gkey) { gkey = false; if (e.key === 'c') goto(modeHrefs.chat); else if (e.key === 'w' && gate.enabled) goto(modeHrefs.work); else if (e.key === 'a' && app.me?.admin) goto('/admin'); else if (e.key === 'u') goto('/usage'); }
      else if (e.key === 'g') { gkey = true; setTimeout(() => (gkey = false), 900); }
    };
    addEventListener('keydown', keys);
    return () => removeEventListener('keydown', keys);
  });
</script>

{#if app.me}
  <div class="app">
    {#if hasSidebar && !collapsed}<Sidebar {activeId} onnew={newChat} ondeleted={deleted} oncollapse={toggle} />
    {:else if hasSidebar}<div class="mobile-only"><Sidebar {activeId} onnew={newChat} ondeleted={deleted} oncollapse={toggle} /></div>{/if}
    {#if hasWorkSidebar && !collapsed}<WorkSidebar activeId={workId} onnew={newWork} oncollapse={toggle} />
    {:else if hasWorkSidebar}<div class="mobile-only"><WorkSidebar activeId={workId} onnew={newWork} oncollapse={toggle} /></div>{/if}
    <div class="col">
      <AppHeader sidebar={hasSidebar || hasWorkSidebar} {collapsed} ontoggle={toggle} onnew={isWork ? () => newWork() : newChat} title={plainTitle(isWork ? w2.title : list.title)} {modeHrefs} />
      <main id="main" tabindex="-1">{@render children()}</main>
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
  main { flex: 1; min-width: 0; min-height: 0; overflow: auto; display: flex; flex-direction: column; }
  main:focus { outline: none; }
  footer { flex: none; display: flex; gap: 16px; flex-wrap: wrap; justify-content: center; padding: 4px 16px; background: var(--bg); }
  .mobile-only { display: none; }
  @media (max-width: 899px) { .mobile-only { display: contents; } }
</style>
