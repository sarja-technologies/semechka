<script lang="ts">
  // What the agents produced: reports, documents, charts, code and data. A report or document is rendered, an HTML page or
  // chart is shown in a sandboxed frame without scripts (the server's preview, itself served with a CSP sandbox), a picture
  // from the preview too; a PDF has no preview here. Everything downloads (the content URL is always an attachment). The list
  // is opened with "Show all"; a file opened from it goes back to the list, and the panel's Back does that.
  import Icon from '$lib/components/Icon.svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import { artifact as loadArtifact, artifactContentUrl, artifactPreviewUrl } from '$lib/work2/client';
  import { bytes, day } from '$lib/work2/format';
  import { panel, showAllArtifacts, showTab } from '$lib/work2/panel.svelte';
  import { artifactName, kindLabel } from '$lib/work2/sidebar.ts';
  import { fileMarkdown, isMarkdownPath } from '$lib/work2/fileMarkdown';
  import type { ArtifactRec } from '$lib/work2/types';

  // artifacts: every artifact of the chat (an opened one is always found here); shown: the rows of the list, which a run
  // limit can narrow; limited: whether a limit is on, so "Show all artifacts" appears only when it hides something
  let { artifacts, shown, limited }: { artifacts: ArtifactRec[]; shown: ArtifactRec[]; limited: boolean } = $props();
  // an artifact_added event names the artifact (id, title, kind) but not its type or size: those come from GET /artifacts/{id}.
  // Only the artifact on screen is read when one is open; the list reads them all, since it shows their sizes.
  let meta = $state<Record<string, ArtifactRec>>({});
  const asked = new Set<string>();
  $effect(() => {
    const targets = panel.artifact ? artifacts.filter((a) => a.id === panel.artifact) : shown;
    for (const a of targets) {
      if (a.mime || asked.has(a.id)) continue;
      asked.add(a.id);
      loadArtifact(a.id).then((r) => { meta[a.id] = r; }).catch(() => { /* listed with what the event said */ });
    }
  });
  const full = (a: ArtifactRec): ArtifactRec => ({ ...a, ...(meta[a.id] ?? {}) });
  const list = $derived(shown.map(full));
  const hidden = $derived(limited && shown.length < artifacts.length);
  const sel = $derived(artifacts.map(full).find((a) => a.id === panel.artifact) ?? null);
  type Show = 'frame' | 'markdown' | 'text' | 'image' | 'pdf' | 'none';
  function how(a: ArtifactRec): Show {
    const m = (a.mime ?? '').toLowerCase(), p = (a.workspace_path ?? a.title).toLowerCase();
    if (m.startsWith('image/')) return 'image';
    if (m === 'application/pdf' || p.endsWith('.pdf')) return 'pdf';
    if (isMarkdownPath(a.workspace_path ?? a.title) || m.includes('markdown')) return 'markdown';   // a Markdown file is always formatted, whatever the server says
    if (m.includes('html') || a.kind === 'html' || a.kind === 'chart' || m === 'image/svg+xml') return 'frame';
    if (m.includes('markdown') || isMarkdownPath(a.workspace_path ?? a.title) || ((a.kind === 'report' || a.kind === 'document') && (!m || m.startsWith('text/')))) return 'markdown';
    if (m.startsWith('text/') || m.includes('json') || m.includes('csv') || a.kind === 'code' || a.kind === 'data') return 'text';
    return 'none';
  }
  let body = $state<{ for: string; text: string; error: string; cut: boolean } | null>(null);
  $effect(() => {
    const a = sel;
    if (!a) return;
    const h = how(a);
    if (h !== 'markdown' && h !== 'text') return;
    if (!a.mime && !meta[a.id] && a.kind !== 'report' && a.kind !== 'document') return;   // wait for the type
    if (body?.for === a.id) return;
    body = { for: a.id, text: '', error: '', cut: false };
    fetch(artifactContentUrl(a.id), { credentials: 'same-origin' }).then(async (r) => {
      if (!r.ok) throw new Error(r.status === 404 ? 'This artifact is no longer on the server.' : `The server answered ${r.status}.`);
      const t = await r.text();
      if (body?.for === a.id) body = { for: a.id, text: t.slice(0, 1_000_000), error: '', cut: t.length > 1_000_000 };
    }).catch((e) => { if (body?.for === a.id) body = { for: a.id, text: '', error: e instanceof Error && e.message ? e.message : 'Could not open it.', cut: false }; });
  });
  // a row of the list opens its artifact; Back (the panel's) returns to the list
  function open(a: ArtifactRec) { panel.deep = true; panel.row = `artifact:${a.id}`; panel.artifact = a.id; }
</script>

