<script lang="ts">
  // Unified conversation sidebar shared across Chat and Work so mode switching never swaps rails or flickers.
  import { onMount, tick, untrack } from 'svelte';
  import { page } from '$app/state';
  import { goto } from '$app/navigation';
  import { app, loadMe, logout } from '$lib/session.svelte';
  import { del, patch, ApiError } from '$lib/api';
  import { toast } from '$lib/toast.svelte';
  import { THEME_LABELS, PRESETS } from '$lib/theme/theme';
  import { experimentalAvailable, secondaryNav } from '$lib/nav';
  import { openPalette } from '$lib/palette.svelte';
  import { list, loadList, drop, upsert, type ConvRow } from '$lib/chat/store.svelte';
  import { errText } from '$lib/chat/thread.svelte';
  import * as W from '$lib/work2/client';
  import { gate } from '$lib/work2/gate.svelte';
  import { loadPanel, panel } from '$lib/work2/panel.svelte';
  import {
    activeFor, activeProfile, dropConversation, dropProject, pinWorkConversation,
    removeWorkConversation, renameWorkConversation, selectProfile, toggleOpen,
    upsertConversation, upsertProfile, upsertProject, w2
  } from '$lib/work2/store.svelte';
  import type { Conversation, Project } from '$lib/work2/types';
  import { chatRowOpen } from '$lib/work2/sidebarOpen';
  import { plainTitle } from '$lib/mdfix';
  import Icon from '$lib/components/Icon.svelte';
  import Modal from '$lib/components/Modal.svelte';
  import Wordmark from '$lib/components/Wordmark.svelte';
  import RunningAgents from '$lib/components/work2/RunningAgents.svelte';

  let {
    activeChatId = null,
    activeWorkId = null,
    isWork = false,
    collapsed = false,
    onnewchat,
    onnewwork,
    ondeletedchat,
    oncollapse
  }: {
    activeChatId?: string | null;
    activeWorkId?: string | null;
    isWork?: boolean;
    collapsed?: boolean;
    onnewchat: () => void;
    onnewwork: (projectId?: string | null) => void;
    ondeletedchat: (id: string) => void;
    oncollapse: () => void;
  } = $props();

  const ui = $derived(app.me?.ui ?? {});
  const f = $derived(ui.ui ?? {});
  const chatEnabled = $derived(!!ui.modes?.chat?.enabled);
  const workEnabled = $derived(gate.enabled);
  const b = $derived<any>({ ...app.brand, ...(ui.brand ?? {}) });
  const retention = $derived(ui.retention?.show && ui.retention.place === 'sidebar' ? ui.retention.text : '');
  const sheetOpen = $derived(list.sidebarOpen || w2.sheet);
  const close = () => { list.sidebarOpen = false; w2.sheet = false; };

  $effect(() => { if (app.me && workEnabled) untrack(() => loadPanel()); });
  const prof = $derived(activeProfile());

  // Track active Chat turn via CustomEvent from ChatView so Recents/Pinned can show a subtle spinner ring.
  let busyChatId = $state<string | null>(null);
  onMount(() => {
    const onBusy = (e: Event) => {
      const d = (e as CustomEvent<{ id: string | null }>).detail;
      busyChatId = d?.id ?? null;
    };
    window.addEventListener('sem:chat-busy', onBusy);
    return () => window.removeEventListener('sem:chat-busy', onBusy);
  });

  // ---- unified items -----------------------------------------------------------------------------------------
  type UnifiedItem = {
    key: string;
    kind: 'chat' | 'work' | 'project';
    id: string;
    title: string;
    ts: number;
    pinnedAt: number;
    href: string;
    pinned: boolean;
    active: boolean;
    running: boolean;
    chat?: ConvRow;
    work?: Conversation;
    project?: Project;
  };

  const chatRows = $derived<ConvRow[]>(chatEnabled ? list.items : []);
  const workRows = $derived<Conversation[]>(workEnabled ? w2.conversations : []);
  const activeProjects = $derived<Project[]>(workEnabled ? w2.projects.filter((p) => p.status !== 'archived') : []);

  const toChatItem = (c: ConvRow): UnifiedItem => ({
    key: `chat:${c.id}`,
    kind: 'chat',
    id: c.id,
    title: plainTitle(c.title) || 'Untitled',
    ts: c.updated_at ?? c.created_at ?? 0,
    pinnedAt: c.updated_at ?? 0,
    href: `/chat/${c.id}`,
    pinned: !!c.pinned,
    active: !isWork && activeChatId === c.id,
    running: busyChatId === c.id,
    chat: c
  });

  const toWorkItem = (c: Conversation): UnifiedItem => ({
    key: `work:${c.id}`,
    kind: 'work',
    id: c.id,
    title: plainTitle(c.title) || 'Untitled',
    ts: c.last_active_at ?? c.updated_at ?? c.created_at ?? 0,
    pinnedAt: c.pinned_at ?? c.last_active_at ?? c.updated_at ?? 0,
    href: `/work/c/${c.id}`,
    pinned: !!c.pinned,
    active: isWork && chatRowOpen(c.id, w2.active, activeWorkId, panel.agent),
    running: !!activeFor(c.id),
    work: c
  });

  const pinnedItems = $derived.by<UnifiedItem[]>(() => {
    if (list.archived || f.pinning === false) return [];
    const items: UnifiedItem[] = [
      ...chatRows.filter((c) => c.pinned && !c.archived).map(toChatItem),
      ...workRows.filter((c) => c.pinned && !c.archived).map(toWorkItem),
      ...activeProjects
        .filter((p) => Boolean((p as Project & { pinned?: boolean }).pinned))
        .map((p): UnifiedItem => ({
          key: `project:${p.id}`,
          kind: 'project',
          id: p.id,
          title: plainTitle(p.name) || 'Untitled project',
          ts: p.updated_at ?? p.created_at ?? 0,
          pinnedAt: p.updated_at ?? 0,
          href: `/work?project=${encodeURIComponent(p.id)}`,
          pinned: true,
          active: isWork && page.url.searchParams.get('project') === p.id,
          running: workRows.some((c) => c.project_id === p.id && !!activeFor(c.id)),
          project: p
        }))
    ];
    return items.sort((a, b) => b.pinnedAt - a.pinnedAt);
  });

  const allRecents = $derived.by<UnifiedItem[]>(() => {
    if (list.archived) {
      return chatRows.map(toChatItem).sort((a, b) => b.ts - a.ts);
    }
    const items: UnifiedItem[] = [
      ...chatRows.filter((c) => !c.pinned && !c.archived).map(toChatItem),
      ...workRows.filter((c) => !c.pinned && !c.archived).map(toWorkItem)
    ];
    return items.sort((a, b) => b.ts - a.ts);
  });

  let recentLimit = $state(30);
  const shownRecents = $derived(allRecents.slice(0, recentLimit));
  const hasMoreRecents = $derived(allRecents.length > recentLimit || (chatEnabled && list.hasMore));

  const recentGroups = $derived.by<[string, UnifiedItem[]][]>(() => {
    if (list.archived) return shownRecents.length ? [['Archived', shownRecents]] : [];
    if (f.history_grouping === false) return shownRecents.length ? [['', shownRecents]] : [];
    const now = new Date();
    const d0 = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime() / 1000;
    const buckets: [string, UnifiedItem[]][] = [
      ['Today', []],
      ['Yesterday', []],
      ['Previous 7 days', []],
      ['Previous 30 days', []],
      ['Older', []]
    ];
    for (const item of shownRecents) {
      const t = item.ts;
      if (t >= d0) buckets[0][1].push(item);
      else if (t >= d0 - 86400) buckets[1][1].push(item);
      else if (t >= d0 - 7 * 86400) buckets[2][1].push(item);
      else if (t >= d0 - 30 * 86400) buckets[3][1].push(item);
      else buckets[4][1].push(item);
    }
    return buckets.filter(([, rows]) => rows.length > 0);
  });

  async function showMoreRecents() {
    recentLimit += 30;
    if (chatEnabled && list.hasMore && !list.loading) await loadList(false);
  }

  // ---- projects & profiles -----------------------------------------------------------------------------------
  let showAllProjects = $state(false);
  const shownProjects = $derived(showAllProjects ? activeProjects : activeProjects.slice(0, 5));
  const activeProjectParam = $derived(isWork ? page.url.searchParams.get('project') : null);

  let pmenu = $state(false), pbtn: HTMLButtonElement | undefined = $state();
  async function openProfiles() {
    pmenu = !pmenu;
    if (pmenu) { await tick(); document.querySelector<HTMLElement>('.pmenu [role^="menuitem"]')?.focus(); }
  }
  function pkey(e: KeyboardEvent) {
    const items = [...document.querySelectorAll<HTMLElement>('.pmenu [role^="menuitem"]')];
    const i = items.indexOf(document.activeElement as HTMLElement);
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); pmenu = false; pbtn?.focus(); }
    else if (e.key === 'ArrowDown') { e.preventDefault(); items[(i + 1) % items.length]?.focus(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); items[(i - 1 + items.length) % items.length]?.focus(); }
  }
  async function pickProfile(id: string) {
    pmenu = false;
    if (id !== w2.profileId) { await selectProfile(id); goto('/work'); }
  }
  const otherActive = (pid: string) => w2.active.filter((r) => r.profile_id === pid).length;

  let newProfile = $state(false), npName = $state(''), npDesc = $state(''), npErr = $state(''), npBusy = $state(false);
  async function createProfile() {
    npErr = ''; npBusy = true;
    try {
      const p = await W.createProfile({ name: npName.trim(), description: npDesc.trim() });
      upsertProfile(p); newProfile = false; npName = npDesc = '';
      await selectProfile(p.id); close(); goto('/work');
    } catch (e) { npErr = W.errMsg(e); } finally { npBusy = false; }
  }

  let newProj = $state(false), njName = $state(''), njBrief = $state(''), njErr = $state(''), njBusy = $state(false);
  async function createProject() {
    if (!w2.profileId) return;
    njErr = ''; njBusy = true;
    try {
      const p = await W.createProject(w2.profileId, { name: njName.trim(), brief: njBrief.trim() });
      upsertProject(p); toggleOpen(p.id, true); w2.selectedProjectId = p.id;
      newProj = false; njName = njBrief = ''; close();
      await goto(`/work?project=${encodeURIComponent(p.id)}`);
    } catch (e) { njErr = W.errMsg(e); } finally { njBusy = false; }
  }

  // ---- item menus (Pin, Rename, Archive, Delete) -------------------------------------------------------------
  let menu = $state<{ key: string; kind: 'chat' | 'work' | 'proj'; id: string; x: number; y: number } | null>(null);
  let renaming = $state<{ key: string; kind: 'chat' | 'work'; id: string; title: string } | null>(null);
  let confirmDel = $state<{ kind: 'chat' | 'work'; id: string; title: string } | null>(null);
  let confirmArch = $state<Project | null>(null);

  function openMenu(e: MouseEvent, key: string, kind: 'chat' | 'work' | 'proj', id: string) {
    e.preventDefault();
    e.stopPropagation();
    const r = (e.currentTarget as HTMLElement).getBoundingClientRect();
    menu = menu?.key === key
      ? null
      : { key, kind, id, x: Math.min(r.left, innerWidth - 224), y: Math.min(r.bottom + 4, innerHeight - 260) };
    tick().then(() => document.querySelector<HTMLElement>('.cmenu [role="menuitem"]')?.focus());
  }
  function menuKey(e: KeyboardEvent) {
    const items = [...document.querySelectorAll<HTMLElement>('.cmenu [role="menuitem"]')];
    const i = items.indexOf(document.activeElement as HTMLElement);
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); menu = null; }
    else if (e.key === 'ArrowDown') { e.preventDefault(); items[(i + 1) % items.length]?.focus(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); items[(i - 1 + items.length) % items.length]?.focus(); }
  }

  async function patchChat(id: string, body: Record<string, unknown>, done?: string) {
    menu = null;
    try {
      const r = await patch(`/api/chat/conversations/${id}`, body);
      const { ok: _ok, ...row } = r;
      if (row.archived) drop(id);
      else upsert(row);
      if (body.title && id === activeChatId) list.title = String(body.title);
      if (done) toast(done);
    } catch (e) { toast(errText(e), 'bad'); }
  }

  async function togglePin(item: UnifiedItem) {
    menu = null;
    try {
      if (item.kind === 'chat') {
        await patchChat(item.id, { pinned: !item.pinned });
      } else if (item.kind === 'work') {
        await pinWorkConversation(item.id, !item.pinned);
      }
    } catch (e) { toast(W.errMsg(e), 'bad'); }
  }

  async function archiveItem(item: UnifiedItem) {
    menu = null;
    try {
      if (item.kind === 'chat' && item.chat) {
        const next = !item.chat.archived;
        await patchChat(item.id, { archived: next }, next ? 'Archived' : 'Restored');
      } else if (item.kind === 'work') {
        await W.updateConversation(item.id, { archived: true });
        dropConversation(item.id);
        toast('Archived');
        if (item.id === activeWorkId) goto('/work');
      }
    } catch (e) { toast(W.errMsg(e), 'bad'); }
  }

  async function saveRename() {
    const r = renaming; renaming = null;
    if (!r || !r.title.trim()) return;
    const t = r.title.trim();
    if (r.kind === 'chat') {
      await patchChat(r.id, { title: t });
    } else {
      try {
        const c = await renameWorkConversation(r.id, t);
        if (r.id === activeWorkId) w2.title = c.title;
      } catch (e) { toast(W.errMsg(e), 'bad'); }
    }
  }

  async function removeConfirmed() {
    const c = confirmDel; confirmDel = null; if (!c) return;
    if (c.kind === 'chat') {
      try {
        await del(`/api/chat/conversations/${c.id}`);
        drop(c.id);
        toast('Conversation deleted');
        ondeletedchat(c.id);
      } catch (e) { toast(errText(e), 'bad'); }
    } else {
      try {
        await removeWorkConversation(c.id);
        toast('Conversation deleted');
        if (c.id === activeWorkId) goto('/work');
      } catch (e) { toast(W.errMsg(e), 'bad'); }
    }
  }

  async function archiveProject() {
    const p = confirmArch; confirmArch = null; if (!p) return;
    try {
      await W.updateProject(p.id, { status: 'archived' });
      dropProject(p.id);
      toast(`${plainTitle(p.name)} archived`);
      if (activeProjectParam === p.id) goto('/work');
    } catch (e) { toast(W.errMsg(e), 'bad'); }
  }

  async function exportMd(c: ConvRow) {
    menu = null;
    try {
      const r = await fetch(`/api/chat/conversations/${c.id}/export?format=md`, { credentials: 'same-origin' });
      if (!r.ok) throw new ApiError(r.status, (await r.json().catch(() => ({}))).detail);
      const a = document.createElement('a'); a.href = URL.createObjectURL(await r.blob());
      a.download = `${(c.title || '').replace(/[^\w.-]+/g, '_').slice(0, 50) || 'conversation'}.md`;
      a.click(); URL.revokeObjectURL(a.href);
    } catch (e) { toast(errText(e), 'bad'); }
  }

  // ---- keyboard navigation in list ---------------------------------------------------------------------------
  let scroller: HTMLDivElement | undefined = $state();
  function listKey(e: KeyboardEvent) {
    if (!(e.target as HTMLElement).matches('a.ci')) return;
    const links = [...(scroller?.querySelectorAll<HTMLAnchorElement>('a.ci') ?? [])];
    const i = links.indexOf(e.target as HTMLAnchorElement);
    const go = (j: number) => { e.preventDefault(); links[Math.max(0, Math.min(links.length - 1, j))]?.focus(); };
    if (e.key === 'ArrowDown') go(i + 1);
    else if (e.key === 'ArrowUp') go(i - 1);
    else if (e.key === 'Home') go(0);
    else if (e.key === 'End') go(links.length - 1);
  }

  // ---- resize grip -------------------------------------------------------------------------------------------
  let width = $state(260);
  onMount(() => {
    const r = getComputedStyle(document.documentElement);
    width = parseInt(r.getPropertyValue('--sidebar-user-w') || r.getPropertyValue('--sidebar-w')) || 260;
  });
  function setW(w: number) {
    const clamped = Math.max(220, Math.min(420, w));
    document.documentElement.style.setProperty('--sidebar-user-w', `${clamped}px`);
    width = clamped;
  }
  function saveW() { try { localStorage.setItem('sem.sidebar.w', `${width}px`); } catch { /* ignore */ } }
  function startResize(e: PointerEvent) {
    const el = e.currentTarget as HTMLElement;
    el.setPointerCapture(e.pointerId);
    const move = (ev: PointerEvent) => setW(ev.clientX);
    const up = () => { el.removeEventListener('pointermove', move); el.removeEventListener('pointerup', up); saveW(); };
    el.addEventListener('pointermove', move);
    el.addEventListener('pointerup', up);
  }
  function resizeKey(e: KeyboardEvent) {
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
    e.preventDefault();
    setW(width + (e.key === 'ArrowRight' ? 16 : -16));
    saveW();
  }

  // ---- footer account popover --------------------------------------------------------------------------------
  let acctOpen = $state(false), acctBtn: HTMLButtonElement | undefined = $state();
  const initials = $derived((app.me?.user.display_name ?? '?').split(/\s+/).filter(Boolean).slice(0, 2).map((w: string) => w[0]).join('').toUpperCase());
  const orgBadge = $derived(app.me?.org?.name || (f.org_branding !== false ? (b.short_name || b.app_name || '') : ''));
  const theme = $derived(ui.theme ?? {});
  const themes = $derived<string[]>(theme.user_choice ? [...(theme.choices ?? []), 'system'] : []);
  const activeTheme = $derived(app.me?.user.prefs?.theme && themes.includes(app.me.user.prefs.theme) ? app.me.user.prefs.theme : theme.default);
  const density = $derived(app.me?.user.prefs?.density ?? ui.density ?? 'comfortable');
  const expOn = $derived(experimentalAvailable(ui));
  const moreLinks = $derived(secondaryNav(ui));
  const helpUrl = $derived(f.help_links !== false ? b.support_url : '');

  function swatch(t: string) {
    if (t === 'custom') return theme.custom?.light?.brand ?? theme.custom?.light?.bg;
    if (t === 'system') return PRESETS.light.values.bg;
    return (PRESETS as any)[t]?.values.bg;
  }
  async function toggleAcct() {
    acctOpen = !acctOpen;
    if (acctOpen) { await tick(); document.querySelector<HTMLElement>('.acct-pop [role^="menuitem"]')?.focus(); }
  }
  function closeAcct(focus = true) { acctOpen = false; if (focus) acctBtn?.focus(); }
  function acctKey(e: KeyboardEvent) {
    const items = [...document.querySelectorAll<HTMLElement>('.acct-pop [role^="menuitem"]')];
    const i = items.indexOf(document.activeElement as HTMLElement);
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeAcct(); }
    else if (e.key === 'ArrowDown') { e.preventDefault(); items[(i + 1) % items.length]?.focus(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); items[(i - 1 + items.length) % items.length]?.focus(); }
    else if (e.key === 'Tab') closeAcct(false);
  }
  async function pref(body: Record<string, unknown>) {
    try { await patch('/api/me', body); await loadMe(); } catch (e) { toast(errText(e), 'bad'); }
  }
  async function signOut() { closeAcct(false); close(); await logout(); goto('/login'); }
