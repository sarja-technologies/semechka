<script lang="ts">
  // Artifacts sidebar view: displays all generated deliverables (Documents, Presentations, Spreadsheets, Images, Videos,
  // Code, Reports, Charts, PDFs and other generated files) with category filters, inline previews, open and direct download.
  import hljs from 'highlight.js/lib/core';
  import Icon from '$lib/components/Icon.svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import { artifact as loadArtifact, artifactContentUrl, artifactPreviewUrl } from '$lib/work2/client';
  import { bytes, day, fileIcon, langFor, parseCsv } from '$lib/work2/format';
  import { panel, showAllArtifacts, showTab } from '$lib/work2/panel.svelte';
  import { artifactName, kindLabel } from '$lib/work2/sidebar.ts';
  import { fileMarkdown, isMarkdownPath } from '$lib/work2/fileMarkdown';
  import type { ArtifactRec } from '$lib/work2/types';

  let { artifacts, shown, limited }: { artifacts: ArtifactRec[]; shown: ArtifactRec[]; limited: boolean } = $props();

  let meta = $state<Record<string, ArtifactRec>>({});
  const asked = new Set<string>();
  $effect(() => {
    const targets = panel.artifact ? artifacts.filter((a) => a.id === panel.artifact) : shown;
    for (const a of targets) {
      if (a.mime || asked.has(a.id)) continue;
      asked.add(a.id);
      loadArtifact(a.id).then((r) => { meta[a.id] = r; }).catch(() => { /* listed with event metadata */ });
    }
  });

  const full = (a: ArtifactRec): ArtifactRec => ({ ...a, ...(meta[a.id] ?? {}) });
  const allShown = $derived(shown.map(full));
  const hidden = $derived(limited && shown.length < artifacts.length);
  const sel = $derived(artifacts.map(full).find((a) => a.id === panel.artifact) ?? null);

  type Bucket = 'all' | 'documents' | 'presentations' | 'spreadsheets' | 'reports' | 'media' | 'code';
  function bucketOf(a: ArtifactRec): Exclude<Bucket, 'all'> {
    const m = (a.mime ?? '').toLowerCase(), p = (a.workspace_path ?? a.title).toLowerCase();
    if (a.kind === 'presentation' || m.includes('presentation') || p.endsWith('.pptx') || p.endsWith('.ppt')) return 'presentations';
    if (a.kind === 'spreadsheet' || m.includes('spreadsheet') || m === 'text/csv' || /\.(xlsx|xls|csv|tsv)$/.test(p)) return 'spreadsheets';
    if (a.kind === 'report') return 'reports';
    if (a.kind === 'image' || a.kind === 'video' || a.kind === 'audio' || m.startsWith('image/') || m.startsWith('video/') || m.startsWith('audio/')) return 'media';
    if (a.kind === 'code' || /\.(py|ts|js|rs|go|c|cpp|java|sh|sql|json|yaml|yml)$/.test(p)) return 'code';
    return 'documents';
  }
  let filter = $state<Bucket>('all');
  const buckets = $derived.by(() => {
    const have = new Set(allShown.map(bucketOf));
    const labels: [Bucket, string][] = [
      ['all', 'All'], ['reports', 'Reports'], ['documents', 'Documents'], ['presentations', 'Presentations'],
      ['spreadsheets', 'Spreadsheets'], ['media', 'Media'], ['code', 'Code']
    ];
    return have.size > 1 ? labels.filter(([k]) => k === 'all' || have.has(k as Exclude<Bucket, 'all'>)) : [];
  });
  const list = $derived(filter === 'all' ? allShown : allShown.filter((a) => bucketOf(a) === filter));

  type Show = 'frame' | 'pdf' | 'markdown' | 'csv' | 'text' | 'image' | 'video' | 'audio' | 'none';
  function how(a: ArtifactRec): Show {
    const m = (a.mime ?? '').toLowerCase(), p = (a.workspace_path ?? a.title).toLowerCase();
    if (m.startsWith('image/') || a.kind === 'image') return 'image';
    if (m.startsWith('video/') || a.kind === 'video' || /\.(mp4|webm|mov)$/.test(p)) return 'video';
    if (m.startsWith('audio/') || a.kind === 'audio' || /\.(mp3|wav|ogg|m4a)$/.test(p)) return 'audio';
    if (m === 'application/pdf' || p.endsWith('.pdf') || a.kind === 'pdf') return 'pdf';
    if (m.includes('wordprocessingml') || m.includes('spreadsheetml') || m.includes('presentationml') || /\.(docx|xlsx|pptx)$/.test(p)) return 'frame';
    if (isMarkdownPath(a.workspace_path ?? a.title) || m.includes('markdown')) return 'markdown';
    if (m.includes('html') || a.kind === 'html' || a.kind === 'chart' || m === 'image/svg+xml') return 'frame';
    if (m === 'text/csv' || /\.(csv|tsv)$/.test(p)) return 'csv';
    if ((a.kind === 'report' || a.kind === 'document') && (!m || m.startsWith('text/'))) return 'markdown';
    if (m.startsWith('text/') || m.includes('json') || a.kind === 'code' || a.kind === 'data') return 'text';
    return 'none';
  }

  let body = $state<{ for: string; text: string; error: string; cut: boolean } | null>(null);
  $effect(() => {
    const a = sel;
    if (!a) return;
    const h = how(a);
    if (h !== 'markdown' && h !== 'text' && h !== 'csv') return;
    if (!a.mime && !meta[a.id] && a.kind !== 'report' && a.kind !== 'document') return;
    if (body?.for === a.id) return;
    body = { for: a.id, text: '', error: '', cut: false };
    fetch(artifactContentUrl(a.id), { credentials: 'same-origin' }).then(async (r) => {
      if (!r.ok) throw new Error(r.status === 404 ? 'This artifact is no longer on the server.' : `The server answered ${r.status}.`);
      const t = await r.text();
      if (body?.for === a.id) body = { for: a.id, text: t.slice(0, 1_000_000), error: '', cut: t.length > 1_000_000 };
    }).catch((e) => { if (body?.for === a.id) body = { for: a.id, text: '', error: e instanceof Error && e.message ? e.message : 'Could not open it.', cut: false }; });
  });

  const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const highlighted = $derived.by(() => {
    if (!sel || !body || body.for !== sel.id || how(sel) !== 'text') return '';
    const lang = langFor(sel.workspace_path ?? sel.title);
    return lang && hljs.getLanguage(lang) ? hljs.highlight(body.text, { language: lang, ignoreIllegals: true }).value : esc(body.text);
  });
  const csvData = $derived(sel && body?.for === sel.id && how(sel) === 'csv' && body.text ? parseCsv(body.text) : null);

  function iconOf(a: ArtifactRec): string {
    if (a.kind === 'chart') return 'usage';
    if (a.kind === 'presentation') return 'presentation';
    if (a.kind === 'spreadsheet') return 'spreadsheet';
    return fileIcon(a.workspace_path ?? a.title, 'file', a.mime ?? '');
  }
  function open(a: ArtifactRec) { panel.deep = true; panel.row = `artifact:${a.id}`; panel.artifact = a.id; }
