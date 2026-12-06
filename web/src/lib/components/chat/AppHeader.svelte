<script lang="ts">
  // Slim 48px unified header: left conversation context, top-center Chat | Work pill switcher, and right contextual controls.
  import { tick } from 'svelte';
  import { goto } from '$app/navigation';
  import { page } from '$app/state';
  import { app, loadMe, logout } from '$lib/session.svelte';
  import { del, patch, ApiError } from '$lib/api';
  import { toast } from '$lib/toast.svelte';
  import { THEME_LABELS, PRESETS } from '$lib/theme/theme';
  import { openPalette } from '$lib/palette.svelte';
  import { experimentalAvailable, modeNav, primaryOf, secondaryNav } from '$lib/nav';
  import { list, drop, upsert, moveChatToProject } from '$lib/chat/store.svelte';
  import { errText } from '$lib/chat/thread.svelte';
  import { gate } from '$lib/work2/gate.svelte';
  import { panel, savePanel } from '$lib/work2/panel.svelte';
  import * as W from '$lib/work2/client';
  import { dropConversation, moveWorkConversation, pinWorkConversation, removeWorkConversation, renameWorkConversation, w2 } from '$lib/work2/store.svelte';
  import { plainTitle } from '$lib/mdfix';
  import Icon from '$lib/components/Icon.svelte';
  import Modal from '$lib/components/Modal.svelte';

  let {
    sidebar = true,
    collapsed = false,
    ontoggle,
    onnew,
    title = '',
    modeHrefs = {},
    activeChatId = null,
    activeWorkId = null
  }: {
    sidebar?: boolean;
    collapsed?: boolean;
    ontoggle: () => void;
    onnew?: () => void;
    title?: string;
    modeHrefs?: Partial<Record<'chat' | 'work', string>>;
    activeChatId?: string | null;
    activeWorkId?: string | null;
  } = $props();

  const b = $derived<any>({ ...app.brand, ...(app.me?.ui.brand ?? {}) });
  const ui = $derived(app.me?.ui ?? {});
  const show = $derived<string>(b.header_content ?? 'both');
  const pos = $derived<string>(b.header_position ?? 'left');
  const logo = $derived(app.themeVariant === 'dark' && b.logo_dark_asset ? b.logo_dark_asset : b.logo_asset);
  const name = $derived<string>(b.header_text || b.app_name || 'Semechka');
  const theme = $derived(ui.theme ?? {});
  const retention = $derived(ui.retention?.show && ui.retention.place === 'header' ? ui.retention.text : '');
  const helpUrl = $derived(ui.ui?.help_links !== false ? b.support_url : '');

  const modeTabs = $derived(modeNav(app.me?.ui, { work: gate.enabled }));
  const activeTab = $derived(primaryOf(page.url.pathname));
  const expOn = $derived(experimentalAvailable(app.me?.ui));
  const more = $derived(secondaryNav(app.me?.ui));

  const isWorkConv = $derived(activeTab === 'work' && !!(activeWorkId || title));
  const isChatConv = $derived(activeTab === 'chat' && !!activeChatId);
  const hasConvMenu = $derived(isWorkConv || isChatConv);
  const activeChatRow = $derived(activeChatId ? list.items.find((c) => c.id === activeChatId) ?? null : null);
  const activeWorkRow = $derived(activeWorkId ? w2.conversations.find((c) => c.id === activeWorkId) ?? null : null);
  const convPinned = $derived(isWorkConv ? !!activeWorkRow?.pinned : isChatConv ? !!activeChatRow?.pinned : false);
  const activeConvProjectId = $derived(isWorkConv ? (activeWorkRow?.project_id ?? null) : isChatConv ? (activeChatRow?.project_id ?? null) : null);
  const activeProjects = $derived(gate.enabled ? w2.projects.filter((p) => p.status !== 'archived') : []);

  // ---- account menu (fallback when sidebar is absent/collapsed or on mobile) ----
  let open = $state(false), btn: HTMLButtonElement | undefined = $state();
  const initials = $derived((app.me?.user.display_name ?? '?').split(/\s+/).filter(Boolean).slice(0, 2).map((w: string) => w[0]).join('').toUpperCase());
  async function toggleAcct() {
    open = !open;
    if (open) { await tick(); document.querySelector<HTMLElement>('.amenu [role^="menuitem"]')?.focus(); }
  }
  function closeAcct(focus = true) { open = false; if (focus) btn?.focus(); }
  function acctKey(e: KeyboardEvent) {
    const items = [...document.querySelectorAll<HTMLElement>('.amenu [role^="menuitem"]')];
    const i = items.indexOf(document.activeElement as HTMLElement);
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeAcct(); }
    else if (e.key === 'ArrowDown') { e.preventDefault(); items[(i + 1) % items.length]?.focus(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); items[(i - 1 + items.length) % items.length]?.focus(); }
    else if (e.key === 'Tab') closeAcct(false);
  }
  async function pref(body: Record<string, unknown>) {
    try { await patch('/api/me', body); await loadMe(); } catch (e) { toast(errText(e), 'bad'); }
  }
  async function signOut() { closeAcct(false); await logout(); goto('/login'); }
  const themes = $derived<string[]>(theme.user_choice ? [...(theme.choices ?? []), 'system'] : []);
  const activeTheme = $derived(app.me?.user.prefs?.theme && themes.includes(app.me.user.prefs.theme) ? app.me.user.prefs.theme : theme.default);
  const density = $derived(app.me?.user.prefs?.density ?? ui.density ?? 'comfortable');
  function swatch(t: string) {
    if (t === 'custom') return theme.custom?.light?.brand ?? theme.custom?.light?.bg;
    if (t === 'system') return PRESETS.light.values.bg;
    return (PRESETS as any)[t]?.values.bg;
  }

  // ---- conversation "..." actions menu ----
  let convOpen = $state(false), moveSubOpen = $state(false), convBtn: HTMLButtonElement | undefined = $state();
  let renameOpen = $state(false), renameVal = $state(''), confirmDel = $state(false);
  async function toggleConvMenu() {
    convOpen = !convOpen;
    moveSubOpen = false;
    if (convOpen) { await tick(); document.querySelector<HTMLElement>('.cact-menu [role="menuitem"]')?.focus(); }
  }
  function closeConvMenu(focus = true) { convOpen = false; moveSubOpen = false; if (focus) convBtn?.focus(); }
  function convKey(e: KeyboardEvent) {
    const items = [...document.querySelectorAll<HTMLElement>('.cact-menu [role="menuitem"]')];
    const i = items.indexOf(document.activeElement as HTMLElement);
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); closeConvMenu(); }
    else if (e.key === 'ArrowDown') { e.preventDefault(); items[(i + 1) % items.length]?.focus(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); items[(i - 1 + items.length) % items.length]?.focus(); }
    else if (e.key === 'Tab') closeConvMenu(false);
  }

  async function togglePinConv() {
    closeConvMenu(false);
    try {
      if (isWorkConv && activeWorkId) {
        await pinWorkConversation(activeWorkId, !convPinned);
      } else if (isChatConv && activeChatId) {
        const r = await patch(`/api/chat/conversations/${activeChatId}`, { pinned: !convPinned });
        const { ok: _ok, ...row } = r;
        upsert(row);
      }
    } catch (e) { toast(isWorkConv ? W.errMsg(e) : errText(e), 'bad'); }
  }

  function startRename() {
    closeConvMenu(false);
    renameVal = title || '';
    renameOpen = true;
  }
  async function saveRename() {
    const t = renameVal.trim();
    renameOpen = false;
    if (!t) return;
    try {
      if (isWorkConv && activeWorkId) {
        const c = await renameWorkConversation(activeWorkId, t);
        w2.title = c.title;
      } else if (isChatConv && activeChatId) {
        const r = await patch(`/api/chat/conversations/${activeChatId}`, { title: t });
        const { ok: _ok, ...row } = r;
        upsert(row);
        list.title = t;
      }
    } catch (e) { toast(isWorkConv ? W.errMsg(e) : errText(e), 'bad'); }
  }

  async function exportChatMd() {
    closeConvMenu(false);
    if (!activeChatId) return;
    try {
      const r = await fetch(`/api/chat/conversations/${activeChatId}/export?format=md`, { credentials: 'same-origin' });
      if (!r.ok) throw new ApiError(r.status, (await r.json().catch(() => ({}))).detail);
      const a = document.createElement('a'); a.href = URL.createObjectURL(await r.blob());
      a.download = `${(title || '').replace(/[^\w.-]+/g, '_').slice(0, 50) || 'conversation'}.md`;
      a.click(); URL.revokeObjectURL(a.href);
    } catch (e) { toast(errText(e), 'bad'); }
  }

  async function moveConvToProject(pid: string | null) {
    closeConvMenu(false);
    try {
      if (isWorkConv && activeWorkId) {
        await moveWorkConversation(activeWorkId, pid);
        const target = pid ? activeProjects.find((p) => p.id === pid) : null;
        toast(target ? `Moved to ${plainTitle(target.name)}` : 'Removed from project');
      } else if (isChatConv && activeChatId) {
        await moveChatToProject(activeChatId, pid);
        const target = pid ? activeProjects.find((p) => p.id === pid) : null;
        toast(target ? `Moved to ${plainTitle(target.name)}` : 'Removed from project');
      }
    } catch (e) {
      if (!isWorkConv) toast(errText(e), 'bad');
    }
  }

  async function archiveConv() {
    closeConvMenu(false);
    try {
      if (isWorkConv && activeWorkId) {
        await W.updateConversation(activeWorkId, { archived: true });
        dropConversation(activeWorkId);
        toast('Archived');
        goto('/work');
      } else if (isChatConv && activeChatId) {
        await patch(`/api/chat/conversations/${activeChatId}`, { archived: true });
        drop(activeChatId);
        toast('Archived');
        goto('/chat');
      }
    } catch (e) { toast(isWorkConv ? W.errMsg(e) : errText(e), 'bad'); }
  }

  async function deleteConv() {
    confirmDel = false;
    try {
      if (isWorkConv && activeWorkId) {
        await removeWorkConversation(activeWorkId);
        toast('Conversation deleted');
        goto('/work');
      } else if (isChatConv && activeChatId) {
        await del(`/api/chat/conversations/${activeChatId}`);
        drop(activeChatId);
        toast('Conversation deleted');
        goto('/chat');
      }
    } catch (e) { toast(isWorkConv ? W.errMsg(e) : errText(e), 'bad'); }
  }

  function toggleWorkPanel() {
    panel.open = !panel.open;
    savePanel();
  }
