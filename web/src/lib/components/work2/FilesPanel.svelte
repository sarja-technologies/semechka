<script lang="ts" module>
  const memo = new Map<string, { open: Record<string, boolean>; target: string }>();
</script>

<script lang="ts">
  // Workspace File Explorer: expandable directory tree, file-type icons, byte sizes, rich file previews, search,
  // upload + drag-and-drop, individual file download, directory ZIP archive download, right-click + button context menus,
  // refresh, live updates on agent file changes, and clear Source (uploaded) vs Generated distinction.
  import { tick, untrack } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import Modal from '$lib/components/Modal.svelte';
  import FileViewer from './FileViewer.svelte';
  import * as W from '$lib/work2/client';
  import { baseName, bytes, fileIcon, when } from '$lib/work2/format';
  import { panel } from '$lib/work2/panel.svelte';
  import { toast } from '$lib/toast.svelte';
  import type { FileEntry } from '$lib/work2/types';

  let { owner, label, refreshKey = 0, back = false }: { owner: W.WsOwner; label: string; refreshKey?: number; back?: boolean } = $props();

  type Dir = { state: 'loading' | 'ready' | 'error'; entries: FileEntry[]; error?: string };
  let dirs = $state<Record<string, Dir>>({});
  let open = $state<Record<string, boolean>>({ '': true });
  let target = $state('');
  const ownerKey = $derived(JSON.stringify(owner));
  function remember() { memo.set(ownerKey, { open: { ...open }, target }); }

  // Search & provenance filtering
  let query = $state('');
  let searchState = $state<{ q: string; loading: boolean; results: FileEntry[]; error: string }>({ q: '', loading: false, results: [], error: '' });
  let originFilter = $state<'all' | 'source' | 'generated'>('all');

  function entryOrigin(e: FileEntry): 'source' | 'generated' {
    if (e.origin === 'source' || e.origin === 'generated') return e.origin;
    return e.path.startsWith('uploads/') || e.path.startsWith('inbox/') ? 'source' : 'generated';
  }
  function passesOrigin(e: FileEntry): boolean {
    if (originFilter === 'all') return true;
    const check = (entry: FileEntry, seen: Set<string>): boolean => {
      if (entry.kind !== 'dir') return entryOrigin(entry) === originFilter;
      if (seen.has(entry.path)) return false;
      seen.add(entry.path);
      const sub = dirs[entry.path];
      if (sub?.state === 'ready') return sub.entries.some((child) => check(child, seen));
      if (entry.path === 'uploads' || entry.path.startsWith('uploads/') || entry.path === 'inbox' || entry.path.startsWith('inbox/')) {
        return originFilter === 'source';
      }
      return true;
    };
    return check(e, new Set());
  }
  $effect(() => {
    if (originFilter === 'all') return;
    for (const d of Object.values(dirs)) {
      if (d.state !== 'ready') continue;
      for (const e of d.entries) {
        if (e.kind === 'dir' && !dirs[e.path]) {
          untrack(() => { void load(e.path); });
        }
      }
    }
  });

  async function load(path: string) {
    dirs[path] = { state: 'loading', entries: dirs[path]?.entries ?? [] };
    try {
      const e = await W.wsTree(owner, path);
      e.sort((a, b) => (a.kind === b.kind ? a.path.localeCompare(b.path) : a.kind === 'dir' ? -1 : 1));
      dirs[path] = { state: 'ready', entries: e };
    } catch (err) { dirs[path] = { state: 'error', entries: [], error: W.errMsg(err) }; }
  }
  function refresh() {
    for (const p of Object.keys(open)) if (open[p]) void load(p);
    if (query.trim()) void runSearch(query.trim());
  }

  let searchTimer: ReturnType<typeof setTimeout> | undefined;
  async function runSearch(q: string) {
    searchState = { q, loading: true, results: searchState.q === q ? searchState.results : [], error: '' };
    try {
      const res = await W.wsSearch(owner, q);
      if (query.trim() === q) searchState = { q, loading: false, results: res, error: '' };
    } catch (err) {
      if (query.trim() === q) searchState = { q, loading: false, results: [], error: W.errMsg(err) };
    }
  }
  $effect(() => {
    const q = query.trim();
    if (searchTimer) clearTimeout(searchTimer);
    if (!q) { searchState = { q: '', loading: false, results: [], error: '' }; return; }
    searchTimer = setTimeout(() => void runSearch(q), 160);
    return () => { if (searchTimer) clearTimeout(searchTimer); };
  });

  $effect(() => {
    void ownerKey;
    untrack(() => {
      const m = memo.get(ownerKey);
      if (back) panel.file = null;
      dirs = {}; open = m ? { ...m.open } : { '': true }; target = m?.target ?? '';
      query = '';
      refresh();
    });
  });
  $effect(() => { if (refreshKey) untrack(refresh); });

  $effect(() => {
    const p = panel.file;
    if (!p) return;
    untrack(() => {
      const parts = p.split('/').slice(0, -1);
      if (parts.every((_, i) => open[parts.slice(0, i + 1).join('/')])) return;
      let acc = '';
      for (const part of parts) {
        acc = acc ? `${acc}/${part}` : part;
        if (!open[acc]) { open[acc] = true; if (!dirs[acc]) void load(acc); }
      }
      target = parts.join('/');
      remember();
    });
  });

  function toggle(e: FileEntry) {
    if (e.kind === 'dir') {
      open[e.path] = !open[e.path]; target = e.path;
      if (open[e.path] && !dirs[e.path]) void load(e.path);
      remember();
    } else {
      panel.deep = true; panel.row = `file:${e.path}`; panel.file = e.path;
    }
  }
  const sel = $derived(panel.file);
  let root: HTMLDivElement | undefined = $state();
  function toList() {
    const row = `file:${panel.file}`;
    panel.file = null; panel.deep = false;
    void tick().then(() => [...(root?.querySelectorAll<HTMLElement>('[data-row]') ?? [])].find((x) => x.dataset.row === row)?.focus());
  }
  const selEntry = $derived(
    [...Object.values(dirs).flatMap((d) => d.entries), ...searchState.results].find((x) => x.path === sel) ?? null
  );

  // Upload & drag-and-drop
  let picker: HTMLInputElement | undefined = $state(), uploading = $state(0), uploadDirOverride = $state<string | null>(null), dragOver = $state(false);
  async function uploadFiles(files: File[], destDir: string) {
    for (const file of files) {
      uploading++;
      try { await W.wsUpload(owner, destDir ? `${destDir}/${file.name}` : file.name, file); }
      catch (err) { toast(`${file.name}: ${W.errMsg(err)}`, 'bad'); }
      finally { uploading--; }
    }
    if (files.length) { open[destDir] = true; remember(); void load(destDir); if (destDir) void load(''); }
  }
  async function upload(e: Event) {
    const inp = e.currentTarget as HTMLInputElement;
    const files = [...(inp.files ?? [])]; inp.value = '';
    const dest = uploadDirOverride ?? target;
    uploadDirOverride = null;
    await uploadFiles(files, dest);
  }
  function onDrop(e: DragEvent) {
    dragOver = false;
    if (!e.dataTransfer?.files?.length) return;
    e.preventDefault();
    void uploadFiles([...e.dataTransfer.files], target);
  }

  // Context menu (right-click or ⋯ button) with Arrow-key navigation & focus restoration
  let ctxMenu = $state<{ entry: FileEntry; x: number; y: number; returnTo: HTMLElement | null } | null>(null);
  function closeCtx(restore = false) {
    const ret = ctxMenu?.returnTo ?? null;
    ctxMenu = null;
    if (restore && ret?.isConnected) void tick().then(() => ret.focus());
  }
  function openCtx(ev: MouseEvent, entry: FileEntry) {
    ev.preventDefault();
    ev.stopPropagation();
    const x = Math.min(ev.clientX || 200, (typeof innerWidth === 'number' ? innerWidth : 1024) - 220);
    const y = Math.min(ev.clientY || 200, (typeof innerHeight === 'number' ? innerHeight : 768) - 200);
    const returnTo = (ev.currentTarget as HTMLElement | null)?.querySelector<HTMLElement>('[data-row]') ?? (document.activeElement as HTMLElement | null);
    ctxMenu = { entry, x, y, returnTo };
    void tick().then(() => document.querySelector<HTMLElement>('.fctx [role="menuitem"]')?.focus());
  }
  function openCtxBtn(ev: MouseEvent, entry: FileEntry) {
    ev.stopPropagation();
    const btn = ev.currentTarget as HTMLElement;
    const r = btn.getBoundingClientRect();
    const x = Math.min(r.left, (typeof innerWidth === 'number' ? innerWidth : 1024) - 220);
    const y = Math.min(r.bottom + 4, (typeof innerHeight === 'number' ? innerHeight : 768) - 200);
    ctxMenu = ctxMenu?.entry.path === entry.path ? null : { entry, x, y, returnTo: btn };
    if (ctxMenu) void tick().then(() => document.querySelector<HTMLElement>('.fctx [role="menuitem"]')?.focus());
  }
  function ctxKey(ev: KeyboardEvent) {
    const menu = ev.currentTarget as HTMLElement;
    const items = [...menu.querySelectorAll<HTMLElement>('[role="menuitem"]')];
    const idx = items.indexOf(document.activeElement as HTMLElement);
    if (ev.key === 'ArrowDown' && items.length) {
      ev.preventDefault();
      items[(idx + 1) % items.length]?.focus();
    } else if (ev.key === 'ArrowUp' && items.length) {
      ev.preventDefault();
      items[(idx - 1 + items.length) % items.length]?.focus();
    } else if (ev.key === 'Home' && items.length) {
      ev.preventDefault();
      items[0]?.focus();
    } else if (ev.key === 'End' && items.length) {
      ev.preventDefault();
      items[items.length - 1]?.focus();
    } else if (ev.key === 'Escape') {
      ev.preventDefault();
      ev.stopPropagation();
      closeCtx(true);
    } else if (ev.key === 'Tab') {
      closeCtx(false);
    }
  }
  async function copyPath(p: string) {
    closeCtx(true);
    try { await navigator.clipboard.writeText(p); toast('Path copied'); } catch { toast(p); }
  }

  let confirm = $state<string | null>(null), deleting = $state(false);
  async function remove() {
    const p = confirm; if (!p) return;
    deleting = true;
    try {
      await W.wsDelete(owner, p);
      toast(`${baseName(p)} deleted`);
      if (panel.file === p) panel.file = null;
      const parent = p.includes('/') ? p.slice(0, p.lastIndexOf('/')) : '';
      void load(parent);
      if (query.trim()) void runSearch(query.trim());
    } catch (err) { toast(W.errMsg(err), 'bad'); }
    finally { deleting = false; confirm = null; }
  }