</script>

<div class="arp" class:viewing={!!sel}>
  {#if hidden}<div class="limit"><button class="btn ghost sm" onclick={showAllArtifacts}>Show all artifacts</button></div>{/if}
  {#if sel}
    {@const h = how(sel)}
    {@const name = artifactName(sel.title, sel.workspace_path)}
    <div class="vh">
      <span class="ttl" title={name}>{name}</span>
      {#if sel.workspace_path}
        <button class="btn ghost icon sm" onclick={() => showTab('files', { file: sel.workspace_path, artifact: null })} aria-label="Show in Files" title="Show in Files">
          <Icon name="folder" size={15} />
        </button>
      {/if}
      {#if h !== 'none'}
        <a class="btn ghost icon sm" href={artifactPreviewUrl(sel.id)} target="_blank" rel="noopener noreferrer" aria-label={`Open ${name} in new tab`} title="Open preview">
          <Icon name="external" size={15} />
        </a>
      {/if}
      <a class="btn ghost icon sm" href={artifactContentUrl(sel.id)} download aria-label={`Download ${name}`} title="Download">
        <Icon name="download" size={15} />
      </a>
    </div>
    <div class="view" data-testid="artifact-preview">
      {#if h === 'frame'}
        <iframe src={artifactPreviewUrl(sel.id)} sandbox="" title={`Preview of ${name}`} referrerpolicy="no-referrer"></iframe>
      {:else if h === 'pdf'}
        <iframe src={artifactPreviewUrl(sel.id)} title={`PDF preview of ${name}`}></iframe>
      {:else if h === 'image'}
        <div class="img"><img src={artifactPreviewUrl(sel.id)} alt={name} /></div>
      {:else if h === 'video'}
        <div class="media-stage">
          <!-- svelte-ignore a11y_media_has_caption -->
          <video controls preload="metadata" src={artifactPreviewUrl(sel.id)}></video>
        </div>
      {:else if h === 'audio'}
        <div class="media-stage audio"><audio controls preload="metadata" src={artifactPreviewUrl(sel.id)}></audio></div>
      {:else if h === 'none'}
        <p class="small muted pad">There is no inline preview for this file format. Use Download to open it locally.</p>
      {:else if body?.for === sel.id}
        {#if body.error}<div class="notice bad small pad" role="alert"><div>{body.error}</div></div>
        {:else if !body.text}<p class="small muted pad" role="status">Opening…</p>
        {:else if h === 'markdown'}<div class="md"><Markdown text={fileMarkdown(body.text)} /></div>
        {:else if csvData}
          <div class="tablewrap csv"><table class="t"><caption class="sr-only">{name}</caption>
            {#if csvData.rows[0]}<thead><tr>{#each csvData.rows[0] as hd, i (i)}<th scope="col">{hd}</th>{/each}</tr></thead>{/if}
            <tbody>{#each csvData.rows.slice(1) as r, i (i)}<tr>{#each r as c, j (j)}<td>{c}</td>{/each}</tr>{/each}</tbody>
          </table></div>
        {:else}<pre class="code"><code class="hljs">{@html highlighted}</code></pre>{/if}
        {#if body.cut}<p class="tiny muted pad">Showing the first 1 MB. Download the artifact for the full file.</p>{/if}
      {/if}
    </div>
  {:else}
    {#if buckets.length}
      <div class="pills" role="group" aria-label="Filter deliverables">
        {#each buckets as [k, lbl] (k)}
          <button type="button" class="pill" class:on={filter === k} aria-pressed={filter === k} onclick={() => (filter = k)}>{lbl}</button>
        {/each}
      </div>
    {/if}
    {#if !list.length}
      <p class="small muted pad">Deliverables generated during runs—documents, presentations, spreadsheets, reports, charts, media and code—appear here to preview, open and download.</p>
    {:else}
      <ul class="list">
        {#each list as a (a.id)}
          {@const name = artifactName(a.title, a.workspace_path)}
          <li>
            <button class="row" data-row={`artifact:${a.id}`} onclick={() => open(a)}>
              <span class="ico"><Icon name={iconOf(a)} size={16} /></span>
              <span class="tx">
                <span class="nm">{name}</span>
                <span class="tiny muted">{kindLabel(a.kind)}{a.size != null ? ` · ${bytes(a.size)}` : ''}{a.created_at ? ` · ${day(a.created_at)}` : ''}</span>
              </span>
            </button>
            <a class="btn ghost icon sm" href={artifactContentUrl(a.id)} download aria-label={`Download ${name}`} title="Download"><Icon name="download" size={15} /></a>
          </li>
        {/each}
      </ul>
    {/if}
  {/if}
</div>

<style>
  .arp { display: flex; flex-direction: column; }
  .arp.viewing { flex: 1; min-height: 0; }
  .limit { display: flex; padding: 6px 8px 0; }
  .pills { display: flex; flex-wrap: wrap; gap: 4px; padding: 8px 8px 2px; }
  .pill { all: unset; box-sizing: border-box; height: 24px; padding: 0 9px; border-radius: 999px; font-size: 12px; color: var(--fg-2); background: var(--bg-2); cursor: pointer; }
  .pill:hover { color: var(--fg); background: var(--hover); }
  .pill.on { background: var(--selected); color: var(--fg); font-weight: 600; }
  .pill:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .pad { margin: 12px; }
  .vh { display: flex; align-items: center; gap: 4px; padding: 6px 8px; border-bottom: 1px solid var(--border); min-height: 40px; box-sizing: border-box; }
  .ttl { flex: 1; min-width: 0; font-size: 13px; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .view { position: relative; flex: 1; min-height: 0; display: flex; flex-direction: column; overflow: auto; overscroll-behavior: contain; }
  .view iframe { flex: 1; width: 100%; min-height: 440px; border: 0; background: #fff; }
  .img { padding: 12px; display: grid; place-items: center; background: var(--bg-2); flex: 1; }
  .img img { max-width: 100%; height: auto; display: block; border-radius: var(--radius-sm); }
  .media-stage { padding: 12px; display: grid; place-items: center; background: var(--m-stage); flex: 1; }
  .media-stage.audio { background: var(--bg-2); }
  .media-stage video { max-width: 100%; max-height: 60vh; }
  .media-stage audio { width: min(100%, 380px); }
  .md { padding: 12px 14px; }
  .csv { margin: 8px 12px; max-height: 65vh; }
  .code { margin: 0; padding: 10px 12px; font: 12.5px/1.55 var(--mono); white-space: pre; overflow: auto; tab-size: 4; }
  .list { list-style: none; margin: 0; padding: 6px; display: grid; gap: 2px; }
  .list li { display: flex; align-items: center; gap: 2px; border-radius: var(--radius-sm); }
  .list li:hover { background: var(--hover); }
  .row { all: unset; box-sizing: border-box; flex: 1; min-width: 0; display: flex; align-items: center; gap: 10px; padding: 6px 8px; cursor: pointer; border-radius: var(--radius-sm); }
  .row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .ico { width: 28px; height: 28px; border-radius: var(--radius-sm); background: var(--bg-2); display: grid; place-items: center; flex: none; color: var(--fg-2); }
  .tx { display: grid; min-width: 0; }
  .nm { font-size: 13.5px; font-weight: 500; color: var(--fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
</style>
