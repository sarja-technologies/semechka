<script lang="ts">
  // Work's sidebar, built like Chat's (same rows, search, kebab menus, resize grip, sheet on narrow screens): the profile at the
  // top, then the profile's projects with their conversations, then conversations that belong to no project. A dot marks a
  // conversation whose run is still working in the background (GET /runs?active=1).
  import { tick, untrack } from 'svelte';
  import { goto } from '$app/navigation';
  import { app } from '$lib/session.svelte';
  import { toast } from '$lib/toast.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import Modal from '$lib/components/Modal.svelte';
  import Wordmark from '$lib/components/Wordmark.svelte';
  import StatusMark from './StatusMark.svelte';
  import RunningAgents from './RunningAgents.svelte';
  import * as W from '$lib/work2/client';
  import { loadPanel, panel } from '$lib/work2/panel.svelte';
  import { activeFor, activeProfile, dropConversation, dropProject, selectProfile, toggleOpen, upsertConversation, upsertProfile, upsertProject, w2 } from '$lib/work2/store.svelte';
  import type { Conversation, Project } from '$lib/work2/types';
  import { plainTitle, titleMatches } from '$lib/mdfix';
  import { chatRowOpen } from '$lib/work2/sidebarOpen';

  let { activeId = null, onnew, oncollapse }: { activeId?: string | null; onnew: (projectId?: string | null) => void; oncollapse: () => void } = $props();
  const ui = $derived(app.me.ui);
  // the sidebar can show before any conversation has loaded the panel's saved state: load it, so a save here keeps the rest
  $effect(() => { if (app.me) untrack(() => loadPanel()); });
  const prof = $derived(activeProfile());
  const close = () => (w2.sheet = false);

  // ---- search: filters what is listed (titles and project names) -------------------------------------------------------
  let q = $state('');
  const match = (s: string) => !q.trim() || s.toLowerCase().includes(q.trim().toLowerCase());
  const convsOf = (pid: string | null) => w2.conversations.filter((c) => (c.project_id ?? null) === pid && titleMatches(c.title, q));
  // archived projects are not listed here (their chats leave the sidebar with them)
  const projs = $derived(w2.projects.filter((p) => p.status !== 'archived' && (match(p.name) || convsOf(p.id).length)));
  const loose = $derived(convsOf(null));
  const runBadge = (c: Conversation) => { const r = activeFor(c.id); return r ? (r.pending_approvals ? 'waiting_approval' : r.status === 'paused' ? 'paused' : 'running') : null; };
  const otherActive = (pid: string) => w2.active.filter((r) => r.profile_id === pid).length;
  // only one row looks open: the open agent's row under Running agents, or else the open conversation's row
  const chatOn = (cid: string) => chatRowOpen(cid, w2.active, activeId, panel.agent);

  // ---- profile switcher ---------------------------------------------------------------------------------------------
  let pmenu = $state(false), pbtn: HTMLButtonElement | undefined = $state();
  async function openProfiles() { pmenu = !pmenu; if (pmenu) { await tick(); document.querySelector<HTMLElement>('.pmenu [role^="menuitem"]')?.focus(); } }
  function pkey(e: KeyboardEvent) {
    const items = [...document.querySelectorAll<HTMLElement>('.pmenu [role^="menuitem"]')];
    const i = items.indexOf(document.activeElement as HTMLElement);
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); pmenu = false; pbtn?.focus(); }
    else if (e.key === 'ArrowDown') { e.preventDefault(); items[(i + 1) % items.length]?.focus(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); items[(i - 1 + items.length) % items.length]?.focus(); }
  }
  async function pickProfile(id: string) { pmenu = false; if (id !== w2.profileId) { await selectProfile(id); goto('/work'); } }

  // ---- create profile / project ------------------------------------------------------------------------------------
  let newProfile = $state(false), npName = $state(''), npDesc = $state(''), npErr = $state(''), npBusy = $state(false);
  async function createProfile() {
    npErr = ''; npBusy = true;
    try { const p = await W.createProfile({ name: npName.trim(), description: npDesc.trim() }); upsertProfile(p); newProfile = false; npName = npDesc = ''; await selectProfile(p.id); close(); goto('/work'); }
    catch (e) { npErr = W.errMsg(e); } finally { npBusy = false; }
  }
  let newProj = $state(false), njName = $state(''), njBrief = $state(''), njErr = $state(''), njBusy = $state(false);
  async function createProject() {
    if (!w2.profileId) return;
    njErr = ''; njBusy = true;
    try { const p = await W.createProject(w2.profileId, { name: njName.trim(), brief: njBrief.trim() }); upsertProject(p); toggleOpen(p.id, true); newProj = false; njName = njBrief = ''; close(); onnew(p.id); }
    catch (e) { njErr = W.errMsg(e); } finally { njBusy = false; }
  }

  // ---- row menus ----------------------------------------------------------------------------------------------------
  let menu = $state<{ id: string; kind: 'conv' | 'proj'; x: number; y: number } | null>(null);
  function openMenu(e: MouseEvent, id: string, kind: 'conv' | 'proj') {
    const r = (e.currentTarget as HTMLElement).getBoundingClientRect();
    menu = menu?.id === id ? null : { id, kind, x: Math.min(r.left, innerWidth - 230), y: Math.min(r.bottom + 4, innerHeight - 200) };
    tick().then(() => document.querySelector<HTMLElement>('.wmenu [role="menuitem"]')?.focus());
  }
  function menuKey(e: KeyboardEvent) {
    const items = [...document.querySelectorAll<HTMLElement>('.wmenu [role="menuitem"]')];
    const i = items.indexOf(document.activeElement as HTMLElement);
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); menu = null; }
    else if (e.key === 'ArrowDown') { e.preventDefault(); items[(i + 1) % items.length]?.focus(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); items[(i - 1 + items.length) % items.length]?.focus(); }
  }
  let renaming = $state<{ id: string; title: string } | null>(null), confirmDel = $state<Conversation | null>(null), confirmArch = $state<Project | null>(null);
  async function saveRename() {
    const r = renaming; renaming = null;
    if (!r || !r.title.trim()) return;
    try { const c = await W.updateConversation(r.id, { title: r.title.trim() }); upsertConversation(c); if (r.id === activeId) w2.title = c.title; } catch (e) { toast(W.errMsg(e), 'bad'); }
  }
  async function removeConv() {
    const c = confirmDel; confirmDel = null; if (!c) return;
    try { await W.deleteConversation(c.id); dropConversation(c.id); toast('Conversation deleted'); if (c.id === activeId) goto('/work'); } catch (e) { toast(W.errMsg(e), 'bad'); }
  }
  async function archiveProject() {
    const p = confirmArch; confirmArch = null; if (!p) return;
    try { await W.updateProject(p.id, { status: 'archived' }); dropProject(p.id); toast(`${plainTitle(p.name)} archived`); goto('/work'); } catch (e) { toast(W.errMsg(e), 'bad'); }
  }

  // ---- keyboard: arrows move between rows ------------------------------------------------------------------------------
  let scroller: HTMLDivElement | undefined = $state();
  function listKey(e: KeyboardEvent) {
    if (!(e.target as HTMLElement).matches('.ci')) return;
    const links = [...(scroller?.querySelectorAll<HTMLElement>('.ci') ?? [])];
    const i = links.indexOf(e.target as HTMLElement);
    const go = (j: number) => { e.preventDefault(); links[Math.max(0, Math.min(links.length - 1, j))]?.focus(); };
    if (e.key === 'ArrowDown') go(i + 1); else if (e.key === 'ArrowUp') go(i - 1); else if (e.key === 'Home') go(0); else if (e.key === 'End') go(links.length - 1);
  }

  // ---- width (shared with Chat's sidebar: one sidebar width per browser) ----------------------------------------------------
  let width = $state(260);
  $effect(() => { const r = getComputedStyle(document.documentElement); width = parseInt(r.getPropertyValue('--sidebar-user-w') || r.getPropertyValue('--sidebar-w')) || 260; });
  function setW(w: number) { const root = document.documentElement; w = Math.max(220, Math.min(420, w)); root.style.setProperty('--sidebar-user-w', `${w}px`); width = w; }
  function save() { try { localStorage.setItem('sem.sidebar.w', `${width}px`); } catch { /* storage unavailable */ } }
  function startResize(e: PointerEvent) {
    const el = e.currentTarget as HTMLElement; el.setPointerCapture(e.pointerId);
    const move = (ev: PointerEvent) => setW(ev.clientX);
    const up = () => { el.removeEventListener('pointermove', move); el.removeEventListener('pointerup', up); save(); };
    el.addEventListener('pointermove', move); el.addEventListener('pointerup', up);
  }
  function resizeKey(e: KeyboardEvent) { if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return; e.preventDefault(); setW(width + (e.key === 'ArrowRight' ? 16 : -16)); save(); }
