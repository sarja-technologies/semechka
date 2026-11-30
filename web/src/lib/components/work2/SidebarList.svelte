<script lang="ts" module>
  // when each workspace's top-level names were last reloaded: kept across the list closing and opening, so the 3 s gap holds
  const lastReload = new Map<string, number>();
</script>

<script lang="ts">
  // The right panel's one list: Agents, Artifacts, Files, Terminal, Browser and Sources, in that order. Each heading except
  // Agents is the button that opens that section's full view; Agents' agents are all listed already. Artifacts, Browser and
  // Sources appear only when they have something; Files and Terminal always do. A section shows its first few rows, and
  // "Show all" appears only when there are rows beyond them. The list loads nothing that nobody opened: only the workspace's
  // top-level names (when it opens and when files change). Pictures, files and command output are read in their views.
  import { untrack } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import AgentsPanel from './AgentsPanel.svelte';
  import * as W from '$lib/work2/client';
  import { execsFor } from '$lib/work2/term.svelte';
  import { showTab } from '$lib/work2/panel.svelte';
  import { createReloader, type Reloader } from '$lib/work2/reload.ts';
  import { baseName, site } from '$lib/work2/format';
  import { artifactName, cmdLabel, commandRows, firstRows, kindLabel, pageTitle, sectionsFor, sourceTitle, type Section } from '$lib/work2/sidebar.ts';
  import { stateLook } from '$lib/work2/status.ts';
  import { isDone, type RunFold } from '$lib/work2/fold';
  import type { ArtifactRec, BrowserSession, FileEntry, SourceRec } from '$lib/work2/types';

  let { f, runs, owner, artifacts, sources, filesKey = 0, chatRun = null }:
    { f: RunFold | null; runs: RunFold[]; owner: W.WsOwner; artifacts: ArtifactRec[]; sources: SourceRec[]; filesKey?: number; chatRun?: RunFold | null } = $props();

  // A run's saved browser pages are not in its event snapshot, so they are read from the server (as the Browser view reads them):
  // once per run, and once more when the run finishes. Pages from the run's events are
  // merged in; a page in both keeps its saved state, as in the Browser view (this list does not show it).
  let saved = $state<Record<string, BrowserSession[]>>({});
  const askedFor = new Map<string, string>();
  $effect(() => {
    for (const r of runs) {
      const rid = r.run.id, key = `${rid}:${isDone(r)}`;
      if (askedFor.get(rid) === key) continue;
      askedFor.set(rid, key);
      untrack(() => { void W.browserSessions(rid).then((l) => { if (askedFor.get(rid) === key) saved = { ...saved, [rid]: l }; }).catch(() => { /* the live pages still show */ }); });
    }
  });
  const sessions = $derived.by<BrowserSession[]>(() => {
    const out: BrowserSession[] = [];
    for (const r of runs) {
      const got = saved[r.run.id] ?? [];
      const byId = new Map(got.map((s) => [s.id, s]));
      for (const s of Object.values(r.browser)) out.push({ ...s, state: byId.get(s.id)?.state ?? s.state });
      for (const s of got) if (!r.browser[s.id]) out.push(s);
    }
    return out;
  });
  const ordered = $derived([...sources].sort((a, b) => (a.n ?? 0) - (b.n ?? 0)));
  const commands = $derived(commandRows(runs.flatMap((r) => Object.values(r.tools)), execsFor(owner)));
  const on = $derived(sectionsFor({ agents: !!f?.order.length, artifacts: artifacts.length > 0, files: true, terminal: true, browser: sessions.length > 0, sources: sources.length > 0 }));
  const has = (s: Section) => on.includes(s);
  const artifactRows = $derived(firstRows(artifacts));
  const sourceRows = $derived(firstRows(ordered));
  const browserRows = $derived(firstRows(sessions));
  const cmdRows = $derived(firstRows(commands));

  // ---- the workspace's top-level names: reloaded at most every 3 s while the run changes files, and never while the page is hidden
  type Root = { state: 'loading' | 'ready' | 'error'; entries: FileEntry[]; error: string };
  let root = $state<Root>({ state: 'loading', entries: [], error: '' });
  const files = $derived(firstRows(root.entries));
  const ownerKey = $derived(JSON.stringify(owner));
  let reloader: Reloader | undefined;
  // a workspace's reloads belong to its chat: switching chats (or closing the list) cancels the wait, and late replies are ignored
  $effect(() => {
    const k = ownerKey, o = JSON.parse(k) as W.WsOwner;
    untrack(() => { root = { state: 'loading', entries: [], error: '' }; });
    const r = createReloader(async (current) => {
      try {
        const e = await W.wsTree(o, '');
        if (!current()) return;
        e.sort((a, b) => (a.kind === b.kind ? a.path.localeCompare(b.path) : a.kind === 'dir' ? -1 : 1));
        root = { state: 'ready', entries: e, error: '' };
      } catch (err) { if (current()) root = { state: 'error', entries: [], error: W.errMsg(err) }; }
    }, { canRun: () => document.visibilityState !== 'hidden', last: lastReload.get(k) ?? -Infinity, stamp: (t) => lastReload.set(k, t) });
    reloader = r;
    r.changed();
    return () => { r.cancel(); if (reloader === r) reloader = undefined; };
  });
  // the list follows the run's file changes
  $effect(() => { void filesKey; untrack(() => reloader?.changed()); });
  // a page that comes back into view loads what changed while it was hidden
  $effect(() => {
    const onVisible = () => { if (document.visibilityState !== 'hidden') reloader?.resume(); };
    document.addEventListener('visibilitychange', onVisible);
    return () => document.removeEventListener('visibilitychange', onVisible);
  });