</script>

{#snippet brand()}
  {#if show !== 'none'}
    <a href="/" class="brand" aria-label={`${(show !== 'logo' || !logo) && name ? name : (b.app_name || name)}: home`} style:gap="{b.logo_gap ?? 8}px">
      {#if logo && show !== 'text'}<img src={`/api/assets/${logo}`} alt="" style:height="{b.logo_height ?? 24}px" />{/if}
      {#if show !== 'logo' || !logo}<span class="bn" style:font-size="{b.header_text_size ?? 15}px" style:font-weight={b.header_text_weight ?? '600'}>{name}</span>{/if}
    </a>
  {/if}
{/snippet}

<header class="hdr" style:height="{b.header_height ?? 48}px" style:padding-inline="{b.header_padding ?? 12}px">
  <div class="l">
    {#if sidebar}
      <button class="btn ghost icon sm sbt" class:desk={collapsed} onclick={ontoggle} aria-label={collapsed ? 'Show the sidebar' : 'Show conversations'} title="Conversations (Ctrl+Shift+S)">
        <Icon name="sidebar" size={18} />
      </button>
      {#if collapsed && onnew}
        <button class="btn ghost icon sm desk-only" onclick={onnew} aria-label="New conversation" title="New conversation (Ctrl+Shift+O)">
          <Icon name="edit" size={17} />
        </button>
      {/if}
    {/if}
    {#if (!sidebar || collapsed || (name && name !== b.short_name)) && pos !== 'right'}{@render brand()}{/if}
    {#if title && (activeTab === 'chat' || activeTab === 'work')}
      <span class="ttl" title={title}>{title}</span>
    {/if}
  </div>

  <div class="center">
    {#if modeTabs.length}
      <nav class="mode-pill" aria-label="Main">
        <div class="pill-track">
          {#each modeTabs as t (t.id)}
            <a
              href={(t.id === 'chat' || t.id === 'work') && modeHrefs[t.id] ? modeHrefs[t.id] : t.href}
              class="pill-tab"
              class:on={activeTab === t.id}
              aria-current={activeTab === t.id ? 'page' : undefined}
              data-nav={t.id}
            >{t.label}</a>
          {/each}
        </div>
      </nav>
    {/if}
  </div>

  <div class="r">
    {#if retention}<span class="tiny muted ret">{retention}</span>{/if}
    {#if pos === 'right' && (!sidebar || collapsed || (name && name !== b.short_name))}{@render brand()}{/if}
    {#if expOn}
      <a
        href="/experimental"
        class="btn ghost sm exp-btn"
        class:on={activeTab === 'experimental'}
        aria-current={activeTab === 'experimental' ? 'page' : undefined}
        data-nav="experimental"
        title="Experiments"
      >
        <Icon name="sliders" size={14} />
        <span class="exp-lbl">Experiments</span>
      </a>
    {/if}
    {#if hasConvMenu}
      <div class="cact">
        <button
          bind:this={convBtn}
          type="button"
          class="btn ghost icon sm"
          onclick={toggleConvMenu}
          aria-haspopup="menu"
          aria-expanded={convOpen}
          aria-label="Conversation actions"
          title="Conversation actions"
        >
          <Icon name="more" size={17} />
        </button>
        {#if convOpen}
          <div class="mscrim" role="presentation" onclick={() => closeConvMenu(false)}></div>
          <div class="amenu cact-menu fade" role="menu" tabindex="-1" aria-label="Conversation actions" onkeydown={convKey}>
            <div class="sec top-sec">
              {#if ui.ui?.pinning !== false}
                <button role="menuitem" onclick={togglePinConv}><Icon name="pin" size={15} /> {convPinned ? 'Unpin' : 'Pin to top'}</button>
              {/if}
              <button role="menuitem" onclick={startRename}><Icon name="edit" size={15} /> Rename</button>
              {#if gate.enabled && (activeProjects.length > 0 || activeConvProjectId)}
                <button role="menuitem" aria-expanded={moveSubOpen} onclick={() => (moveSubOpen = !moveSubOpen)}>
                  <Icon name="folder" size={15} /> Move to project <span class="ck" class:rot90={moveSubOpen}><Icon name="chevron" size={13} /></span>
                </button>
                {#if moveSubOpen}
                  <div class="sub-proj" role="group" aria-label="Move to project">
                    {#each activeProjects as p (p.id)}
                      <button role="menuitem" class="sub-it" onclick={() => moveConvToProject(p.id)}>
                        <span class="sub-nm">{plainTitle(p.name)}</span>
                        {#if activeConvProjectId === p.id}<span class="ck"><Icon name="check" size={13} /></span>{/if}
                      </button>
                    {/each}
                    {#if activeConvProjectId}
                      <button role="menuitem" class="sub-it" onclick={() => moveConvToProject(null)}>
                        <span>Remove from project</span>
                      </button>
                    {/if}
                  </div>
                {/if}
              {/if}
              {#if isChatConv && ui.composer?.export}
                <button role="menuitem" onclick={exportChatMd}><Icon name="download" size={15} /> Export as Markdown</button>
              {/if}
              <button role="menuitem" onclick={archiveConv}><Icon name="archive" size={15} /> Archive</button>
              {#if isWorkConv || ui.composer?.delete !== false}
                <hr />
                <button role="menuitem" class="danger" onclick={() => { closeConvMenu(false); confirmDel = true; }}><Icon name="trash" size={15} /> Delete…</button>
              {/if}
            </div>
          </div>
        {/if}
      </div>
    {/if}
    <button class="btn ghost icon sm" onclick={openPalette} aria-label="Search and commands" title="Search and commands (Ctrl+Space)">
      <Icon name="search" size={17} />
    </button>
    {#if isWorkConv}
      <button
        type="button"
        class="btn ghost icon sm"
        class:panel-on={panel.open}
        aria-pressed={panel.open}
        onclick={toggleWorkPanel}
        aria-label={panel.open ? 'Hide Work panel' : 'Show Work panel'}
        title={panel.open ? 'Hide Work panel' : 'Show Work panel'}
        data-testid="header-panel-toggle"
      >
        <Icon name="panel" size={17} />
      </button>
    {/if}
    <div class="acct" class:hdr-acct-hide={sidebar && !collapsed}>
      <button bind:this={btn} class="av" onclick={toggleAcct} aria-haspopup="menu" aria-expanded={open}>
        <span aria-hidden="true">{initials}</span>
        <span class="sr-only">Account: {app.me?.user.display_name}</span>
      </button>
      {#if open}
        <div class="mscrim" role="presentation" onclick={() => closeAcct(false)}></div>
        <div class="amenu fade" role="menu" tabindex="-1" aria-label="Account" onkeydown={acctKey}>
          <div class="who"><strong>{app.me?.user.display_name}</strong><span class="tiny muted">{app.me?.user.email}</span></div>
          {#if themes.length}
            <div class="sec" role="group" aria-label="Theme">
              <span class="lab tiny muted">Theme</span>
              {#each themes as t (t)}
                <button role="menuitemradio" aria-checked={activeTheme === t} onclick={() => pref({ theme: t })}>
                  <span class="sw" data-sw={t} aria-hidden="true" style:background={swatch(t)}></span>{THEME_LABELS[t] ?? t}{#if activeTheme === t}<span class="ck"><Icon name="check" size={14} /></span>{/if}
                </button>
              {/each}
            </div>
          {/if}
          <div class="sec" role="group" aria-label="Density">
            <span class="lab tiny muted">Density</span>
            {#each [['comfortable', 'Comfortable'], ['compact', 'Compact']] as [v, l] (v)}
              <button role="menuitemradio" aria-checked={density === v} onclick={() => pref({ density: v })}>{l}{#if density === v}<span class="ck"><Icon name="check" size={14} /></span>{/if}</button>
            {/each}
          </div>
          {#if more.length || expOn}
            <div class="sec" role="group" aria-label="More">
              {#if expOn}<a role="menuitem" href="/experimental" onclick={() => closeAcct(false)}><Icon name="sliders" size={15} /> Experiments</a>{/if}
              {#each more as l (l.id)}<a role="menuitem" href={l.href} onclick={() => closeAcct(false)}><Icon name={l.icon} size={15} /> {l.label}</a>{/each}
            </div>
          {/if}
          <div class="sec">
            <a role="menuitem" href="/account" onclick={() => closeAcct(false)}><Icon name="user" size={15} /> Account and security</a>
            {#if app.me?.admin}<a role="menuitem" href="/admin" onclick={() => closeAcct(false)}><Icon name="settings" size={15} /> Administration</a>{/if}
            {#if helpUrl}<a role="menuitem" href={helpUrl} target="_blank" rel="noopener noreferrer"><Icon name="help" size={15} /> Help and support</a>{/if}
            <button role="menuitem" onclick={signOut}><Icon name="logout" size={15} /> Sign out</button>
          </div>
        </div>
      {/if}
    </div>
  </div>
</header>

<Modal bind:open={renameOpen} title="Rename conversation">
  <form id="hdr-ren-form" onsubmit={(e) => { e.preventDefault(); saveRename(); }}>
    <div class="field">
      <label for="hdr-ren-in">Title</label>
      <!-- svelte-ignore a11y_autofocus -->
      <input id="hdr-ren-in" class="input" bind:value={renameVal} maxlength="200" required autofocus />
    </div>
  </form>
  {#snippet footer()}<button class="btn" onclick={() => (renameOpen = false)}>Cancel</button><button class="btn primary" type="submit" form="hdr-ren-form" disabled={!renameVal.trim()}>Save</button>{/snippet}
</Modal>

<Modal bind:open={confirmDel} title="Delete this conversation?">
  <p>“{plainTitle(title) || 'Untitled'}” and all of its messages and attachments will be deleted from this server. This cannot be undone.</p>
  {#snippet footer()}<button class="btn" onclick={() => (confirmDel = false)}>Cancel</button><button class="btn danger solid" onclick={deleteConv}>Delete conversation</button>{/snippet}
</Modal>

<style>
  .hdr {
    flex: none;
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr);
    align-items: center;
    gap: 8px;
    background: var(--header-bg);
    min-height: 40px;
  }
  .l, .r { display: flex; align-items: center; gap: 6px; min-width: 0; }
  .r { justify-content: flex-end; }
  .center { display: flex; justify-content: center; align-items: center; min-width: 0; }

  .pill-track {
    display: inline-flex;
    align-items: center;
    gap: 2px;
    padding: 3px;
    border-radius: 999px;
    background: var(--bg-2);
    border: 1px solid var(--border);
  }
  .pill-tab {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    min-height: 26px;
    padding: 0 13px;
    border-radius: 999px;
    color: var(--fg-2);
    text-decoration: none;
    font-size: 13px;
    font-weight: 500;
    white-space: nowrap;
    transition: background-color var(--fast) var(--ease), color var(--fast) var(--ease);
  }
  .pill-tab:hover { color: var(--fg); }
  .pill-tab.on {
    background: var(--card-bg);
    color: var(--fg);
    font-weight: 600;
    box-shadow: var(--shadow-sm);
  }
  .pill-tab:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }

  .brand { display: inline-flex; align-items: center; color: var(--fg); text-decoration: none; min-width: 0; border-radius: var(--radius-sm); flex: none; max-width: 220px; }
  .brand img { display: block; max-width: 180px; object-fit: contain; flex: none; }
  .bn { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; letter-spacing: -0.01em; }
  .ttl { color: var(--fg); font-size: 14px; font-weight: 500; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; padding-left: 4px; min-width: 0; }
  .brand + .ttl { color: var(--fg-muted); font-weight: 400; padding-left: 10px; margin-left: 2px; border-left: 1px solid var(--border); }
  .sbt:not(.desk) { display: none; }
  .ret { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 30ch; }

  .exp-btn { color: var(--fg-muted); font-size: 13px; min-height: 28px; }
  .exp-btn.on { color: var(--fg); background: var(--selected); }
  .panel-on { background: var(--selected); color: var(--fg); }

  .acct, .cact { position: relative; }
  @media (min-width: 900px) { .hdr-acct-hide { display: none; } }
  .av { all: unset; box-sizing: border-box; width: 30px; height: 30px; border-radius: 50%; display: grid; place-items: center; font-size: 12px; font-weight: 600;
    background: var(--selected); color: var(--fg); cursor: pointer; }
  .av:hover { background: var(--hover); box-shadow: inset 0 0 0 1px var(--border); }
  .av:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .mscrim { position: fixed; inset: 0; z-index: 80; }
  .amenu { position: absolute; right: 0; top: calc(100% + 6px); z-index: 81; width: 250px; max-height: calc(100dvh - 72px); overflow: auto; background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-menu); box-shadow: var(--shadow); padding: 4px; }
  .cact-menu { width: 210px; }
  .who { display: grid; padding: 8px 10px; gap: 1px; overflow-wrap: anywhere; }
  .sec { border-top: 1px solid var(--border); padding: 4px 0; display: grid; }
  .top-sec { border-top: 0; padding: 0; }
  .sec hr { margin: 4px 0; }
  .lab { padding: 4px 10px 2px; }
  .amenu button, .amenu a { all: unset; box-sizing: border-box; display: flex; align-items: center; gap: 8px; padding: 0 10px; min-height: 32px; border-radius: var(--radius-sm); cursor: pointer; font-size: 14px; color: var(--fg); text-decoration: none; }
  .amenu button:hover, .amenu a:hover, .amenu button:focus-visible, .amenu a:focus-visible { background: var(--hover); outline: none; }
  .amenu .danger { color: var(--danger); }
  .sub-proj { display: grid; padding-left: 16px; border-left: 1px solid var(--border); margin: 2px 0 4px 12px; }
  .sub-it { min-height: 28px !important; font-size: 13px !important; }
  .sub-nm { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .rot90 { transform: rotate(90deg); }
  .ck { margin-left: auto; display: grid; }
  .sw { width: 14px; height: 14px; border-radius: 50%; border: 1px solid var(--border-strong); flex: none; }
  .sw[data-sw='system'] { box-shadow: inset -7px 0 0 #141617; }

  @media (max-width: 899px) {
    .sbt { display: inline-flex !important; }
    .desk-only, .ttl, .ret, .exp-btn { display: none; }
  }
  @media (max-width: 479px) {
    .hdr { grid-template-columns: auto 1fr auto; }
    .pill-tab { padding: 0 10px; font-size: 12.5px; }
  }
  @media (pointer: coarse) { .amenu button, .amenu a { min-height: 44px; } .av { width: 40px; height: 40px; } .pill-tab { min-height: 40px; } }
</style>
