<script lang="ts">
  // What the agents produced: reports, documents, charts, code and data. A report or document is rendered, an HTML page or
  // chart is shown in a sandboxed frame without scripts (the server's preview, itself served with a CSP sandbox), a picture
  // from the preview too; a PDF has no preview here. Everything downloads (the content URL is always an attachment).
  import Icon from '$lib/components/Icon.svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import { documentMarkdown } from '$lib/mdfix';
  import { artifact as loadArtifact, artifactContentUrl, artifactPreviewUrl } from '$lib/work2/client';
  import { bytes, day } from '$lib/work2/format';
  import { panel, showTab } from '$lib/work2/panel.svelte';
  import type { ArtifactRec } from '$lib/work2/types';

  let { artifacts }: { artifacts: ArtifactRec[] } = $props();
  // an artifact_added event names the artifact (id, title, kind) but not its type or size: those come from GET /artifacts/{id}
  let meta = $state<Record<string, ArtifactRec>>({});
  const asked = new Set<string>();
  $effect(() => {
    for (const a of artifacts) {
      if (a.mime || asked.has(a.id)) continue;
      asked.add(a.id);
      loadArtifact(a.id).then((r) => { meta[a.id] = r; }).catch(() => { /* listed with what the event said */ });
    }
  });
  const full = (a: ArtifactRec): ArtifactRec => ({ ...a, ...(meta[a.id] ?? {}) });
  const list = $derived(artifacts.map(full));
  const sel = $derived(list.find((a) => a.id === panel.artifact) ?? null);
  const KIND: Record<string, string> = { report: 'Report', document: 'Document', chart: 'Chart', code: 'Code', data: 'Data', html: 'Web page', image: 'Picture', other: 'File' };
  type Show = 'frame' | 'markdown' | 'text' | 'image' | 'pdf' | 'none';
  function how(a: ArtifactRec): Show {
    const m = (a.mime ?? '').toLowerCase(), p = (a.workspace_path ?? a.title).toLowerCase();
    if (m.startsWith('image/')) return 'image';
    if (m === 'application/pdf' || p.endsWith('.pdf')) return 'pdf';
    if (m.includes('html') || a.kind === 'html' || a.kind === 'chart' || m === 'image/svg+xml') return 'frame';
    if (m.includes('markdown') || /\.(md|markdown)$/.test(p) || ((a.kind === 'report' || a.kind === 'document') && (!m || m.startsWith('text/')))) return 'markdown';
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
</script>

<div class="arp">
  {#if sel}
    {@const h = how(sel)}
    <div class="vh">
      <button class="btn ghost sm" onclick={() => (panel.artifact = null)} aria-label="Back to the artifacts"><Icon name="chevleft" size={14} /> Artifacts</button>
      <span class="ttl" title={sel.title}>{sel.title}</span>
      {#if sel.workspace_path}<button class="btn ghost icon sm" onclick={() => showTab('files', { file: sel.workspace_path, artifact: null })} aria-label="Show in Files" title="Show in Files"><Icon name="folder" size={15} /></button>{/if}
      <a class="btn ghost icon sm" href={artifactContentUrl(sel.id)} download aria-label={`Download ${sel.title}`} title="Download"><Icon name="download" size={15} /></a>
    </div>
    <div class="view" data-testid="artifact-preview">
      {#if h === 'frame'}
        <iframe src={artifactPreviewUrl(sel.id)} sandbox="" title={`Preview of ${sel.title}`} referrerpolicy="no-referrer"></iframe>
      {:else if h === 'image'}<div class="img"><img src={artifactPreviewUrl(sel.id)} alt={sel.title} /></div>
      {:else if h === 'pdf'}<p class="small muted pad">PDF files have no preview here. Download it to open it.</p>
      {:else if h === 'none'}<p class="small muted pad">There is no preview for this kind of file. Download it to open it.</p>
      {:else if body?.for === sel.id}
        {#if body.error}<div class="notice bad small pad" role="alert"><div>{body.error}</div></div>
        {:else if !body.text}<p class="small muted pad" role="status">Opening…</p>
        {:else if h === 'markdown'}<div class="md"><Markdown text={documentMarkdown(body.text)} /></div>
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
          <button class="row" onclick={() => (panel.artifact = a.id)}>
            <Icon name={a.kind === 'chart' ? 'usage' : a.kind === 'code' ? 'code' : a.kind === 'image' ? 'image' : 'file'} size={16} />
            <span class="tx"><span class="nm">{a.title}</span><span class="tiny muted">{KIND[a.kind] ?? KIND.other}{a.size != null ? `, ${bytes(a.size)}` : ''}{a.created_at ? `, ${day(a.created_at)}` : ''}</span></span>
          </button>
          <a class="btn ghost icon sm" href={artifactContentUrl(a.id)} download aria-label={`Download ${a.title}`} title="Download"><Icon name="download" size={15} /></a>
        </li>
      {/each}
    </ul>
  {/if}
</div>

<style>
  .arp { display: flex; flex-direction: column; min-height: 0; flex: 1; }
  .pad { margin: 12px; }
  .vh { display: flex; align-items: center; gap: 4px; padding: 6px 8px; border-bottom: 1px solid var(--border); min-height: 40px; box-sizing: border-box; }
  .ttl { flex: 1; min-width: 0; font-size: 13px; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .view { flex: 1; min-height: 0; display: flex; flex-direction: column; overflow: auto; }
  .view iframe { flex: 1; width: 100%; min-height: 420px; border: 0; background: #fff; }
  .img { padding: 12px; display: grid; place-items: center; background: var(--bg-2); }
  .img img { max-width: 100%; height: auto; display: block; }
  .md { padding: 12px 14px; }
  .code { margin: 0; padding: 10px 12px; font: 12.5px/1.55 var(--mono); white-space: pre-wrap; overflow-wrap: anywhere; }
  .list { list-style: none; margin: 0; padding: 6px; display: grid; gap: 2px; overflow: auto; }
  .list li { display: flex; align-items: center; gap: 2px; border-radius: var(--radius-sm); }
  .list li:hover { background: var(--hover); }
  .row { all: unset; box-sizing: border-box; flex: 1; min-width: 0; display: flex; align-items: center; gap: 10px; padding: 6px 8px; cursor: pointer; border-radius: var(--radius-sm); }
  .row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .row :global(svg) { flex: none; color: var(--fg-muted); }
  .tx { display: grid; min-width: 0; }
  .nm { font-size: 14px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
</style>
