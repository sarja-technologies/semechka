<script lang="ts">
  // Artifacts sidebar view: lists all generated & user-created deliverables (Documents, Presentations, Spreadsheets,
  // Images, Videos, Code, Reports, Charts, PDFs) with category filters, and opens ArtifactViewer inline.
  import Icon from '$lib/components/Icon.svelte';
  import ArtifactViewer from './ArtifactViewer.svelte';
  import { artifact as loadArtifact, artifactContentUrl } from '$lib/work2/client';
  import { bytes, day, fileIcon } from '$lib/work2/format';
  import { panel, showAllArtifacts } from '$lib/work2/panel.svelte';
  import { artifactName, kindLabel } from '$lib/work2/sidebar.ts';
  import type { ArtifactRec } from '$lib/work2/types';

  let {
    artifacts,
    shown,
    limited,
    oncreate,
    onupdated,
    ondeleted
  }: {
    artifacts: ArtifactRec[];
    shown: ArtifactRec[];
    limited: boolean;
    oncreate?: () => void;
    onupdated?: (a: ArtifactRec) => void;
    ondeleted?: (id: string) => void;
  } = $props();

  let meta = $state<Record<string, ArtifactRec>>({});
  const asked = new Set<string>();
  $effect(() => {
    const targets = panel.artifact ? artifacts.filter((a) => a.id === panel.artifact) : shown;
    for (const a of targets) {
      if (a.mime || asked.has(a.id)) continue;
      asked.add(a.id);
      loadArtifact(a.id).then((r) => {
        meta[a.id] = r;
      }).catch(() => { /* listed with event metadata */ });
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

  function iconOf(a: ArtifactRec): string {
    if (a.kind === 'chart') return 'usage';
    if (a.kind === 'presentation') return 'presentation';
    if (a.kind === 'spreadsheet') return 'spreadsheet';
    return fileIcon(a.workspace_path ?? a.title, 'file', a.mime ?? '');
  }

  function open(a: ArtifactRec) {
    panel.deep = true;
    panel.wide = true;
    panel.row = `artifact:${a.id}`;
    panel.artifact = a.id;
  }

  function handleUpdated(a: ArtifactRec) {
    meta[a.id] = a;
    onupdated?.(a);
  }

  function handleDeleted(id: string) {
    if (panel.artifact === id) {
      panel.artifact = null;
      panel.deep = false;
      panel.wide = false;
    }
    ondeleted?.(id);
  }
</script>

<div class="arp" class:viewing={!!sel}>
  {#if hidden}<div class="limit"><button type="button" class="btn ghost sm" onclick={showAllArtifacts}>Show all artifacts</button></div>{/if}
  {#if sel}
    <ArtifactViewer artifact={sel} onupdated={handleUpdated} ondeleted={handleDeleted} />
  {:else}
    {#if buckets.length || oncreate}
      <div class="top-row">
        {#if buckets.length}
          <div class="pills" role="group" aria-label="Filter deliverables">
            {#each buckets as [k, lbl] (k)}
              <button type="button" class="pill" class:on={filter === k} aria-pressed={filter === k} onclick={() => (filter = k)}>{lbl}</button>
            {/each}
          </div>
        {/if}
        <span class="spacer"></span>
        {#if oncreate}
          <button type="button" class="btn ghost sm" onclick={oncreate}><Icon name="plus" size={13} /> New</button>
        {/if}
      </div>
    {/if}
    {#if !list.length}
      <p class="small muted pad">Deliverables generated during runs or created by you—documents, spreadsheets, code, charts and media—appear here to preview, edit and download.</p>
    {:else}
      <ul class="list">
        {#each list as a (a.id)}
          {@const name = artifactName(a.title, a.workspace_path)}
          <li>
            <button type="button" class="row" data-row={`artifact:${a.id}`} onclick={() => open(a)}>
              <span class="ico"><Icon name={iconOf(a)} size={16} /></span>
              <span class="tx">
                <span class="nm">{name}</span>
                <span class="tiny muted">
                  {kindLabel(a.kind)}{a.version_n && a.version_n > 1 ? ` · v${a.version_n}` : ''}{a.size != null ? ` · ${bytes(a.size)}` : ''}{a.created_at ? ` · ${day(a.created_at)}` : ''}
                </span>
              </span>
            </button>
            <a class="btn ghost icon sm dl" href={artifactContentUrl(a.id)} download aria-label={`Download ${name}`} title="Download">
              <Icon name="download" size={15} />
            </a>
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
  .top-row { display: flex; align-items: center; gap: 6px; padding: 8px 8px 2px; flex-wrap: wrap; }
  .pills { display: flex; flex-wrap: wrap; gap: 4px; }
  .pill { all: unset; box-sizing: border-box; height: 24px; padding: 0 9px; border-radius: 999px; font-size: 12px; color: var(--fg-2); background: var(--bg-2); cursor: pointer; }
  .pill:hover { color: var(--fg); background: var(--hover); }
  .pill.on { background: var(--selected); color: var(--fg); font-weight: 600; }
  .pill:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .pad { margin: 12px; }
  .list { list-style: none; margin: 0; padding: 6px; display: grid; gap: 2px; }
  .list li { display: flex; align-items: center; gap: 2px; border-radius: var(--radius-sm); }
  .list li:hover { background: var(--hover); }
  .row { all: unset; box-sizing: border-box; flex: 1; min-width: 0; display: flex; align-items: center; gap: 10px; padding: 6px 8px; cursor: pointer; border-radius: var(--radius-sm); }
  .row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .ico { width: 28px; height: 28px; border-radius: var(--radius-sm); background: var(--bg-2); display: grid; place-items: center; flex: none; color: var(--fg-2); }
  .tx { display: grid; min-width: 0; }
  .nm { font-size: 13.5px; font-weight: 500; color: var(--fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .dl { opacity: 0.72; }
  .list li:hover .dl, .dl:focus-visible { opacity: 1; }
</style>