</script>

<div class="list">
  {#if has('agents') && f}<AgentsPanel {f} {chatRun} />{/if}

  {#if has('artifacts')}
    <section data-section="artifacts" aria-labelledby="sb-artifacts">
      <div class="hd">
        <h2 id="sb-artifacts"><button class="sec" data-row="show:artifacts" onclick={() => showTab('artifacts', { artifact: null, row: 'show:artifacts' })}><Icon name="file" size={14} />Artifacts</button></h2>
        {#if artifactRows.more}<button class="btn ghost sm" aria-label="Show all artifacts" onclick={() => showTab('artifacts', { artifact: null, row: 'show:artifacts' })}>Show all</button>{/if}
      </div>
      <ul class="rows">
        {#each artifactRows.shown as a (a.id)}
          <li><button class="row" data-row={`artifact:${a.id}`} onclick={() => showTab('artifacts', { artifact: a.id, row: `artifact:${a.id}` })}>
            <span class="nm" title={artifactName(a.title, a.workspace_path)}>{artifactName(a.title, a.workspace_path)}</span><span class="sub">{kindLabel(a.kind)}</span></button></li>
        {/each}
      </ul>
    </section>
  {/if}

  <section data-section="files" aria-labelledby="sb-files">
    <div class="hd">
      <h2 id="sb-files"><button class="sec" data-row="show:files" onclick={() => showTab('files', { file: null, row: 'show:files' })}><Icon name="folder" size={14} />Files</button></h2>
      {#if files.more}<button class="btn ghost sm" aria-label="Show all files" onclick={() => showTab('files', { file: null, row: 'show:files' })}>Show all</button>{/if}
    </div>
    {#if root.state === 'error'}<p class="msg bad" role="alert">{root.error}</p>
    {:else if root.state === 'loading' && !root.entries.length}<p class="msg muted">Loading…</p>
    {:else if !root.entries.length}<p class="msg muted">No files yet.</p>
    {:else}
      <ul class="rows">
        {#each files.shown as e (e.path)}
          <li><button class="row" data-row={`file:${e.path}`} title={e.path} onclick={() => showTab('files', e.kind === 'file' ? { file: e.path, row: `file:${e.path}` } : { file: null, row: `file:${e.path}` })}>
            <Icon name={e.kind === 'dir' ? 'folder' : 'file'} size={14} /><span class="nm">{baseName(e.path)}</span>{#if e.kind === 'dir'}<span class="sub">Folder</span>{/if}</button></li>
        {/each}
      </ul>
    {/if}
  </section>

  <section data-section="terminal" aria-labelledby="sb-terminal">
    <div class="hd">
      <h2 id="sb-terminal"><button class="sec" data-row="show:terminal" onclick={() => showTab('terminal', { row: 'show:terminal' })}><Icon name="terminal" size={14} />Terminal</button></h2>
      {#if cmdRows.more}<button class="btn ghost sm" aria-label="Show all commands" onclick={() => showTab('terminal', { row: 'show:terminal' })}>Show all</button>{/if}
    </div>
    {#if !commands.length}<p class="msg muted">No commands yet.</p>
    {:else}
      <ul class="rows">
        {#each cmdRows.shown as c (c.key)}
          <li class="cmd"><span class="nm mono" title={c.command}>{c.command}</span><span class="sub tone-{stateLook(c.status).tone}">{cmdLabel(c.status)}</span></li>
        {/each}
      </ul>
    {/if}
  </section>

  {#if has('browser')}
    <section data-section="browser" aria-labelledby="sb-browser">
      <div class="hd">
        <h2 id="sb-browser"><button class="sec" data-row="show:browser" onclick={() => showTab('browser', { row: 'show:browser' })}><Icon name="globe" size={14} />Browser</button></h2>
        {#if browserRows.more}<button class="btn ghost sm" aria-label="Show all browser pages" onclick={() => showTab('browser', { row: 'show:browser' })}>Show all</button>{/if}
      </div>
      <ul class="rows">
        {#each browserRows.shown as s (s.id)}
          <li><button class="row" data-row={`browser:${s.id}`} onclick={() => showTab('browser', { row: `browser:${s.id}` })}>
            <span class="nm" title={s.url}>{pageTitle(s.title) || s.url || 'No page yet'}</span><span class="sub">{site(s.url)}</span></button></li>
        {/each}
      </ul>
    </section>
  {/if}

  {#if has('sources')}
    <section data-section="sources" aria-labelledby="sb-sources">
      <div class="hd">
        <h2 id="sb-sources"><button class="sec" data-row="show:sources" onclick={() => showTab('sources', { source: null, row: 'show:sources' })}><Icon name="link" size={14} />Sources</button></h2>
        {#if sourceRows.more}<button class="btn ghost sm" aria-label="Show all sources" onclick={() => showTab('sources', { source: null, row: 'show:sources' })}>Show all</button>{/if}
      </div>
      <ul class="rows">
        {#each sourceRows.shown as s (s.id)}
          <li><button class="row" data-row={`source:${s.n}`} onclick={() => showTab('sources', { source: s.n ?? null, row: `source:${s.n}` })}>
            <span class="n">{s.n}</span><span class="nm" title={s.url}>{sourceTitle(s)}</span></button></li>
        {/each}
      </ul>
    </section>
  {/if}
</div>

<style>
  .list { display: flex; flex-direction: column; gap: 4px; padding: 0 0 12px; min-width: 0; max-width: 100%; }
  section { padding: 0 6px; }
  .hd { display: flex; align-items: center; justify-content: space-between; gap: 8px; min-width: 0; min-height: 36px; padding: 4px 4px 0 6px; }
  h2 { display: flex; align-items: center; min-width: 0; margin: 0; font-size: 13px; font-weight: 600; color: var(--fg-2); }
  /* a section heading that opens its full view: a real heading with a plain button inside */
  .sec { all: unset; box-sizing: border-box; max-width: 100%; min-width: 0; display: inline-flex; align-items: center; gap: 6px; min-height: 32px; padding: 0 6px; margin-left: -6px; border-radius: var(--radius-sm); font: inherit; font-weight: 600; color: var(--fg-2); cursor: pointer; }
  /* every heading icon is 14 px and never shrinks, so the icons and the words line up in every section */
  .sec :global(svg) { flex: none; }
  .sec:hover { color: var(--fg); background: var(--hover); }
  .sec:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .rows { list-style: none; margin: 0; padding: 0; display: grid; gap: 1px; }
  .rows li { min-width: 0; }
  .row { all: unset; box-sizing: border-box; display: flex; align-items: center; gap: 8px; width: 100%; min-height: 32px; padding: 4px 8px; border-radius: var(--radius-sm); cursor: pointer; font-size: 13px; color: var(--fg); }
  .row:hover { background: var(--hover); }
  .row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .cmd { display: flex; align-items: center; gap: 8px; min-height: 32px; padding: 4px 8px; font-size: 13px; }
  .row :global(svg) { flex: none; color: var(--fg-muted); }
  .nm { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .mono { font: 12.5px var(--mono); }
  .n { flex: none; min-width: 18px; font-size: 12px; color: var(--fg-muted); font-variant-numeric: tabular-nums; }
  .sub { flex: none; font-size: 12px; color: var(--fg-muted); max-width: 45%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  /* the same tones as StatusMark (work2/status.ts): blue working, green done, amber needs you, red failed, grey otherwise */
  .tone-run { color: var(--info); } .tone-ok { color: var(--success); } .tone-warn { color: var(--warn); } .tone-bad { color: var(--danger); }
  .msg { margin: 2px 6px 6px; font-size: 13px; }
  .msg.bad { color: var(--danger); }
  @media (pointer: coarse) { .sec { min-height: 44px; } .row, .cmd { min-height: 44px; } }
</style>
