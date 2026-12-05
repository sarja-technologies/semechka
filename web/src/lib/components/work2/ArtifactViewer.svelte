<script lang="ts">
  // Unified Artifact Viewer, Inline Editor, Renamer & Version History drawer.
  // Renders Markdown, Plain Text, Source Code (highlighted), HTML/Interactive charts (sandboxed),
  // CSV tables, PDF, DOCX/XLSX/PPTX, Images, Video & Audio (Range streaming).
  import '$lib/markdown';
  import hljs from 'highlight.js/lib/core';
  import { tick } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import * as W from '$lib/work2/client';
  import type { ArtifactVersionRec } from '$lib/work2/client';
  import { bytes, langFor, parseCsv, when } from '$lib/work2/format';
  import { showTab } from '$lib/work2/panel.svelte';
  import { artifactName, kindLabel } from '$lib/work2/sidebar.ts';
  import { fileMarkdown, isMarkdownPath } from '$lib/work2/fileMarkdown';
  import { toast } from '$lib/toast.svelte';
  import type { ArtifactRec } from '$lib/work2/types';

  let {
    artifact: propArtifact,
    onback,
    onupdated,
    ondeleted
  }: {
    artifact: ArtifactRec;
    onback?: () => void;
    onupdated?: (a: ArtifactRec) => void;
    ondeleted?: (id: string) => void;
  } = $props();

  let detail = $state<ArtifactRec | null>(null);
  const a = $derived<ArtifactRec>(detail?.id === propArtifact.id ? { ...propArtifact, ...detail } : propArtifact);
  const name = $derived(artifactName(a.title, a.workspace_path));
  const versionN = $derived(a.version_n ?? 1);

  // Fetch full metadata when switching artifacts or missing mime/version
  let metaLoadedFor = $state('');
  $effect(() => {
    const id = propArtifact.id;
    if (metaLoadedFor === id) return;
    metaLoadedFor = id;
    W.artifact(id).then((r) => {
      if (propArtifact.id === id) detail = r;
    }).catch(() => { /* keep passed metadata */ });
  });

  type Show = 'html' | 'office' | 'pdf' | 'markdown' | 'csv' | 'text' | 'image' | 'video' | 'audio' | 'none';
  function how(rec: ArtifactRec): Show {
    const m = (rec.mime ?? '').toLowerCase(), p = (rec.workspace_path ?? rec.title).toLowerCase();
    if (m.startsWith('image/') && m !== 'image/svg+xml') return 'image';
    if (rec.kind === 'image' && m !== 'image/svg+xml' && !p.endsWith('.svg')) return 'image';
    if (m.startsWith('video/') || rec.kind === 'video' || /\.(mp4|webm|mov|m4v)$/.test(p)) return 'video';
    if (m.startsWith('audio/') || rec.kind === 'audio' || /\.(mp3|wav|ogg|m4a|flac)$/.test(p)) return 'audio';
    if (m === 'application/pdf' || p.endsWith('.pdf') || rec.kind === 'pdf') return 'pdf';
    if (m.includes('wordprocessingml') || m.includes('spreadsheetml') || m.includes('presentationml') || /\.(docx|xlsx|pptx)$/.test(p)) return 'office';
    if (m.includes('html') || rec.kind === 'html' || p.endsWith('.html') || p.endsWith('.htm')) return 'html';
    if (rec.kind === 'chart' || m === 'image/svg+xml' || p.endsWith('.svg')) return 'html';
    if (isMarkdownPath(rec.workspace_path ?? rec.title) || m.includes('markdown')) return 'markdown';
    if (m === 'text/csv' || m === 'text/tab-separated-values' || /\.(csv|tsv)$/.test(p)) return 'csv';
    if ((rec.kind === 'report' || rec.kind === 'document') && (!m || m.startsWith('text/'))) return 'markdown';
    if (m.startsWith('text/') || m.includes('json') || rec.kind === 'code' || rec.kind === 'data') return 'text';
    return 'none';
  }

  const format = $derived(how(a));
  const isInteractiveHtml = $derived(a.kind === 'html' || (a.mime ?? '').toLowerCase() === 'text/html');
  const isEditable = $derived(format === 'markdown' || format === 'text' || format === 'csv' || (format === 'html' && isInteractiveHtml));
  const needsText = $derived(format === 'markdown' || format === 'text' || format === 'csv' || format === 'html');

  // Content loading (re-fetches when artifact id or version_n changes)
  let body = $state<{ key: string; text: string; loading: boolean; error: string; cut: boolean }>({
    key: '', text: '', loading: false, error: '', cut: false
  });
  let reloadTick = $state(0);

  $effect(() => {
    const id = a.id, v = versionN, rt = reloadTick;
    if (!needsText) return;
    const key = `${id}:${v}:${rt}`;
    if (body.key === key) return;
    body = { key, text: '', loading: true, error: '', cut: false };
    fetch(W.artifactContentUrl(id), { credentials: 'same-origin', cache: 'no-store' })
      .then(async (r) => {
        if (!r.ok) throw new Error(r.status === 404 ? 'This artifact is no longer on the server.' : `The server answered ${r.status}.`);
        const t = await r.text();
        if (body.key === key) body = { key, text: t.slice(0, 1_000_000), loading: false, error: '', cut: t.length > 1_000_000 };
      })
      .catch((e) => {
        if (body.key === key) body = { key, text: '', loading: false, error: e instanceof Error && e.message ? e.message : 'Could not open it.', cut: false };
      });
  });

  // View sub-mode: preview/rendered vs source, and inline edit mode
  let sourceMode = $state(false);
  let editing = $state(false);
  let draftContent = $state('');
  let draftNote = $state('');
  let savingContent = $state(false);
  let editError = $state('');

  // Inline rename
  let renaming = $state(false);
  let draftTitle = $state('');
  let savingTitle = $state(false);
  let renameInput: HTMLInputElement | undefined = $state();

  // Version history drawer
  let versionsOpen = $state(false);
  let versions = $state<{ forId: string; list: ArtifactVersionRec[]; loading: boolean; error: string }>({
    forId: '', list: [], loading: false, error: ''
  });
  let restoringId = $state('');

  // Delete confirm
  let confirmDelete = $state(false);
  let deleting = $state(false);

  // CSV filter
  let csvFilter = $state('');

  // Reset per-artifact UI state when switching artifact
  let lastAid = $state('');
  $effect(() => {
    const id = a.id;
    if (id !== lastAid) {
      lastAid = id;
      sourceMode = false;
      editing = false;
      renaming = false;
      versionsOpen = false;
      confirmDelete = false;
      csvFilter = '';
      editError = '';
    }
  });

  const previewUrl = $derived(`${W.artifactPreviewUrl(a.id, isInteractiveHtml)}${isInteractiveHtml ? '&' : '?'}v=${versionN}`);

  const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const highlighted = $derived.by(() => {
    if (!body.text) return '';
    const pathHint = a.workspace_path ?? (format === 'html' ? 'index.html' : a.title);
    const lang = langFor(pathHint) || (format === 'html' ? 'xml' : '');
    return lang && hljs.getLanguage(lang) ? hljs.highlight(body.text, { language: lang, ignoreIllegals: true }).value : esc(body.text);
  });

  const csvData = $derived(format === 'csv' && body.text ? parseCsv(body.text) : null);
  const filteredCsvRows = $derived.by(() => {
    if (!csvData) return [];
    const rows = csvData.rows.slice(1);
    const q = csvFilter.trim().toLowerCase();
    if (!q) return rows;
    return rows.filter((r) => r.some((c) => c.toLowerCase().includes(q)));
  });

  async function startRename() {
    draftTitle = a.title;
    renaming = true;
    await tick();
    renameInput?.focus();
    renameInput?.select();
  }

  async function saveRename(e?: Event) {
    e?.preventDefault();
    const next = draftTitle.trim();
    if (!next || next === a.title) { renaming = false; return; }
    savingTitle = true;
    try {
      const updated = await W.patchArtifact(a.id, { title: next });
      detail = { ...a, ...updated };
      renaming = false;
      onupdated?.(detail!);
      if (versionsOpen) void loadVersions();
      toast('Renamed output');
    } catch (err) {
      toast(W.errMsg(err), 'bad');
    } finally {
      savingTitle = false;
    }
  }

  function startEdit() {
    draftContent = body.text;
    draftNote = '';
    editError = '';
    editing = true;
  }

  async function saveEdit(e: SubmitEvent) {
    e.preventDefault();
    if (savingContent) return;
    savingContent = true;
    editError = '';
    try {
      const updated = await W.patchArtifact(a.id, {
        content: draftContent,
        note: draftNote.trim() || undefined
      });
      detail = { ...a, ...updated };
      editing = false;
      reloadTick++;
      onupdated?.(detail!);
      if (versionsOpen) void loadVersions();
      toast(`Saved v${updated.version_n ?? versionN + 1}`);
    } catch (err) {
      editError = W.errMsg(err);
    } finally {
      savingContent = false;
    }
  }

  async function loadVersions() {
    versions = { forId: a.id, list: versions.forId === a.id ? versions.list : [], loading: true, error: '' };
    try {
      const list = await W.artifactVersions(a.id);
      versions = { forId: a.id, list, loading: false, error: '' };
    } catch (err) {
      versions = { forId: a.id, list: [], loading: false, error: W.errMsg(err) };
    }
  }

  function toggleVersions() {
    versionsOpen = !versionsOpen;
    if (versionsOpen) void loadVersions();
  }

  async function restoreVersion(v: ArtifactVersionRec) {
    if (restoringId) return;
    restoringId = v.id;
    try {
      const restored = await W.restoreArtifactVersion(a.id, v.id);
      detail = { ...a, ...restored };
      editing = false;
      reloadTick++;
      onupdated?.(detail!);
      await loadVersions();
      toast(`Restored v${v.version_n}`);
    } catch (err) {
      toast(W.errMsg(err), 'bad');
    } finally {
      restoringId = '';
    }
  }

  async function removeArtifact() {
    if (deleting) return;
    deleting = true;
    try {
      await W.deleteArtifact(a.id);
      toast(`Deleted ${name}`);
      ondeleted?.(a.id);
    } catch (err) {
      toast(W.errMsg(err), 'bad');
      confirmDelete = false;
    } finally {
      deleting = false;
    }
  }

  async function copyText() {
    if (!body.text) return;
    try {
      await navigator.clipboard.writeText(body.text);
      toast('Copied content');
    } catch {
      toast('Could not copy to clipboard', 'bad');
    }
  }
