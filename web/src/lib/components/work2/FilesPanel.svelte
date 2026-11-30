<script lang="ts" module>
  // The folders each workspace's tree had open, and its upload folder: kept while the panel moves between views, so coming back
  // to the tree finds it as it was left.
  const memo = new Map<string, { open: Record<string, boolean>; target: string }>();
</script>

<script lang="ts">
  // The workspace's files (the project's, or this conversation's own when it has no project): a folder tree that loads as it
  // opens, upload into a folder, and one file at a time in the viewer with download and delete. Delete asks first and says
  // it cannot be undone. The panel's Back returns from a file to the tree, and from the tree to the list.
  import { tick, untrack } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import Modal from '$lib/components/Modal.svelte';
  import FileViewer from './FileViewer.svelte';
  import * as W from '$lib/work2/client';
  import { baseName, bytes, when } from '$lib/work2/format';
  import { panel } from '$lib/work2/panel.svelte';
  import { toast } from '$lib/toast.svelte';
  import type { FileEntry } from '$lib/work2/types';

  // `back`: a page that shows the files on their own has no Back of its own (the right panel has), so an open file gets one here
  let { owner, label, refreshKey = 0, back = false }: { owner: W.WsOwner; label: string; refreshKey?: number; back?: boolean } = $props();

  type Dir = { state: 'loading' | 'ready' | 'error'; entries: FileEntry[]; error?: string };
  let dirs = $state<Record<string, Dir>>({});
  let open = $state<Record<string, boolean>>({ '': true });
  let target = $state(''); // the folder an upload goes to
  const ownerKey = $derived(JSON.stringify(owner));
  function remember() { memo.set(ownerKey, { open: { ...open }, target }); }

  async function load(path: string) {
    dirs[path] = { state: 'loading', entries: dirs[path]?.entries ?? [] };
    try {
      const e = await W.wsTree(owner, path);
      e.sort((a, b) => (a.kind === b.kind ? a.path.localeCompare(b.path) : a.kind === 'dir' ? -1 : 1));
      dirs[path] = { state: 'ready', entries: e };
    } catch (err) { dirs[path] = { state: 'error', entries: [], error: W.errMsg(err) }; }
  }
  function refresh() { for (const p of Object.keys(open)) if (open[p]) load(p); }
  // load() reads the tree it writes, so both run untracked: only the owner and the refresh key restart them
  $effect(() => {
    void ownerKey;
    untrack(() => {
      const m = memo.get(ownerKey);
      if (back) panel.file = null;   // such a page starts at its list, never at a file left open somewhere else
      dirs = {}; open = m ? { ...m.open } : { '': true }; target = m?.target ?? '';
      refresh();   // every open folder: one that was left open is never shown empty
    });
  });
  $effect(() => { if (refreshKey) untrack(refresh); });
  // a file opened from outside the tree (a link, "Show in Files") opens its folders, so Back shows the file in its own folder
  $effect(() => {
    const p = panel.file;
    if (!p) return;
    untrack(() => {
      const parts = p.split('/').slice(0, -1);
      if (parts.every((_, i) => open[parts.slice(0, i + 1).join('/')])) return;
      let acc = '';
      for (const part of parts) {
        acc = acc ? `${acc}/${part}` : part;
        if (!open[acc]) { open[acc] = true; if (!dirs[acc]) load(acc); }
      }
      target = parts.join('/');
      remember();
    });
  });

  function toggle(e: FileEntry) {
    if (e.kind === 'dir') {
      open[e.path] = !open[e.path]; target = e.path;
      if (open[e.path] && !dirs[e.path]) load(e.path);
      remember();
    } else {
      panel.deep = true; panel.row = `file:${e.path}`; panel.file = e.path;   // opened from the tree: Back returns to the tree
    }
  }
  const sel = $derived(panel.file);
  let root: HTMLDivElement | undefined = $state();
  /** Back to the list, with the focus on the file that was open (as the right panel's Back does). */
  function toList() {
    const row = `file:${panel.file}`;
    panel.file = null; panel.deep = false;
    void tick().then(() => [...(root?.querySelectorAll<HTMLElement>('[data-row]') ?? [])].find((x) => x.dataset.row === row)?.focus());
  }
  const selEntry = $derived(Object.values(dirs).flatMap((d) => d.entries).find((x) => x.path === sel) ?? null);

  let picker: HTMLInputElement | undefined = $state(), uploading = $state(0);
  async function upload(e: Event) {
    const inp = e.currentTarget as HTMLInputElement;
    const files = [...(inp.files ?? [])]; inp.value = '';
    for (const file of files) {
      uploading++;
      try { await W.wsUpload(owner, target ? `${target}/${file.name}` : file.name, file); }
      catch (err) { toast(`${file.name}: ${W.errMsg(err)}`, 'bad'); }
      finally { uploading--; }
    }
    if (files.length) { open[target] = true; remember(); load(target); }
  }
  let confirm = $state<string | null>(null), deleting = $state(false);
  async function remove() {
    const p = confirm; if (!p) return;
    deleting = true;
    try { await W.wsDelete(owner, p); toast(`${baseName(p)} deleted`); if (panel.file === p) panel.file = null; const parent = p.includes('/') ? p.slice(0, p.lastIndexOf('/')) : ''; load(parent); }
    catch (err) { toast(W.errMsg(err), 'bad'); }
    finally { deleting = false; confirm = null; }
  }
</script>