<div class="arp" class:viewing={!!sel}>
  {#if hidden}<div class="limit"><button class="btn ghost sm" onclick={showAllArtifacts}>Show all artifacts</button></div>{/if}
  {#if sel}
    {@const h = how(sel)}
    <div class="vh">
      <span class="ttl" title={artifactName(sel.title, sel.workspace_path)}>{artifactName(sel.title, sel.workspace_path)}</span>
      {#if sel.workspace_path}<button class="btn ghost icon sm" onclick={() => showTab('files', { file: sel.workspace_path, artifact: null })} aria-label="Show in Files" title="Show in Files"><Icon name="folder" size={15} /></button>{/if}
      <a class="btn ghost icon sm" href={artifactContentUrl(sel.id)} download aria-label={`Download ${artifactName(sel.title, sel.workspace_path)}`} title="Download"><Icon name="download" size={15} /></a>
    </div>
    <div class="view" data-testid="artifact-preview">
      {#if h === 'frame'}
        <iframe src={artifactPreviewUrl(sel.id)} sandbox="" title={`Preview of ${artifactName(sel.title, sel.workspace_path)}`} referrerpolicy="no-referrer"></iframe>
      {:else if h === 'image'}<div class="img"><img src={artifactPreviewUrl(sel.id)} alt={artifactName(sel.title, sel.workspace_path)} /></div>
      {:else if h === 'pdf'}<p class="small muted pad">PDF files have no preview here. Download it to open it.</p>
      {:else if h === 'none'}<p class="small muted pad">There is no preview for this kind of file. Download it to open it.</p>
      {:else if body?.for === sel.id}
        {#if body.error}<div class="notice bad small pad" role="alert"><div>{body.error}</div></div>
        {:else if !body.text}<p class="small muted pad" role="status">Opening…</p>
        {:else if h === 'markdown'}<div class="md"><Markdown text={fileMarkdown(body.text)} /></div>
        {:else}<pre class="code">{body.text}</pre>{/if}
        {#if body.cut}<p class="tiny muted pad">Showing the first 1 MB. Download it for the rest.</p>{/if}
      {/if}
    </div>
  {:else if !list.length}
    <p class="small muted pad">Reports, documents, charts and data the agents produce appear here to preview and download.</p>
  {:else}
    <ul class="list">
      {#each list as a (a.id)}
        <li>
          <button class="row" data-row={`artifact:${a.id}`} onclick={() => open(a)}>
            <Icon name={a.kind === 'chart' ? 'usage' : a.kind === 'code' ? 'code' : a.kind === 'image' ? 'image' : 'file'} size={16} />
            <span class="tx"><span class="nm">{artifactName(a.title, a.workspace_path)}</span><span class="tiny muted">{kindLabel(a.kind)}{a.size != null ? `, ${bytes(a.size)}` : ''}{a.created_at ? `, ${day(a.created_at)}` : ''}</span></span>
          </button>
          <a class="btn ghost icon sm" href={artifactContentUrl(a.id)} download aria-label={`Download ${artifactName(a.title, a.workspace_path)}`} title="Download"><Icon name="download" size={15} /></a>
        </li>
      {/each}
    </ul>
  {/if}
</div>

<style>
  .arp { display: flex; flex-direction: column; }
  /* an open artifact fills the panel and scrolls in its own box, so its name and buttons stay in view */
  .arp.viewing { flex: 1; min-height: 0; }
  .limit { display: flex; padding: 6px 8px 0; }
  .pad { margin: 12px; }
  .vh { display: flex; align-items: center; gap: 4px; padding: 6px 8px; border-bottom: 1px solid var(--border); min-height: 40px; box-sizing: border-box; }
  .ttl { flex: 1; min-width: 0; font-size: 13px; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .view { position: relative; flex: 1; min-height: 0; display: flex; flex-direction: column; overflow: auto; overscroll-behavior: contain; }
  .view iframe { flex: 1; width: 100%; min-height: 420px; border: 0; background: #fff; }
  .img { padding: 12px; display: grid; place-items: center; background: var(--bg-2); }
  .img img { max-width: 100%; height: auto; display: block; }
  .md { padding: 12px 14px; }
  .code { margin: 0; padding: 10px 12px; font: 12.5px/1.55 var(--mono); white-space: pre-wrap; overflow-wrap: anywhere; }
  .list { list-style: none; margin: 0; padding: 6px; display: grid; gap: 2px; }
  .list li { display: flex; align-items: center; gap: 2px; border-radius: var(--radius-sm); }
  .list li:hover { background: var(--hover); }
  .row { all: unset; box-sizing: border-box; flex: 1; min-width: 0; display: flex; align-items: center; gap: 10px; padding: 6px 8px; cursor: pointer; border-radius: var(--radius-sm); }
  .row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .row :global(svg) { flex: none; color: var(--fg-muted); }
  .tx { display: grid; min-width: 0; }
  .nm { font-size: 14px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
</style>