</script>

{#snippet conv(c: Conversation)}
  {@const badge = runBadge(c)}
  <li class="it" class:on={chatOn(c.id)}>
    {#if renaming?.id === c.id}
      <!-- svelte-ignore a11y_autofocus -->
      <input class="input ren" bind:value={renaming.title} maxlength="200" aria-label="Conversation name" autofocus
        onkeydown={(e) => { if (e.key === 'Enter') saveRename(); else if (e.key === 'Escape') { e.stopPropagation(); renaming = null; } }} onblur={saveRename} />
    {:else}
      <a class="ci" href={`/work/c/${c.id}`} data-id={c.id} aria-current={chatOn(c.id) ? 'page' : undefined} onclick={close} title={plainTitle(c.title)}>
        <span class="cic"><Icon name="chat" size={14} /></span><span class="tt">{plainTitle(c.title) || 'Untitled'}</span>{#if badge}<StatusMark status={badge} bare />{/if}
      </a>
      <button class="more" aria-label={`Actions for ${plainTitle(c.title)}`} aria-haspopup="menu" aria-expanded={menu?.id === c.id} onclick={(e) => openMenu(e, c.id, 'conv')}><Icon name="more" size={16} /></button>
    {/if}
  </li>
{/snippet}

<aside class="side" class:sheet={w2.sheet} aria-label="Work">
  <div class="sh">
    {#if ui.brand?.sidebar_brand}<a class="sb" href="/" aria-label="Home"><Wordmark size={15} /></a>{:else}<span class="grow"></span>{/if}
    <button class="btn ghost icon sm" onclick={oncollapse} aria-label="Hide the sidebar" title="Hide the sidebar (Ctrl+Shift+S)"><Icon name="sidebar" size={17} /></button>
    <button class="btn ghost icon sm only-sheet" onclick={close} aria-label="Close"><Icon name="x" size={17} /></button>
  </div>

  <div class="prof">
    <button bind:this={pbtn} class="row-btn pbtn" aria-haspopup="menu" aria-expanded={pmenu} onclick={openProfiles} data-testid="profile-switcher">
      <Icon name="work" size={16} /><span class="pn">{prof ? plainTitle(prof.name) : w2.profiles.length ? 'Choose a profile' : 'No profile yet'}</span><Icon name="chevdown" size={14} />
    </button>
    {#if pmenu}
      <div class="mscrim" role="presentation" onclick={() => (pmenu = false)}></div>
      <div class="pmenu fade" role="menu" tabindex="-1" aria-label="Profiles" onkeydown={pkey}>
        {#each w2.profiles as p (p.id)}
          <button role="menuitemradio" aria-checked={p.id === w2.profileId} onclick={() => pickProfile(p.id)}>
            <span class="ck">{#if p.id === w2.profileId}<Icon name="check" size={14} />{/if}</span><span class="pn">{plainTitle(p.name)}</span>
            {#if p.id !== w2.profileId && otherActive(p.id)}<span class="tiny muted">{otherActive(p.id)} working</span>{/if}
          </button>
        {/each}
        {#if w2.profiles.length}<hr />{/if}
        <button role="menuitem" onclick={() => { pmenu = false; npErr = ''; newProfile = true; }}><Icon name="plus" size={15} /> New profile</button>
        {#if prof}<a role="menuitem" href={`/work/profile/${prof.id}`} onclick={() => { pmenu = false; close(); }}><Icon name="settings" size={15} /> Profile settings</a>{/if}
      </div>
    {/if}
  </div>

  {#if prof}
    <button class="row-btn new" onclick={() => { close(); onnew(null); }} aria-keyshortcuts="Control+Shift+O"><Icon name="edit" size={16} /><span>New conversation</span><kbd class="kb" aria-hidden="true">Ctrl ⇧ O</kbd></button>
    <div class="search"><Icon name="search" size={15} />
      <label class="sr-only" for="wk-side-q">Search projects and conversations</label>
      <input id="wk-side-q" data-search type="search" placeholder="Search" bind:value={q} />
    </div>
  {/if}

  <!-- svelte-ignore a11y_no_static_element_interactions -->
  <div class="lists" bind:this={scroller} onkeydown={listKey}>
    {#if w2.treeError}<div class="notice bad small" role="alert"><div>{w2.treeError}</div></div>{/if}
    <RunningAgents {activeId} onpick={close} />
    {#if prof}
      <div class="fh"><h2 class="gh">Projects</h2><button class="btn ghost icon sm" aria-label="New project" title="New project" onclick={() => { njErr = ''; newProj = true; }}><Icon name="plus" size={14} /></button></div>
      <ul>
        {#each projs as p (p.id)}
          {@const open = !!w2.open[p.id] || (!!q.trim() && convsOf(p.id).length > 0)}
          <li class="fd">
            <div class="it">
              <button class="ci fbtn" aria-expanded={open} onclick={() => toggleOpen(p.id)} data-project={p.id}><span class="chev" class:shut={!open}><Icon name="chevdown" size={13} /></span><span class="pic"><Icon name="folder" size={15} /></span><span class="tt">{plainTitle(p.name)}</span>
                {#if !open && w2.conversations.some((c) => c.project_id === p.id && activeFor(c.id))}<StatusMark status="running" bare />{/if}</button>
              <button class="more" aria-label={`Actions for project ${plainTitle(p.name)}`} aria-haspopup="menu" aria-expanded={menu?.id === p.id} onclick={(e) => openMenu(e, p.id, 'proj')}><Icon name="more" size={16} /></button>
            </div>
            {#if open}
              <ul class="sub">
                {#each convsOf(p.id) as c (c.id)}{@render conv(c)}{/each}
                <li><button class="ci add" onclick={() => { close(); onnew(p.id); }}><Icon name="plus" size={13} /><span class="tt">New conversation</span></button></li>
              </ul>
            {/if}
          </li>
        {/each}
      </ul>
      {#if !w2.projects.some((p) => p.status !== 'archived') && !w2.treeLoading}<p class="tiny muted emp">A project keeps a brief, files, decisions and findings for several conversations.</p>{/if}
      <h2 class="gh">Conversations</h2>
      <ul>{#each loose as c (c.id)}{@render conv(c)}{/each}</ul>
      {#if !loose.length && !w2.treeLoading}<p class="tiny muted emp">{q ? 'Nothing matches that search.' : 'Conversations outside a project appear here.'}</p>{/if}
      {#if w2.treeLoading}<p class="tiny muted emp" role="status">Loading…</p>{/if}
    {:else if w2.profilesLoaded && !w2.profiles.length}
      <p class="tiny muted emp">Work happens inside a profile: who the agents work for and what they know.</p>
    {/if}
  </div>
  <!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions -->
  <div class="grip" role="separator" aria-orientation="vertical" aria-label="Resize the sidebar" aria-valuemin={220} aria-valuemax={420} aria-valuenow={width} aria-valuetext={`${width} pixels wide`} tabindex="0" onpointerdown={startResize} onkeydown={resizeKey}></div>
</aside>
{#if w2.sheet}<div class="scrim" role="presentation" onclick={close}></div>{/if}

{#if menu}
  {@const c = menu.kind === 'conv' ? w2.conversations.find((x) => x.id === menu?.id) : null}
  {@const p = menu.kind === 'proj' ? w2.projects.find((x) => x.id === menu?.id) : null}
  <div class="mscrim" role="presentation" onclick={() => (menu = null)}></div>
  <div class="wmenu fade" role="menu" tabindex="-1" style:left="{menu.x}px" style:top="{menu.y}px" onkeydown={menuKey}>
    {#if c}
      <button role="menuitem" onclick={() => { const x = c; menu = null; renaming = { id: x.id, title: x.title }; }}><Icon name="edit" size={15} /> Rename</button>
      <hr />
      <button role="menuitem" class="danger" disabled={!!activeFor(c.id)} title={activeFor(c.id) ? 'Stop its run first' : ''} onclick={() => { const x = c; menu = null; confirmDel = x; }}><Icon name="trash" size={15} /> Delete…</button>
    {:else if p}
      <button role="menuitem" onclick={() => { const x = p; menu = null; close(); onnew(x.id); }}><Icon name="edit" size={15} /> New conversation here</button>
      <a role="menuitem" href={`/work/p/${p.id}`} onclick={() => { menu = null; close(); }}><Icon name="settings" size={15} /> Project settings</a>
      <hr />
      <button role="menuitem" onclick={() => { const x = p; menu = null; confirmArch = x; }}><Icon name="history" size={15} /> Archive…</button>
    {/if}
  </div>
{/if}

<Modal bind:open={newProfile} title="New profile">
  <form id="np-form" onsubmit={(e) => { e.preventDefault(); createProfile(); }}>
    <div class="field"><label for="np-name">Name</label><input id="np-name" class="input" bind:value={npName} maxlength="120" required placeholder="For example: Acme research" /></div>
    <div class="field"><label for="np-desc">Description <span class="muted">(optional)</span></label><input id="np-desc" class="input" bind:value={npDesc} maxlength="500" /></div>
    <p class="hint">Instructions, knowledge, models and permissions are set in the profile's settings.</p>
    {#if npErr}<p class="err" role="alert">{npErr}</p>{/if}
  </form>
  {#snippet footer()}<button class="btn" onclick={() => (newProfile = false)}>Cancel</button><button class="btn primary" type="submit" form="np-form" disabled={!npName.trim() || npBusy}>Create profile</button>{/snippet}
</Modal>

<Modal bind:open={newProj} title="New project">
  <form id="nj-form" onsubmit={(e) => { e.preventDefault(); createProject(); }}>
    <div class="field"><label for="nj-name">Name</label><input id="nj-name" class="input" bind:value={njName} maxlength="160" required /></div>
    <div class="field"><label for="nj-brief">Brief <span class="muted">(optional)</span></label><textarea id="nj-brief" class="input" bind:value={njBrief} rows="4" placeholder="What the project is for, what good looks like"></textarea></div>
    {#if njErr}<p class="err" role="alert">{njErr}</p>{/if}
  </form>
  {#snippet footer()}<button class="btn" onclick={() => (newProj = false)}>Cancel</button><button class="btn primary" type="submit" form="nj-form" disabled={!njName.trim() || njBusy}>Create project</button>{/snippet}
</Modal>

<Modal open={!!confirmDel} title="Delete this conversation?">
  <p>“{plainTitle(confirmDel?.title)}”, its messages, its runs and the files in its own workspace will be deleted from this server. This cannot be undone.</p>
  <p class="small muted">Knowledge, memories and decisions it added to the project or profile are kept.</p>
  {#snippet footer()}<button class="btn" onclick={() => (confirmDel = null)}>Cancel</button><button class="btn danger solid" onclick={removeConv}>Delete conversation</button>{/snippet}
</Modal>

<Modal open={!!confirmArch} title="Archive this project?">
  <p>“{plainTitle(confirmArch?.name)}” and its conversations leave the sidebar. Nothing is deleted: its files, knowledge, decisions and findings stay on the server.</p>
  {#snippet footer()}<button class="btn" onclick={() => (confirmArch = null)}>Cancel</button><button class="btn primary" onclick={archiveProject}>Archive project</button>{/snippet}
</Modal>

<style>
  .side { position: relative; width: var(--sidebar-user-w, var(--sidebar-w)); flex: none; display: flex; flex-direction: column; min-height: 0; background: var(--sidebar-bg); border-right: 1px solid var(--border); padding: 8px 8px 6px; gap: 2px; }
  .sh { display: flex; align-items: center; gap: 4px; min-height: 36px; padding-left: 6px; margin-bottom: 4px; }
  .sb { flex: 1; min-width: 0; overflow: hidden; color: var(--fg); text-decoration: none; }
  .only-sheet { display: none; }
  .row-btn { all: unset; box-sizing: border-box; display: flex; align-items: center; gap: 10px; width: 100%; padding: 0 8px; min-height: var(--side-row); border-radius: var(--radius-sm); color: var(--fg); font-size: 14px; cursor: pointer; }
  .row-btn:hover { background: var(--hover); } .row-btn:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .new span { flex: 1; } .kb { opacity: 0; transition: opacity var(--fast) var(--ease); background: none; border: 0; padding: 0; color: var(--fg-muted); }
  .new:hover .kb, .new:focus-visible .kb { opacity: 1; }
  .prof { position: relative; margin-bottom: 2px; }
  .pbtn { font-weight: 600; }
  .pbtn .pn { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .pbtn :global(svg) { flex: none; color: var(--fg-muted); }
  .pmenu { position: absolute; left: 0; right: 0; top: calc(100% + 4px); z-index: 71; max-height: 60vh; overflow: auto; background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-menu); box-shadow: var(--shadow); padding: 4px; }
  .pmenu button, .pmenu a, .wmenu button, .wmenu a { all: unset; box-sizing: border-box; display: flex; align-items: center; gap: 8px; width: 100%; padding: 0 10px; min-height: 32px; border-radius: var(--radius-sm); cursor: pointer; font-size: 14px; color: var(--fg); }
  .pmenu button:hover, .pmenu button:focus-visible, .pmenu a:hover, .pmenu a:focus-visible, .wmenu button:hover, .wmenu button:focus-visible, .wmenu a:hover, .wmenu a:focus-visible { background: var(--hover); outline: none; }
  .pmenu .pn { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .pmenu .ck { width: 14px; display: grid; flex: none; }
  .pmenu hr, .wmenu hr { margin: 4px 0; }
  /* the field itself fills the row, so its own focus ring is the one keyboard users see */
  .search { position: relative; display: flex; color: var(--fg-muted); }
  .search > :global(svg) { position: absolute; left: 8px; top: 50%; translate: 0 -50%; pointer-events: none; }
  .search input { all: unset; box-sizing: border-box; flex: 1; min-width: 0; height: var(--side-row); padding: 0 8px 0 33px; border-radius: var(--radius-sm); color: var(--fg); font-size: 14px; }
  .search input::placeholder { color: var(--fg-muted); }
  .search input:hover { background: var(--hover); }
  .search input:focus-visible { background: var(--card-bg); box-shadow: inset 0 0 0 2px var(--accent); }
  .lists { flex: 1; overflow-y: auto; min-height: 0; position: relative; margin: 4px -4px 0; padding: 0 4px; overscroll-behavior: contain; }
  ul { list-style: none; margin: 0; padding: 0; }
  .gh { font-size: 12px; font-weight: 500; color: var(--fg-muted); margin: 16px 8px 4px; }
  .fh { display: flex; align-items: center; justify-content: space-between; margin: 16px 0 4px 8px; } .fh .gh { margin: 0; }
  .it { position: relative; display: flex; align-items: center; border-radius: var(--radius-sm); }
  .it:hover, .it:focus-within { background: var(--hover); }
  /* the open row: a tint of the accent, and a heavier title, so it reads as open in both themes */
  .it.on { background: color-mix(in srgb, var(--accent) 8%, var(--sidebar-bg)); }
  .it.on .tt { font-weight: 600; }
  .ci { all: unset; box-sizing: border-box; flex: 1; min-width: 0; display: flex; align-items: center; gap: 6px; padding: 0 8px; min-height: var(--side-row); color: var(--fg-2); cursor: pointer; font-size: 14px; border-radius: var(--radius-sm); }
  .ci:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .it:hover .ci, .it.on .ci { color: var(--fg); }
  .ci.add { color: var(--fg-muted); font-size: 13px; width: 100%; } .ci.add:hover { background: var(--hover); color: var(--fg); }
  .tt { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; flex: 1; min-width: 0; }
  .more { all: unset; display: grid; place-items: center; width: 26px; height: 26px; margin-right: 3px; border-radius: 6px; color: var(--fg-muted); cursor: pointer; opacity: 0; flex: none; }
  .more:hover { background: var(--selected); color: var(--fg); } .more:focus-visible { opacity: 1; outline: 2px solid var(--accent); }
  .it:hover .more, .it:focus-within .more, .more[aria-expanded='true'] { opacity: 1; }
  @media (hover: none) { .more { opacity: 1; } }
  .chev { display: grid; color: var(--fg-muted); transition: transform 120ms ease-out; } .chev.shut { transform: rotate(-90deg); }
  .cic, .pic { display: grid; flex: none; }
  .cic { color: var(--fg-muted); }
  .pic { color: var(--accent); }
  .sub { padding-left: 14px; }
  .emp { padding: 2px 8px 6px; margin: 0; }
  .ren { min-height: 32px; margin: 1px 0; font-size: 14px; }
  .grip { position: absolute; top: 0; right: -3px; width: 6px; height: 100%; cursor: col-resize; z-index: 2; }
  .grip:hover { background: var(--border-strong); }
  .grip:focus-visible { background: var(--accent); outline: 2px solid var(--accent); outline-offset: 0; }
  .mscrim { position: fixed; inset: 0; z-index: 70; }
  .wmenu { position: fixed; z-index: 71; min-width: 200px; max-width: 260px; background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-menu); box-shadow: var(--shadow); padding: 4px; }
  .wmenu .danger { color: var(--danger); }
  .wmenu button:disabled { opacity: 0.5; cursor: not-allowed; }
  .scrim { display: none; }
  @media (max-width: 899px) {
    .side { position: fixed; z-index: 60; top: 0; bottom: 0; left: 0; width: min(320px, 88vw); transform: translateX(-102%); visibility: hidden; box-shadow: var(--shadow); }
    .side.sheet { transform: none; visibility: visible; }
    .only-sheet { display: inline-flex; } .sh > .btn:not(.only-sheet) { display: none; }
    .grip { display: none; }
    .scrim { display: block; position: fixed; inset: 0; background: rgba(10, 12, 12, 0.5); z-index: 55; }
  }
  @media (prefers-reduced-motion: no-preference) { .side { transition: transform 160ms ease-out, visibility 160ms; } }
  @media (pointer: coarse) { .ci, .row-btn, .search { min-height: 44px; } .search input { height: 44px; } .more { width: 40px; height: 40px; } .kb { display: none; } }
</style>