</script>

<div class="av">
  <div class="vh">
    {#if onback}
      <button type="button" class="btn ghost icon sm" onclick={onback} aria-label="Back to outputs" title="Back">
        <Icon name="chevleft" size={15} />
      </button>
    {/if}

    {#if renaming}
      <form class="rename-form" onsubmit={saveRename}>
        <input
          bind:this={renameInput}
          class="input rename-in"
          bind:value={draftTitle}
          maxlength="240"
          disabled={savingTitle}
          onkeydown={(e) => { if (e.key === 'Escape') { e.preventDefault(); renaming = false; } }}
        />
        <button type="submit" class="btn primary sm" disabled={savingTitle || !draftTitle.trim()}>Save</button>
        <button type="button" class="btn ghost sm" onclick={() => (renaming = false)} disabled={savingTitle}>Cancel</button>
      </form>
    {:else}
      <button type="button" class="ttl-btn" onclick={startRename} title={`Rename ${name}`}>
        <span class="ttl">{name}</span>
        <span class="ren-ico"><Icon name="edit" size={12} /></span>
      </button>
      <span class="meta-pill tiny muted">{kindLabel(a.kind)}{a.size != null ? ` · ${bytes(a.size)}` : ''}</span>
    {/if}

    <div class="vh-acts">
      {#if isEditable && !body.loading && !body.error}
        <button
          type="button"
          class="btn ghost sm act-btn"
          class:on={editing}
          onclick={() => (editing ? (editing = false) : startEdit())}
          aria-pressed={editing}
          title={editing ? 'Exit editor' : 'Edit content'}
        >
          <Icon name="edit" size={13} />
          <span>{editing ? 'Preview' : 'Edit'}</span>
        </button>
      {/if}

      <button
        type="button"
        class="btn ghost sm act-btn"
        class:on={versionsOpen}
        onclick={toggleVersions}
        aria-expanded={versionsOpen}
        title="Version history"
      >
        <Icon name="versions" size={13} />
        <span>v{versionN}</span>
      </button>

      {#if a.workspace_path}
        <button
          type="button"
          class="btn ghost icon sm"
          onclick={() => showTab('files', { file: a.workspace_path, artifact: null })}
          aria-label="Show in Files"
          title="Show in Files"
        >
          <Icon name="folder" size={15} />
        </button>
      {/if}

      {#if format !== 'none'}
        <a
          class="btn ghost icon sm"
          href={previewUrl}
          target="_blank"
          rel="noopener noreferrer"
          aria-label={`Open ${name} in new tab`}
          title="Open in new tab"
        >
          <Icon name="external" size={15} />
        </a>
      {/if}

      <a
        class="btn ghost icon sm"
        href={W.artifactContentUrl(a.id)}
        download
        aria-label={`Download ${name}`}
        title="Download"
      >
        <Icon name="download" size={15} />
      </a>

      {#if ondeleted}
        <button
          type="button"
          class="btn ghost icon sm del-btn"
          onclick={() => (confirmDelete = !confirmDelete)}
          aria-label={`Delete ${name}`}
          title="Delete output"
        >
          <Icon name="trash" size={14} />
        </button>
      {/if}
    </div>
  </div>

  {#if confirmDelete}
    <div class="bar-warn" role="alert">
      <span class="small">Delete “{name}” and all its versions?</span>
      <span class="spacer"></span>
      <button type="button" class="btn ghost sm" onclick={() => (confirmDelete = false)} disabled={deleting}>Cancel</button>
      <button type="button" class="btn danger solid sm" onclick={removeArtifact} disabled={deleting}>
        {deleting ? 'Deleting…' : 'Delete'}
      </button>
    </div>
  {/if}

  {#if versionsOpen}
    <div class="ver-drawer" aria-label="Version history">
      <div class="ver-hd">
        <span class="small fw">Version history</span>
        <button type="button" class="btn ghost icon sm" onclick={() => (versionsOpen = false)} aria-label="Close version history">
          <Icon name="x" size={14} />
        </button>
      </div>
      {#if versions.loading && !versions.list.length}
        <p class="tiny muted pad-s">Loading versions…</p>
      {:else if versions.error}
        <p class="tiny err pad-s">{versions.error}</p>
      {:else if !versions.list.length}
        <p class="tiny muted pad-s">No saved versions yet.</p>
      {:else}
        <ul class="ver-list">
          {#each versions.list as v (v.id)}
            {@const current = v.version_n === versionN}
            <li class="ver-row" class:current>
              <div class="ver-info">
                <span class="ver-num">v{v.version_n}</span>
                <span class="ver-note">{v.note || 'Snapshot'}</span>
                <span class="tiny muted">{bytes(v.size)} · {when(v.created_at)}</span>
              </div>
              {#if current}
                <span class="chip ok">Current</span>
              {:else}
                <button
                  type="button"
                  class="btn sm"
                  disabled={!!restoringId}
                  onclick={() => restoreVersion(v)}
                >
                  {restoringId === v.id ? 'Restoring…' : 'Restore'}
                </button>
              {/if}
            </li>
          {/each}
        </ul>
      {/if}
    </div>
  {/if}

  {#if !editing && (format === 'markdown' || format === 'html' || format === 'csv') && !body.loading && !body.error}
    <div class="mode-bar">
      <div class="seg" role="group" aria-label="View mode">
        <button type="button" class:on={!sourceMode} aria-pressed={!sourceMode} onclick={() => (sourceMode = false)}>
          {format === 'csv' ? 'Table' : format === 'markdown' ? 'Rendered' : 'Preview'}
        </button>
        <button type="button" class:on={sourceMode} aria-pressed={sourceMode} onclick={() => (sourceMode = true)}>
          Source
        </button>
      </div>
      {#if format === 'csv' && !sourceMode && csvData}
        <input
          type="search"
          class="input csv-q"
          bind:value={csvFilter}
          placeholder="Filter rows…"
          aria-label="Filter CSV rows"
        />
      {/if}
      <span class="spacer"></span>
      {#if body.text}
        <button type="button" class="btn ghost sm" onclick={copyText}><Icon name="copy" size={13} /> Copy</button>
      {/if}
    </div>
  {/if}

  <div class="view" data-testid="artifact-preview">
    {#if editing}
      <form class="edit-wrap" onsubmit={saveEdit}>
        <textarea
          class="input edit-ta"
          class:mono={format !== 'markdown'}
          bind:value={draftContent}
          aria-label={`Edit ${name}`}
        ></textarea>
        <div class="edit-foot">
          <input
            class="input note-in"
            bind:value={draftNote}
            maxlength="240"
            placeholder="Version note (optional)"
            aria-label="Version note"
          />
          <button type="button" class="btn sm" onclick={() => (editing = false)} disabled={savingContent}>Cancel</button>
          <button type="submit" class="btn primary sm" disabled={savingContent}>
            {savingContent ? 'Saving…' : 'Save version'}
          </button>
        </div>
        {#if editError}<p class="err pad-s" role="alert">{editError}</p>{/if}
      </form>
    {:else if format === 'html'}
      {#if sourceMode}
        {#if body.loading}<p class="small muted pad">Opening…</p>
        {:else if body.error}<div class="notice bad small pad" role="alert"><div>{body.error}</div></div>
        {:else}<pre class="code"><code class="hljs">{@html highlighted}</code></pre>{/if}
      {:else}
        <iframe
          src={previewUrl}
          sandbox={isInteractiveHtml ? 'allow-scripts' : ''}
          title={`Preview of ${name}`}
          referrerpolicy="no-referrer"
        ></iframe>
      {/if}
    {:else if format === 'office'}
      <iframe src={previewUrl} sandbox="" title={`Preview of ${name}`} referrerpolicy="no-referrer"></iframe>
    {:else if format === 'pdf'}
      <iframe src={previewUrl} title={`PDF preview of ${name}`}></iframe>
    {:else if format === 'image'}
      <div class="img"><img src={previewUrl} alt={name} /></div>
    {:else if format === 'video'}
      <div class="media-stage">
        <!-- svelte-ignore a11y_media_has_caption -->
        <video controls preload="metadata" src={previewUrl}></video>
      </div>
    {:else if format === 'audio'}
      <div class="media-stage audio"><audio controls preload="metadata" src={previewUrl}></audio></div>
    {:else if format === 'none'}
      <div class="empty-bin">
        <p class="small muted">There is no inline preview for this file format. Download it to open locally.</p>
        <a class="btn sm" href={W.artifactContentUrl(a.id)} download><Icon name="download" size={14} /> Download {name}</a>
      </div>
    {:else if body.loading}
      <p class="small muted pad" role="status">Opening…</p>
    {:else if body.error}
      <div class="notice bad small pad" role="alert"><div>{body.error}</div></div>
    {:else if !body.text}
      <p class="small muted pad">This output is empty.{#if isEditable} Click Edit to add content.{/if}</p>
    {:else if format === 'markdown' && !sourceMode}
      <div class="md"><Markdown text={fileMarkdown(body.text)} /></div>
    {:else if format === 'csv' && !sourceMode && csvData}
      <div class="tablewrap csv">
        <table class="t">
          <caption class="sr-only">{name}</caption>
          {#if csvData.rows[0]}
            <thead><tr>{#each csvData.rows[0] as hd, i (i)}<th scope="col">{hd}</th>{/each}</tr></thead>
          {/if}
          <tbody>
            {#each filteredCsvRows as r, i (i)}
              <tr>{#each r as c, j (j)}<td>{c}</td>{/each}</tr>
            {/each}
          </tbody>
        </table>
      </div>
      {#if csvData.more}<p class="tiny muted pad">Showing the first {csvData.rows.length} rows.</p>{/if}
    {:else}
      <pre class="code"><code class="hljs">{@html highlighted}</code></pre>
    {/if}
    {#if body.cut && !editing}
      <p class="tiny muted pad">Showing the first 1 MB. Download the artifact for the full file.</p>
    {/if}
  </div>
</div>

<style>
  .av { display: flex; flex-direction: column; flex: 1; min-height: 0; }
  .vh { display: flex; align-items: center; flex-wrap: wrap; gap: 4px; padding: 6px 10px; border-bottom: 1px solid var(--border); min-height: 42px; flex: none; }
  .ttl-btn {
    all: unset; box-sizing: border-box; flex: 1; min-width: 100px; display: inline-flex; align-items: center; gap: 5px;
    padding: 3px 6px; border-radius: var(--radius-sm); cursor: pointer;
  }
  .ttl-btn:hover { background: var(--hover); }
  .ttl-btn:focus-visible { outline: 2px solid var(--accent); }
  .ttl { font-size: 13.5px; font-weight: 600; color: var(--fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .ren-ico { color: var(--fg-muted); opacity: 0.7; display: inline-flex; flex: none; }
  .ttl-btn:hover .ren-ico { opacity: 1; color: var(--fg); }
  .meta-pill { white-space: nowrap; flex: none; margin-right: 4px; }
  .rename-form { display: flex; align-items: center; gap: 4px; flex: 1; min-width: 160px; }
  .rename-in { min-height: 28px; padding: 2px 8px; font-size: 13px; }
  .vh-acts { display: inline-flex; align-items: center; gap: 2px; flex: none; }
  .act-btn { gap: 4px; padding: 0 7px; min-height: 26px; font-size: 12px; color: var(--fg-2); }
  .act-btn.on { background: var(--selected); color: var(--fg); }
  .del-btn:hover { color: var(--danger); }

  .bar-warn {
    display: flex; align-items: center; gap: 6px; padding: 6px 10px; border-bottom: 1px solid var(--border);
    background: var(--danger-soft); flex: none;
  }

  .ver-drawer {
    border-bottom: 1px solid var(--border); background: var(--bg-2); max-height: 240px; overflow-y: auto; flex: none;
  }
  .ver-hd { display: flex; align-items: center; justify-content: space-between; padding: 6px 10px; border-bottom: 1px solid var(--border); }
  .fw { font-weight: 600; }
  .pad-s { margin: 8px 10px; }
  .ver-list { list-style: none; margin: 0; padding: 4px 8px 8px; display: grid; gap: 4px; }
  .ver-row {
    display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 6px 8px;
    border-radius: var(--radius-sm); background: var(--card-bg); border: 1px solid var(--border);
  }
  .ver-row.current { border-color: var(--accent); }
  .ver-info { display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 8px; min-width: 0; }
  .ver-num { font-family: var(--mono); font-size: 12px; font-weight: 600; color: var(--fg); }
  .ver-note { font-size: 12.5px; color: var(--fg-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

  .mode-bar { display: flex; align-items: center; gap: 8px; padding: 6px 10px; border-bottom: 1px solid var(--border); flex: none; }
  .seg { display: inline-flex; gap: 2px; padding: 2px; background: var(--bg-2); border-radius: 999px; }
  .seg button {
    all: unset; cursor: pointer; padding: 0 10px; min-height: 24px; display: inline-flex; align-items: center;
    border-radius: 999px; font-size: 12px; color: var(--fg-muted);
  }
  .seg button.on { background: var(--card-bg); color: var(--fg); font-weight: 500; box-shadow: var(--shadow-sm); }
  .seg button:focus-visible { outline: 2px solid var(--accent); }
  .csv-q { max-width: 180px; min-height: 26px; padding: 2px 8px; font-size: 12.5px; }

  .view { position: relative; flex: 1; min-height: 0; display: flex; flex-direction: column; overflow: auto; overscroll-behavior: contain; }
  .view iframe { flex: 1; width: 100%; min-height: 440px; border: 0; background: #fff; }
  .pad { margin: 12px; }
  .empty-bin { padding: 20px 14px; display: grid; justify-items: start; gap: 10px; }
  .img { padding: 12px; display: grid; place-items: center; background: var(--bg-2); flex: 1; }
  .img img { max-width: 100%; height: auto; display: block; border-radius: var(--radius-sm); }
  .media-stage { padding: 12px; display: grid; place-items: center; background: var(--m-stage); flex: 1; }
  .media-stage.audio { background: var(--bg-2); }
  .media-stage video { max-width: 100%; max-height: 60vh; }
  .media-stage audio { width: min(100%, 380px); }
  .md { padding: 12px 14px; }
  .csv { margin: 8px 10px; max-height: 65vh; }
  .code { margin: 0; padding: 10px 12px; font: 12.5px/1.55 var(--mono); white-space: pre; overflow: auto; tab-size: 4; flex: 1; }

  .edit-wrap { display: flex; flex-direction: column; flex: 1; min-height: 0; padding: 10px; gap: 8px; }
  .edit-ta { flex: 1; min-height: 280px; resize: none; font-size: 13px; line-height: 1.55; }
  .edit-ta.mono { font-family: var(--mono); }
  .edit-foot { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
  .note-in { flex: 1; min-width: 140px; min-height: 30px; font-size: 12.5px; }
</style>