{#snippet level(path: string, depth: number)}
  {@const d = dirs[path]}
  {#if d?.state === 'error'}<li class="msg err" style:--d={depth}>{d.error}</li>
  {:else if d?.state === 'loading' && !d.entries.length}<li class="msg muted" style:--d={depth}>Loading…</li>
  {:else if d && !d.entries.length && depth === 0}<li class="msg muted" style:--d={depth}>The workspace is empty. Files the agents write, and files you upload, appear here.</li>
  {:else if d}
    {#each d.entries as e (e.path)}
      <li role="treeitem" aria-selected={e.path === sel} aria-expanded={e.kind === 'dir' ? !!open[e.path] : undefined}>
        <button class="row" class:on={e.path === sel || (e.kind === 'dir' && e.path === target && !sel)} style:--d={depth} onclick={() => toggle(e)} title={e.path} data-row={`file:${e.path}`}>
          {#if e.kind === 'dir'}<span class="chev" class:shut={!open[e.path]}><Icon name="chevdown" size={12} /></span><Icon name="folder" size={14} />
          {:else}<span class="chev"></span><Icon name="file" size={14} />{/if}
          <span class="nm">{baseName(e.path)}</span>
          {#if e.kind === 'file' && e.size != null}<span class="sz">{bytes(e.size)}</span>{/if}
        </button>
        {#if e.kind === 'dir' && open[e.path]}<ul role="group">{@render level(e.path, depth + 1)}</ul>{/if}
      </li>
    {/each}
  {/if}
{/snippet}

<div class="fp" class:viewing={!!sel} bind:this={root}>
  {#if sel}
    <div class="vh">
      {#if back}<button class="btn ghost sm" onclick={toList} aria-label="Back to the files"><Icon name="chevleft" size={14} /> Files</button>{/if}
      <span class="path" title={sel}>{sel}</span>
      <a class="btn ghost icon sm" href={W.wsFileUrl(owner, sel)} download={baseName(sel)} aria-label={`Download ${baseName(sel)}`} title="Download"><Icon name="download" size={15} /></a>
      <button class="btn ghost icon sm" onclick={() => (confirm = sel)} aria-label={`Delete ${baseName(sel)}`} title="Delete"><Icon name="trash" size={15} /></button>
    </div>
    {#if selEntry?.mtime}<p class="tiny muted meta">Changed {when(selEntry.mtime)}{selEntry.size != null ? `, ${bytes(selEntry.size)}` : ''}</p>{/if}
    <FileViewer {owner} path={sel} mime={selEntry?.mime ?? ''} />
  {:else}
    <div class="tb">
      <span class="where" title={label}>{label}</span>
      <button class="btn ghost sm" onclick={() => picker?.click()} disabled={uploading > 0} title={target ? `Upload into ${target}` : 'Upload into the workspace'}><Icon name="upload" size={14} /> {uploading ? 'Uploading…' : 'Upload'}</button>
      <button class="btn ghost icon sm" onclick={refresh} aria-label="Refresh the files" title="Refresh"><Icon name="refresh" size={14} /></button>
      <input type="file" multiple hidden bind:this={picker} onchange={upload} aria-label="Files to upload" />
    </div>
    {#if target}<p class="tiny muted meta">Uploads go to {target}/ <button class="linkish tiny" onclick={() => { target = ''; remember(); }}>Use the top folder</button></p>{/if}
    <ul class="tree" role="tree" aria-label="Workspace files">{@render level('', 0)}</ul>
  {/if}
</div>

<Modal open={!!confirm} title="Delete this file?">
  <p><strong>{confirm}</strong> will be deleted from the workspace. This cannot be undone.</p>
  {#snippet footer()}<button class="btn" onclick={() => (confirm = null)}>Cancel</button><button class="btn danger solid" disabled={deleting} onclick={remove}>Delete file</button>{/snippet}
</Modal>

<style>
  .fp { display: flex; flex-direction: column; }
  /* the list scrolls in the box around it; an open file fills that box and scrolls in its own, so its name, Download and Delete stay in view */
  .fp.viewing { flex: 1; min-height: 0; }
  .tb, .vh { display: flex; align-items: center; gap: 4px; padding: 6px 8px; border-bottom: 1px solid var(--border); min-height: 40px; box-sizing: border-box; }
  .where { flex: 1; min-width: 0; font-size: 13px; color: var(--fg-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; padding-left: 4px; }
  .path { flex: 1; min-width: 0; font: 12.5px var(--mono); color: var(--fg-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; direction: rtl; text-align: left; }
  .meta { margin: 4px 12px; }
  .tree { list-style: none; margin: 0; padding: 4px; }
  .tree ul { list-style: none; margin: 0; padding: 0; }
  .row { all: unset; box-sizing: border-box; display: flex; align-items: center; gap: 6px; width: 100%; min-height: 28px; padding: 0 8px 0 calc(6px + var(--d, 0) * 14px); border-radius: var(--radius-sm); cursor: pointer; font-size: 13px; color: var(--fg-2); }
  .row:hover { background: var(--hover); color: var(--fg); } .row.on { background: var(--selected); color: var(--fg); }
  .row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .row :global(svg) { flex: none; color: var(--fg-muted); }
  .chev { width: 12px; display: grid; flex: none; transition: transform var(--fast) var(--ease); } .chev.shut { transform: rotate(-90deg); }
  .nm { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .sz { font-size: 12px; color: var(--fg-muted); font-variant-numeric: tabular-nums; flex: none; }
  .msg { list-style: none; font-size: 13px; padding: 6px 8px 6px calc(8px + var(--d, 0) * 14px); }
  @media (pointer: coarse) { .row { min-height: 40px; } }
</style>