</script>

{#snippet rowItem(it: UnifiedItem)}
  <li class="it" class:on={it.active}>
    {#if renaming?.key === it.key}
      <!-- svelte-ignore a11y_autofocus -->
      <input
        class="input ren"
        bind:value={renaming.title}
        maxlength="200"
        aria-label="Conversation name"
        autofocus
        onkeydown={(e) => { if (e.key === 'Enter') saveRename(); else if (e.key === 'Escape') { e.stopPropagation(); renaming = null; } }}
        onblur={saveRename}
      />
    {:else}
      <a
        class="ci"
        href={it.href}
        data-id={it.id}
        data-mode={it.kind}
        aria-current={it.active ? 'page' : undefined}
        onclick={close}
        title={it.title}
      >
        <span class="mic" aria-hidden="true"><Icon name={it.kind === 'work' ? 'work' : it.kind === 'project' ? 'folder' : 'chat'} size={14} /></span>
        <span class="tt">{it.title}</span>
        {#if it.running}<span class="spin-ring" role="status" aria-label="Running"></span>{/if}
      </a>
      {#if it.kind !== 'project'}
        <button
          type="button"
          class="more"
          aria-label={`Actions for ${it.title}`}
          aria-haspopup="menu"
          aria-expanded={menu?.key === it.key}
          onclick={(e) => openMenu(e, it.key, it.kind as 'chat' | 'work', it.id)}
        >
          <Icon name="more" size={16} />
        </button>
      {/if}
    {/if}
  </li>
{/snippet}

<aside class="side" class:collapsed class:sheet={sheetOpen} aria-label={isWork ? 'Work' : 'Conversations'}>
  <div class="sh">
    <a class="sb" href="/" aria-label="Home" onclick={close}><Wordmark size={15} fallback /></a>
    <button type="button" class="btn ghost icon sm" onclick={() => { close(); openPalette(); }} aria-label="Search" title="Search (Ctrl+Space)">
      <Icon name="search" size={16} />
    </button>
    <button type="button" class="btn ghost icon sm desk-collapse" onclick={oncollapse} aria-label="Hide the sidebar" title="Hide the sidebar (Ctrl+Shift+S)">
      <Icon name="sidebar" size={17} />
    </button>
    <button type="button" class="btn ghost icon sm only-sheet" onclick={close} aria-label="Close">
      <Icon name="x" size={17} />
    </button>
  </div>

  <div class="quick">
    {#if chatEnabled}
      <button type="button" class="row-btn new" onclick={() => { close(); onnewchat(); }} aria-keyshortcuts={!isWork ? 'Control+Shift+O' : undefined}>
        <Icon name="edit" size={16} />
        <span>New chat</span>
        {#if !isWork}<kbd class="kb" aria-hidden="true">Ctrl ⇧ O</kbd>{/if}
      </button>
    {/if}
    {#if workEnabled}
      <button type="button" class="row-btn new" onclick={() => { close(); onnewwork(null); }} aria-keyshortcuts={isWork ? 'Control+Shift+O' : undefined}>
        <Icon name="work" size={16} />
        <span>New work</span>
        {#if isWork}<kbd class="kb" aria-hidden="true">Ctrl ⇧ O</kbd>{/if}
      </button>
    {/if}
  </div>

  <!-- svelte-ignore a11y_no_static_element_interactions -->
  <div class="lists" bind:this={scroller} onkeydown={listKey}>
    {#if list.error}<div class="notice bad small" role="alert"><div>{list.error} <button class="btn sm" onclick={() => loadList(true)}>Retry</button></div></div>{/if}
    {#if w2.treeError}<div class="notice bad small" role="alert"><div>{w2.treeError}</div></div>{/if}
    {#if list.archived}<button type="button" class="btn ghost sm back" onclick={() => { list.archived = false; loadList(true); }}><span class="flip"><Icon name="chevron" size={14} /></span> Back to conversations</button>{/if}

    {#if workEnabled}
      <RunningAgents activeId={activeWorkId} onpick={close} />
    {/if}

    {#if pinnedItems.length}
      <h2 class="gh">Pinned</h2>
      <ul>
        {#each pinnedItems as it (it.key)}
          {@render rowItem(it)}
        {/each}
      </ul>
    {/if}

    {#if workEnabled && !list.archived}
      <div class="fh">
        <h2 class="gh">Projects</h2>
        <div class="fh-acts">
          {#if w2.profiles.length > 0}
            <div class="prof-wrap">
              <button
                bind:this={pbtn}
                type="button"
                class="prof-pill"
                class:multi={w2.profiles.length > 1}
                aria-haspopup="menu"
                aria-expanded={pmenu}
                onclick={openProfiles}
                data-testid="profile-switcher"
                title="Switch Work profile"
              >
                <span class="pn">{prof ? plainTitle(prof.name) : 'Profile'}</span>
                <Icon name="chevdown" size={12} />
              </button>
              {#if pmenu}
                <div class="mscrim" role="presentation" onclick={() => (pmenu = false)}></div>
                <div class="pmenu fade" role="menu" tabindex="-1" aria-label="Profiles" onkeydown={pkey}>
                  {#each w2.profiles as p (p.id)}
                    <button role="menuitemradio" aria-checked={p.id === w2.profileId} onclick={() => pickProfile(p.id)}>
                      <span class="ck">{#if p.id === w2.profileId}<Icon name="check" size={14} />{/if}</span>
                      <span class="pn">{plainTitle(p.name)}</span>
                      {#if p.id !== w2.profileId && otherActive(p.id)}<span class="tiny muted">{otherActive(p.id)} working</span>{/if}
                    </button>
                  {/each}
                  {#if w2.profiles.length}<hr />{/if}
                  <button role="menuitem" onclick={() => { pmenu = false; npErr = ''; newProfile = true; }}><Icon name="plus" size={15} /> New profile</button>
                  {#if prof}<a role="menuitem" href={`/work/profile/${prof.id}`} onclick={() => { pmenu = false; close(); }}><Icon name="settings" size={15} /> Profile settings</a>{/if}
                </div>
              {/if}
            </div>
          {/if}
          {#if prof}
            <button type="button" class="btn ghost icon sm" aria-label="New project" title="New project" onclick={() => { njErr = ''; newProj = true; }}>
              <Icon name="plus" size={14} />
            </button>
          {/if}
        </div>
      </div>

      {#if prof}
        <ul>
          {#each shownProjects as p (p.id)}
            {@const isOn = activeProjectParam === p.id}
            {@const projBusy = workRows.some((c) => c.project_id === p.id && !!activeFor(c.id))}
            <li class="it" class:on={isOn}>
              <a
                class="ci"
                href={`/work?project=${encodeURIComponent(p.id)}`}
                data-project={p.id}
                aria-current={isOn ? 'page' : undefined}
                onclick={() => { w2.selectedProjectId = p.id; close(); }}
                title={plainTitle(p.name)}
              >
                <span class="pic" aria-hidden="true"><Icon name="folder" size={15} /></span>
                <span class="tt">{plainTitle(p.name)}</span>
                {#if projBusy}<span class="spin-ring" role="status" aria-label="Running"></span>{/if}
              </a>
              <button
                type="button"
                class="more"
                aria-label={`Actions for project ${plainTitle(p.name)}`}
                aria-haspopup="menu"
                aria-expanded={menu?.key === `proj:${p.id}`}
                onclick={(e) => openMenu(e, `proj:${p.id}`, 'proj', p.id)}
              >
                <Icon name="more" size={16} />
              </button>
            </li>
          {/each}
        </ul>
        {#if activeProjects.length > 5}
          <button type="button" class="row-btn show-more" onclick={() => (showAllProjects = !showAllProjects)}>
            <Icon name={showAllProjects ? 'chevron' : 'more'} size={14} />
            <span>{showAllProjects ? 'Show less' : `Show more (${activeProjects.length - 5})`}</span>
          </button>
        {/if}
        {#if !activeProjects.length && !w2.treeLoading}
          <button type="button" class="row-btn muted-btn" onclick={() => { njErr = ''; newProj = true; }}>
            <Icon name="plus" size={14} />
            <span>New project</span>
          </button>
        {/if}
      {:else if w2.profilesLoaded && !w2.profiles.length}
        <p class="tiny muted emp">Create a Work profile to organize projects.</p>
      {/if}
    {/if}

    {#if !list.archived}
      <h2 class="gh">Recents</h2>
    {/if}
    {#each recentGroups as [label, rows] (label)}
      {#if label && (recentGroups.length > 1 || list.archived)}
        <h3 class="dh">{label}</h3>
      {/if}
      <ul>
        {#each rows as it (it.key)}
          {@render rowItem(it)}
        {/each}
      </ul>
    {/each}

    {#if hasMoreRecents && !list.archived}
      <button type="button" class="row-btn show-more" onclick={showMoreRecents} disabled={list.loading}>
        <span>{list.loading ? 'Loading…' : 'Show more'}</span>
      </button>
    {/if}

    {#if !list.loading && !w2.treeLoading && !allRecents.length && !pinnedItems.length && !list.error}
      <p class="tiny muted emp">{list.archived ? 'Nothing is archived.' : 'No conversations yet.'}</p>
    {/if}

    {#if chatEnabled && !list.archived && !list.hasMore && !list.loading && chatRows.length > 0}
      <button type="button" class="linkish tiny arch-link" onclick={() => { list.archived = true; loadList(true); }}>Archived conversations</button>
    {/if}
  </div>

  {#if retention}<p class="tiny muted ret">{retention}</p>{/if}

  <div class="foot">
    {#if acctOpen}
      <div class="mscrim" role="presentation" onclick={() => closeAcct(false)}></div>
      <div class="acct-pop fade" role="menu" tabindex="-1" aria-label="Account" onkeydown={acctKey}>
        <div class="who">
          <strong>{app.me?.user.display_name}</strong>
          <span class="tiny muted">{app.me?.user.email}</span>
        </div>
        {#if themes.length}
          <div class="sec" role="group" aria-label="Theme">
            <span class="lab tiny muted">Theme</span>
            {#each themes as t (t)}
              <button role="menuitemradio" aria-checked={activeTheme === t} onclick={() => pref({ theme: t })}>
                <span class="sw" data-sw={t} aria-hidden="true" style:background={swatch(t)}></span>
                <span>{THEME_LABELS[t] ?? t}</span>
                {#if activeTheme === t}<span class="ck"><Icon name="check" size={14} /></span>{/if}
              </button>
            {/each}
          </div>
        {/if}
        <div class="sec" role="group" aria-label="Density">
          <span class="lab tiny muted">Density</span>
          {#each [['comfortable', 'Comfortable'], ['compact', 'Compact']] as [v, l] (v)}
            <button role="menuitemradio" aria-checked={density === v} onclick={() => pref({ density: v })}>
              <span>{l}</span>
              {#if density === v}<span class="ck"><Icon name="check" size={14} /></span>{/if}
            </button>
          {/each}
        </div>
        {#if expOn || moreLinks.length || helpUrl}
          <div class="sec" role="group" aria-label="Explore">
            {#if expOn}
              <a role="menuitem" href="/experimental" onclick={() => { closeAcct(false); close(); }}><Icon name="sliders" size={15} /> Experiments</a>
            {/if}
            {#each moreLinks as l (l.id)}
              <a role="menuitem" href={l.href} onclick={() => { closeAcct(false); close(); }}><Icon name={l.icon} size={15} /> {l.label}</a>
            {/each}
            {#if helpUrl}
              <a role="menuitem" href={helpUrl} target="_blank" rel="noopener noreferrer"><Icon name="help" size={15} /> Help and support</a>
            {/if}
          </div>
        {/if}
        <div class="sec">
          <a role="menuitem" href="/account" onclick={() => { closeAcct(false); close(); }}><Icon name="user" size={15} /> Account &amp; Shortcuts</a>
          {#if app.me?.admin}
            <a role="menuitem" href="/admin" onclick={() => { closeAcct(false); close(); }}><Icon name="settings" size={15} /> Admin</a>
          {/if}
          <button role="menuitem" onclick={signOut}><Icon name="external" size={15} /> Sign out</button>
        </div>
      </div>
    {/if}
    <button
      bind:this={acctBtn}
      type="button"
      class="acct-btn"
      onclick={toggleAcct}
      aria-haspopup="menu"
      aria-expanded={acctOpen}
      aria-label={`Account: ${app.me?.user.display_name}`}
    >
      <span class="av" aria-hidden="true">{initials}</span>
      <span class="acct-info">
        <span class="acct-name">{app.me?.user.display_name}</span>
        {#if orgBadge}<span class="acct-org">{orgBadge}</span>{/if}
      </span>
      <span class="acct-chev" aria-hidden="true"><Icon name="chevdown" size={14} /></span>
    </button>
  </div>

  <!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions -->
  <div
    class="grip"
    role="separator"
    aria-orientation="vertical"
    aria-label="Resize the sidebar"
    aria-valuemin={220}
    aria-valuemax={420}
    aria-valuenow={width}
    aria-valuetext={`${width} pixels wide`}
    tabindex="0"
    onpointerdown={startResize}
    onkeydown={resizeKey}
  ></div>
</aside>

{#if sheetOpen}<div class="scrim" role="presentation" onclick={close}></div>{/if}

{#if menu}
  {@const item = menu.kind !== 'proj' ? [...pinnedItems, ...allRecents].find((x) => x.key === menu?.key) ?? null : null}
  {@const proj = menu.kind === 'proj' ? w2.projects.find((p) => p.id === menu?.id) ?? null : null}
  <div class="mscrim" role="presentation" onclick={() => (menu = null)}></div>
  <div class="cmenu fade" role="menu" tabindex="-1" style:left="{menu.x}px" style:top="{menu.y}px" onkeydown={menuKey}>
    {#if item && (item.kind === 'chat' || item.kind === 'work')}
      <button role="menuitem" onclick={() => { const x = item; menu = null; renaming = { key: x.key, kind: x.kind as 'chat' | 'work', id: x.id, title: x.title }; }}>
        <Icon name="edit" size={15} /> Rename
      </button>
      {#if f.pinning !== false}
        <button role="menuitem" onclick={() => togglePin(item)}>
          <Icon name="pin" size={15} /> {item.pinned ? 'Unpin' : 'Pin to top'}
        </button>
      {/if}
      {#if item.kind === 'chat' && item.chat && ui.composer?.export}
        <button role="menuitem" onclick={() => exportMd(item.chat!)}><Icon name="download" size={15} /> Export as Markdown</button>
      {/if}
      <button role="menuitem" onclick={() => archiveItem(item)}>
        <Icon name="history" size={15} /> {item.chat?.archived ? 'Restore from archive' : 'Archive'}
      </button>
      {#if item.kind === 'work' || ui.composer?.delete !== false}
        <hr />
        <button
          role="menuitem"
          class="danger"
          disabled={item.kind === 'work' && !!activeFor(item.id)}
          title={item.kind === 'work' && activeFor(item.id) ? 'Stop its run first' : ''}
          onclick={() => { const x = item; menu = null; confirmDel = { kind: x.kind as 'chat' | 'work', id: x.id, title: x.title }; }}
        >
          <Icon name="trash" size={15} /> Delete…
        </button>
      {/if}
    {:else if proj}
      <button role="menuitem" onclick={() => { const x = proj; menu = null; close(); onnewwork(x.id); }}>
        <Icon name="edit" size={15} /> New conversation here
      </button>
      <a role="menuitem" href={`/work/p/${proj.id}`} onclick={() => { menu = null; close(); }}>
        <Icon name="settings" size={15} /> Project settings
      </a>
      <hr />
      <button role="menuitem" onclick={() => { const x = proj; menu = null; confirmArch = x; }}>
        <Icon name="history" size={15} /> Archive…
      </button>
    {/if}
  </div>
{/if}

<Modal bind:open={newProfile} title="New profile">
  <form id="np-form" onsubmit={(e) => { e.preventDefault(); createProfile(); }}>
    <div class="field"><label for="np-name">Name</label><input id="np-name" class="input" bind:value={npName} maxlength="120" required placeholder="For example: Acme research" /></div>
    <div class="field"><label for="np-desc">Description <span class="muted">(optional)</span></label><input id="np-desc" class="input" bind:value={npDesc} maxlength="500" /></div>
    {#if npErr}<p class="err" role="alert">{npErr}</p>{/if}
  </form>
  {#snippet footer()}<button class="btn" onclick={() => (newProfile = false)}>Cancel</button><button class="btn primary" type="submit" form="np-form" disabled={!npName.trim() || npBusy}>Create profile</button>{/snippet}
</Modal>

<Modal bind:open={newProj} title="New project">
  <form id="nj-form" onsubmit={(e) => { e.preventDefault(); createProject(); }}>
    <div class="field"><label for="nj-name">Name</label><input id="nj-name" class="input" bind:value={njName} maxlength="160" required placeholder="Project name" /></div>
    <div class="field"><label for="nj-brief">Brief <span class="muted">(optional)</span></label><textarea id="nj-brief" class="input" bind:value={njBrief} rows="4" placeholder="What the project is for, what good looks like"></textarea></div>
    {#if njErr}<p class="err" role="alert">{njErr}</p>{/if}
  </form>
  {#snippet footer()}<button class="btn" onclick={() => (newProj = false)}>Cancel</button><button class="btn primary" type="submit" form="nj-form" disabled={!njName.trim() || njBusy}>Create project</button>{/snippet}
</Modal>

<Modal open={!!confirmDel} title="Delete this conversation?">
  <p>“{plainTitle(confirmDel?.title)}” and all of its messages and attachments will be deleted from this server. This cannot be undone.</p>
  {#snippet footer()}<button class="btn" onclick={() => (confirmDel = null)}>Cancel</button><button class="btn danger solid" onclick={removeConfirmed}>Delete conversation</button>{/snippet}
</Modal>

<Modal open={!!confirmArch} title="Archive this project?">
  <p>“{plainTitle(confirmArch?.name)}” and its conversations leave the sidebar. Nothing is deleted: its files, knowledge, decisions and findings stay on the server.</p>
  {#snippet footer()}<button class="btn" onclick={() => (confirmArch = null)}>Cancel</button><button class="btn primary" onclick={archiveProject}>Archive project</button>{/snippet}
</Modal>

<style>
  .side { position: relative; width: var(--sidebar-user-w, var(--sidebar-w)); flex: none; display: flex; flex-direction: column; min-height: 0; background: var(--sidebar-bg); border-right: 1px solid var(--border); padding: 8px 8px 6px; gap: 2px; }
  @media (min-width: 900px) { .side.collapsed { display: none; } }

  .sh { display: flex; align-items: center; gap: 4px; min-height: 36px; padding-left: 6px; margin-bottom: 4px; }
  .sb { flex: 1; min-width: 0; overflow: hidden; color: var(--fg); text-decoration: none; display: flex; align-items: center; }
  .only-sheet { display: none; }

  .quick { display: grid; gap: 1px; margin-bottom: 4px; }
  .row-btn { all: unset; box-sizing: border-box; display: flex; align-items: center; gap: 10px; width: 100%; padding: 0 8px; min-height: var(--side-row); border-radius: var(--radius-sm); color: var(--fg); font-size: 14px; cursor: pointer; }
  .row-btn:hover { background: var(--hover); }
  .row-btn:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .new span { flex: 1; }
  .kb { opacity: 0; transition: opacity var(--fast) var(--ease); background: none; border: 0; padding: 0; color: var(--fg-muted); }
  .new:hover .kb, .new:focus-visible .kb { opacity: 1; }
  .show-more, .muted-btn { color: var(--fg-muted); font-size: 13px; }
  .show-more:hover, .muted-btn:hover { color: var(--fg); }

  .lists { flex: 1; overflow-y: auto; min-height: 0; margin: 2px -4px 0; padding: 0 4px; overscroll-behavior: contain; }
  ul { list-style: none; margin: 0; padding: 0; }
  .gh { font-size: 12px; font-weight: 500; color: var(--fg-muted); margin: 14px 8px 4px; }
  .dh { font-size: 11px; font-weight: 500; color: var(--fg-muted); margin: 8px 8px 2px; opacity: 0.85; }
  .fh { display: flex; align-items: center; justify-content: space-between; margin: 14px 4px 4px 8px; gap: 4px; }
  .fh .gh { margin: 0; }
  .fh-acts { display: flex; align-items: center; gap: 2px; position: relative; }

  .prof-wrap { position: relative; }
  .prof-pill { all: unset; box-sizing: border-box; display: inline-flex; align-items: center; gap: 4px; padding: 2px 7px; border-radius: var(--radius-chip); font-size: 12px; color: var(--fg-muted); cursor: pointer; max-width: 120px; }
  .prof-pill:hover, .prof-pill:focus-visible { background: var(--hover); color: var(--fg); }
  .prof-pill:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .prof-pill .pn { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .pmenu { position: absolute; right: 0; top: calc(100% + 4px); z-index: 71; min-width: 200px; max-width: 240px; max-height: 55vh; overflow: auto; background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-menu); box-shadow: var(--shadow); padding: 4px; }
  .pmenu button, .pmenu a { all: unset; box-sizing: border-box; display: flex; align-items: center; gap: 8px; width: 100%; padding: 0 10px; min-height: 32px; border-radius: var(--radius-sm); cursor: pointer; font-size: 14px; color: var(--fg); }
  .pmenu button:hover, .pmenu a:hover, .pmenu button:focus-visible, .pmenu a:focus-visible { background: var(--hover); outline: none; }
  .pmenu .pn { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .pmenu .ck { width: 14px; display: grid; flex: none; }
  .pmenu hr { margin: 4px 0; }

  .it { position: relative; display: flex; align-items: center; border-radius: var(--radius-sm); }
  .it:hover, .it:focus-within { background: var(--hover); }
  .it.on { background: var(--selected); }
  .it.on .tt { font-weight: 500; color: var(--fg); }
  .ci { all: unset; box-sizing: border-box; flex: 1; min-width: 0; display: flex; align-items: center; gap: 8px; padding: 0 8px; min-height: var(--side-row); color: var(--fg-2); cursor: pointer; font-size: 14px; border-radius: var(--radius-sm); text-decoration: none; }
  .ci:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .it:hover .ci, .it.on .ci { color: var(--fg); }
  .mic, .pic { display: grid; flex: none; color: var(--fg-muted); }
  .it:hover .mic, .it.on .mic { color: var(--fg-2); }
  .tt { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

  .spin-ring { width: 12px; height: 12px; border-radius: 50%; border: 1.5px solid var(--border-strong); border-top-color: var(--accent); flex: none; }
  @media (prefers-reduced-motion: no-preference) {
    .spin-ring { animation: sem-spin 0.8s linear infinite; }
    @keyframes sem-spin { to { transform: rotate(360deg); } }
  }

  .more { all: unset; display: grid; place-items: center; width: 26px; height: 26px; margin-right: 3px; border-radius: 6px; color: var(--fg-muted); cursor: pointer; opacity: 0; flex: none; }
  .more:hover { background: var(--selected); color: var(--fg); }
  .more:focus-visible { opacity: 1; outline: 2px solid var(--accent); }
  .it:hover .more, .it:focus-within .more, .more[aria-expanded='true'] { opacity: 1; }
  @media (hover: none) { .more { opacity: 1; } }

  .emp { padding: 4px 8px 8px; margin: 0; }
  .ren { min-height: 32px; margin: 1px 0; font-size: 14px; }
  .back { margin: 4px 0; }
  .flip { display: grid; transform: rotate(180deg); }
  .arch-link { margin: 8px 8px 4px; display: inline-block; }
  .ret { margin: 4px 8px; }

  .foot { position: relative; border-top: 1px solid var(--border); padding-top: 6px; margin-top: 4px; }
  .acct-btn { all: unset; box-sizing: border-box; width: 100%; display: flex; align-items: center; gap: 10px; padding: 6px 8px; border-radius: var(--radius-sm); cursor: pointer; color: var(--fg); }
  .acct-btn:hover { background: var(--hover); }
  .acct-btn:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .av { width: 28px; height: 28px; border-radius: 50%; display: grid; place-items: center; font-size: 11px; font-weight: 600; background: var(--selected); color: var(--fg); flex: none; }
  .acct-info { flex: 1; min-width: 0; display: grid; line-height: 1.25; }
  .acct-name { font-size: 13px; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .acct-org { font-size: 11px; color: var(--fg-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .acct-chev { color: var(--fg-muted); display: grid; transform: rotate(180deg); flex: none; }

  .acct-pop { position: absolute; left: 0; right: 0; bottom: calc(100% + 6px); z-index: 81; max-height: 70dvh; overflow: auto; background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-menu); box-shadow: var(--shadow); padding: 4px; }
  .who { display: grid; padding: 8px 10px; gap: 1px; overflow-wrap: anywhere; }
  .sec { border-top: 1px solid var(--border); padding: 4px 0; display: grid; }
  .lab { padding: 4px 10px 2px; }
  .acct-pop button, .acct-pop a { all: unset; box-sizing: border-box; display: flex; align-items: center; gap: 8px; padding: 0 10px; min-height: 32px; border-radius: var(--radius-sm); cursor: pointer; font-size: 14px; color: var(--fg); text-decoration: none; }
  .acct-pop button:hover, .acct-pop a:hover, .acct-pop button:focus-visible, .acct-pop a:focus-visible { background: var(--hover); outline: none; }
  .acct-pop .ck { margin-left: auto; display: grid; }
  .sw { width: 14px; height: 14px; border-radius: 50%; border: 1px solid var(--border-strong); flex: none; }
  .sw[data-sw='system'] { box-shadow: inset -7px 0 0 #141617; }

  .grip { position: absolute; top: 0; right: -3px; width: 6px; height: 100%; cursor: col-resize; z-index: 2; }
  .grip:hover { background: var(--border-strong); }
  .grip:focus-visible { background: var(--accent); outline: 2px solid var(--accent); outline-offset: 0; }

  .mscrim { position: fixed; inset: 0; z-index: 70; }
  .cmenu { position: fixed; z-index: 71; min-width: 200px; max-width: 260px; max-height: 60vh; overflow: auto; background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-menu); box-shadow: var(--shadow); padding: 4px; }
  .cmenu button, .cmenu a { all: unset; box-sizing: border-box; display: flex; align-items: center; gap: 8px; width: 100%; padding: 0 10px; min-height: 32px; border-radius: var(--radius-sm); cursor: pointer; font-size: 14px; color: var(--fg); text-decoration: none; }
  .cmenu button:hover, .cmenu a:hover, .cmenu button:focus-visible, .cmenu a:focus-visible { background: var(--hover); outline: none; }
  .cmenu .danger { color: var(--danger); }
  .cmenu button:disabled { opacity: 0.5; cursor: not-allowed; }
  .cmenu hr { margin: 4px 0; }

  .scrim { display: none; }
  @media (max-width: 899px) {
    .side { position: fixed; z-index: 60; top: 0; bottom: 0; left: 0; width: min(320px, 88vw); transform: translateX(-102%); visibility: hidden; box-shadow: var(--shadow); }
    .side.sheet { transform: none; visibility: visible; }
    .only-sheet { display: inline-flex; }
    .desk-collapse { display: none; }
    .grip { display: none; }
    .scrim { display: block; position: fixed; inset: 0; background: rgba(10, 12, 12, 0.5); z-index: 55; }
  }
  @media (prefers-reduced-motion: no-preference) { .side { transition: transform 160ms ease-out, visibility 160ms; } }
  @media (pointer: coarse) {
    .ci, .row-btn { min-height: 44px; }
    .more { width: 40px; height: 40px; }
    .kb { display: none; }
    .acct-pop button, .acct-pop a { min-height: 44px; }
  }
</style>