</script>

<svelte:window onclick={() => { if (ctxMenu) closeCtx(false); }} onkeydown={(e) => { if (e.key === 'Escape' && ctxMenu) { e.preventDefault(); closeCtx(true); } }} />

{#snippet level(path: string, depth: number)}
  {@const d = dirs[path]}
  {@const visible = (d?.entries ?? []).filter(passesOrigin)}
  {#if d?.state === 'error'}<li class="msg err" style:--d={depth}>{d.error}</li>
  {:else if d?.state === 'loading' && !d.entries.length}<li class="msg muted" style:--d={depth}>Loading…</li>
  {:else if d && !visible.length && depth === 0}
    <li class="msg muted" style:--d={depth}>
      {originFilter === 'all'
        ? 'The workspace is empty. Uploaded source files and generated deliverables appear here.'
        : `No ${originFilter === 'source' ? 'uploaded source' : 'generated'} files in the top folder.`}
    </li>
  {:else if d}
    {#each visible as e (e.path)}
      {@const orig = e.kind === 'file' ? entryOrigin(e) : null}
      <li role="treeitem" aria-selected={e.path === sel} aria-expanded={e.kind === 'dir' ? !!open[e.path] : undefined}>
        <!-- svelte-ignore a11y_no_static_element_interactions -->
        <div class="row-wrap" oncontextmenu={(ev) => openCtx(ev, e)}>
          <button class="row" class:on={e.path === sel || (e.kind === 'dir' && e.path === target && !sel)} style:--d={depth} onclick={() => toggle(e)} title={e.path} data-row={`file:${e.path}`}>
            {#if e.kind === 'dir'}
              <span class="chev" class:shut={!open[e.path]}><Icon name="chevdown" size={12} /></span>
            {:else}
              <span class="chev"></span>
            {/if}
            <Icon name={fileIcon(e.path, e.kind, e.mime ?? '')} size={14} />
            <span class="nm">{baseName(e.path)}</span>
            {#if orig}
              <span class="orig" class:src={orig === 'source'} title={orig === 'source' ? 'Uploaded source file' : 'Generated by agent'}>
                {orig === 'source' ? 'Source' : 'Generated'}
              </span>
            {/if}
            {#if e.kind === 'file' && e.size != null}<span class="sz">{bytes(e.size)}</span>{/if}
          </button>
          <button type="button" class="more" aria-label={e.kind === 'dir' ? 'Folder options' : 'File options'} data-menu-for={e.path} aria-haspopup="menu" onclick={(ev) => openCtxBtn(ev, e)}>
            <Icon name="more" size={14} />
          </button>
        </div>
        {#if e.kind === 'dir' && open[e.path]}<ul role="group">{@render level(e.path, depth + 1)}</ul>{/if}
      </li>
    {/each}
  {/if}
{/snippet}

<!-- svelte-ignore a11y_no_static_element_interactions -->
<div class="fp" class:viewing={!!sel} class:drop={dragOver} bind:this={root}
     ondragover={(e) => { if (e.dataTransfer?.types.includes('Files')) { e.preventDefault(); dragOver = true; } }}
     ondragleave={() => (dragOver = false)}
     ondrop={onDrop}>
  {#if sel}
    <div class="vh">
      {#if back}<button class="btn ghost sm" onclick={toList} aria-label="Back to the files"><Icon name="chevleft" size={14} /> Files</button>{/if}
      <span class="path" title={sel}>{sel}</span>
      {#if selEntry}
        {@const orig = entryOrigin(selEntry)}
        <span class="orig" class:src={orig === 'source'}>{orig === 'source' ? 'Source' : 'Generated'}</span>
      {/if}
      <a class="btn ghost icon sm" href={W.wsFileUrl(owner, sel)} download={baseName(sel)} aria-label={`Download ${baseName(sel)}`} title="Download"><Icon name="download" size={15} /></a>
      <button class="btn ghost icon sm" onclick={() => (confirm = sel)} aria-label={`Delete ${baseName(sel)}`} title="Delete"><Icon name="trash" size={15} /></button>
    </div>
    {#if selEntry?.mtime}<p class="tiny muted meta">Changed {when(selEntry.mtime)}{selEntry.size != null ? `, ${bytes(selEntry.size)}` : ''}</p>{/if}
    <FileViewer {owner} path={sel} mime={selEntry?.mime ?? ''} />
  {:else}
    <div class="tb">
      <span class="where" title={label}>{label}</span>
      <button class="btn ghost sm" onclick={() => { uploadDirOverride = null; picker?.click(); }} disabled={uploading > 0} title={target ? `Upload into ${target}` : 'Upload into the workspace'}>
        <Icon name="upload" size={14} /> {uploading ? 'Uploading…' : 'Upload'}
      </button>
      <a class="btn ghost sm" href={W.wsZipUrl(owner, target)} download={target ? `${baseName(target)}.zip` : 'workspace.zip'}
         aria-label={target ? `Download ${baseName(target)} as ZIP` : 'Download workspace as ZIP'}
         title={target ? `Download ${target}/ as ZIP` : 'Download entire workspace as ZIP'} data-testid="ws-zip-download">
        <Icon name="filezip" size={14} /> ZIP
      </a>
      <button class="btn ghost icon sm" onclick={refresh} aria-label="Refresh the files" title="Refresh"><Icon name="refresh" size={14} /></button>
      <input type="file" multiple hidden bind:this={picker} onchange={upload} aria-label="Files to upload" />
    </div>

    <div class="tools-bar">
      <div class="srch">
        <Icon name="search" size={13} />
        <input type="search" bind:value={query} placeholder="Search files…" aria-label="Search workspace files" data-testid="ws-search" />
      </div>
      <div class="filters" role="group" aria-label="File origin filter">
        {#each [['all', 'All'], ['source', 'Source'], ['generated', 'Generated']] as [id, lbl] (id)}
          <button type="button" class="fpill" class:on={originFilter === id} aria-pressed={originFilter === id}
                  onclick={() => (originFilter = id as 'all' | 'source' | 'generated')}>{lbl}</button>
        {/each}
      </div>
    </div>

    {#if target}<p class="tiny muted meta">Uploads go to {target}/ <button class="linkish tiny" onclick={() => { target = ''; remember(); }}>Use the top folder</button></p>{/if}

    {#if query.trim()}
      {#if searchState.loading && !searchState.results.length}
        <p class="msg muted">Searching…</p>
      {:else if searchState.error}
        <p class="msg err">{searchState.error}</p>
      {:else}
        {@const hits = searchState.results.filter(passesOrigin)}
        {#if !hits.length}
          <p class="msg muted">No files match "{query.trim()}".</p>
        {:else}
          <ul class="tree" role="list" aria-label="Matching workspace files">
            {#each hits as e (e.path)}
              {@const orig = e.kind === 'file' ? entryOrigin(e) : null}
              <li>
                <!-- svelte-ignore a11y_no_static_element_interactions -->
                <div class="row-wrap" oncontextmenu={(ev) => openCtx(ev, e)}>
                  <button class="row" onclick={() => toggle(e)} title={e.path} data-row={`file:${e.path}`}>
                    <Icon name={fileIcon(e.path, e.kind, e.mime ?? '')} size={14} />
                    <span class="nm">{e.path}</span>
                    {#if orig}<span class="orig" class:src={orig === 'source'}>{orig === 'source' ? 'Source' : 'Generated'}</span>{/if}
                    {#if e.kind === 'file' && e.size != null}<span class="sz">{bytes(e.size)}</span>{/if}
                  </button>
                  <button type="button" class="more" aria-label={e.kind === 'dir' ? 'Folder options' : 'File options'} data-menu-for={e.path} onclick={(ev) => openCtxBtn(ev, e)}>
                    <Icon name="more" size={14} />
                  </button>
                </div>
              </li>
            {/each}
          </ul>
        {/if}
      {/if}
    {:else}
      <ul class="tree" role="tree" aria-label="Workspace files">{@render level('', 0)}</ul>
    {/if}
  {/if}
</div>

{#if ctxMenu}
  {@const e = ctxMenu.entry}
  <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_noninteractive_element_interactions -->
  <div class="fctx fade" role="menu" tabindex="-1" aria-label="File actions" style:left="{ctxMenu.x}px" style:top="{ctxMenu.y}px" onclick={(ev) => ev.stopPropagation()} onkeydown={ctxKey}>
    {#if e.kind === 'dir'}
      <button type="button" role="menuitem" onclick={() => { const x = e; closeCtx(true); toggle(x); }}>
        <Icon name="folder" size={14} /> {open[e.path] ? 'Collapse folder' : 'Expand folder'}
      </button>
      <button type="button" role="menuitem" onclick={() => { uploadDirOverride = e.path; closeCtx(false); picker?.click(); }}>
        <Icon name="upload" size={14} /> Upload into folder…
      </button>
      <a role="menuitem" href={W.wsZipUrl(owner, e.path)} download={`${baseName(e.path)}.zip`} onclick={() => closeCtx(true)}>
        <Icon name="filezip" size={14} /> Download folder as ZIP
      </a>
      <button type="button" role="menuitem" onclick={() => copyPath(e.path)}>
        <Icon name="copy" size={14} /> Copy folder path
      </button>
    {:else}
      <button type="button" role="menuitem" onclick={() => { const x = e; closeCtx(true); toggle(x); }}>
        <Icon name="eye" size={14} /> Preview file
      </button>
      <a role="menuitem" href={W.wsFileUrl(owner, e.path)} download={baseName(e.path)} onclick={() => closeCtx(true)}>
        <Icon name="download" size={14} /> Download file
      </a>
      <button type="button" role="menuitem" onclick={() => copyPath(e.path)}>
        <Icon name="copy" size={14} /> Copy file path
      </button>
      <hr />
      <button type="button" role="menuitem" class="danger" onclick={() => { const p = e.path; closeCtx(false); confirm = p; }}>
        <Icon name="trash" size={14} /> Delete file…
      </button>
    {/if}
  </div>
{/if}

<Modal open={!!confirm} title="Delete this file?">
  <p><strong>{confirm}</strong> will be deleted from the workspace. This cannot be undone.</p>
  {#snippet footer()}<button class="btn" onclick={() => (confirm = null)}>Cancel</button><button class="btn danger solid" disabled={deleting} onclick={remove}>Delete file</button>{/snippet}
</Modal>

<style>
  .fp { display: flex; flex-direction: column; min-height: 0; }
  .fp.viewing { flex: 1; min-height: 0; }
  .fp.drop { outline: 2px dashed var(--accent); outline-offset: -4px; }
  .tb, .vh { display: flex; align-items: center; gap: 4px; padding: 6px 8px; border-bottom: 1px solid var(--border); min-height: 40px; box-sizing: border-box; }
  .where { flex: 1; min-width: 0; font-size: 13px; color: var(--fg-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; padding-left: 4px; }
  .path { flex: 1; min-width: 0; font: 12.5px var(--mono); color: var(--fg-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; direction: rtl; text-align: left; }
  .tools-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; padding: 6px 8px; border-bottom: 1px solid var(--border); }
  .srch { position: relative; flex: 1 1 140px; display: flex; align-items: center; color: var(--fg-muted); min-width: 0; }
  .srch > :global(svg) { position: absolute; left: 8px; pointer-events: none; }
  .srch input { all: unset; box-sizing: border-box; width: 100%; height: 28px; padding: 0 8px 0 26px; border-radius: var(--radius-sm); background: var(--bg-2); color: var(--fg); font-size: 12.5px; }
  .srch input::placeholder { color: var(--fg-muted); }
  .srch input:focus-visible { outline: 2px solid var(--accent); outline-offset: -1px; background: var(--card-bg); }
  .filters { display: inline-flex; gap: 2px; background: var(--bg-2); padding: 2px; border-radius: 999px; }
  .fpill { all: unset; box-sizing: border-box; height: 22px; padding: 0 8px; border-radius: 999px; font-size: 11.5px; color: var(--fg-muted); cursor: pointer; }
  .fpill.on { background: var(--card-bg); color: var(--fg); font-weight: 600; box-shadow: var(--shadow-sm); }
  .fpill:focus-visible { outline: 2px solid var(--accent); }
  .meta { margin: 4px 12px; }
  .tree { list-style: none; margin: 0; padding: 4px; }
  .tree ul { list-style: none; margin: 0; padding: 0; }
  .row-wrap { display: flex; align-items: center; gap: 2px; border-radius: var(--radius-sm); }
  .row-wrap:hover { background: var(--hover); }
  .row { all: unset; box-sizing: border-box; display: flex; align-items: center; gap: 6px; flex: 1; min-width: 0; min-height: 28px; padding: 0 4px 0 calc(6px + var(--d, 0) * 14px); border-radius: var(--radius-sm); cursor: pointer; font-size: 13px; color: var(--fg-2); }
  .row:hover { color: var(--fg); }
  .row.on { background: var(--selected); color: var(--fg); }
  .row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .row :global(svg) { flex: none; color: var(--fg-muted); }
  .chev { width: 12px; display: grid; flex: none; transition: transform var(--fast) var(--ease); } .chev.shut { transform: rotate(-90deg); }
  .nm { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .orig {
    font-size: 10.5px;
    font-weight: 500;
    padding: 0 5px;
    line-height: 16px;
    border-radius: 999px;
    background: var(--bg-2);
    color: var(--fg-muted);
    border: 1px solid var(--border);
    flex: none;
  }
  .orig.src { background: var(--info-soft); color: var(--info); border-color: color-mix(in srgb, var(--info) 25%, var(--border)); }
  .sz { font-size: 11.5px; color: var(--fg-muted); font-variant-numeric: tabular-nums; flex: none; }
  .more { all: unset; box-sizing: border-box; width: 24px; height: 24px; display: grid; place-items: center; border-radius: 5px; color: var(--fg-muted); cursor: pointer; opacity: 0; flex: none; }
  .row-wrap:hover .more, .row-wrap:focus-within .more { opacity: 1; }
  .more:hover { background: var(--selected); color: var(--fg); }
  .more:focus-visible { opacity: 1; outline: 2px solid var(--accent); }
  .fctx { position: fixed; z-index: 90; min-width: 196px; padding: 4px; background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-menu); box-shadow: var(--shadow); display: grid; gap: 1px; }
  .fctx button, .fctx a { all: unset; box-sizing: border-box; display: flex; align-items: center; gap: 8px; min-height: 30px; padding: 0 10px; border-radius: var(--radius-sm); font-size: 13px; color: var(--fg); cursor: pointer; text-decoration: none; }
  .fctx button:hover, .fctx button:focus-visible, .fctx a:hover, .fctx a:focus-visible { background: var(--hover); outline: none; }
  .fctx hr { margin: 3px 0; }
  .fctx .danger { color: var(--danger); }
  .msg { list-style: none; font-size: 13px; padding: 8px 10px; margin: 0; }
  @media (hover: none) { .more { opacity: 1; } }
  @media (pointer: coarse) { .row { min-height: 40px; } .more { width: 36px; height: 36px; } }
</style>
