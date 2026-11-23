<script lang="ts">
  // Project Media & Project-Scoped Generation Queue inside Video Studio:
  // - Shows active/pending/failed jobs for this project (progress, cancel, reorder, retry)
  // - Shows all AI-generated images & videos with independent preview, variant switcher (1080p/2K), applied steps metadata,
  //   Regenerate, Use as I2V Start Frame, drag-to-timeline, and one-click "+ Timeline" / "+ Overlay"
  // - Also keeps secondary computer upload & Library import neatly available at the bottom.
  import Icon from '$lib/components/Icon.svelte';
  import MediaThumb from '$lib/components/media/MediaThumb.svelte';
  import { contentUrl, fmtDuration, type Asset } from '$lib/media/assets';
  import type { MediaQueue, QueueJob } from '$lib/media/queue.svelte';
  import type { Editor } from '$lib/editor/store.svelte';
  import type { ProjectMediaItem } from '$lib/editor/types';

  let {
    ed,
    queue,
    onregenerate,
    onuseasstart,
    onupload,
    onlibrary,
    mode = 'media'
  }: {
    ed: Editor;
    queue: MediaQueue;
    mode?: 'media' | 'queue';
    onregenerate?: (info: { kind: 'image' | 'video'; prompt: string; modelId?: string }) => void;
    onuseasstart?: (asset: Asset) => void;
    onupload?: () => void;
    onlibrary?: () => void;
  } = $props();

  let selectedVariant = $state<Record<string, number>>({});
  let previewItem = $state<ProjectMediaItem | null>(null);
  let filter = $state<'all' | 'image' | 'video' | 'audio'>('all');

  function activeAsset(item: ProjectMediaItem): Asset | null {
    const vars = item.variants ?? [];
    if (!vars.length) return null;
    const idx = Math.min(selectedVariant[item.id] ?? 0, vars.length - 1);
    return vars[idx] as Asset;
  }

  function addItem(item: ProjectMediaItem, track = 0) {
    const a = activeAsset(item);
    if (!a) return;
    ed.add([a], { track, prompt: item.prompt, model: item.model });
  }

  function onDragStart(e: DragEvent, item: ProjectMediaItem) {
    const a = activeAsset(item);
    if (!a || !e.dataTransfer) return;
    e.dataTransfer.effectAllowed = 'copy';
    e.dataTransfer.setData(
      'application/x-semechka-asset',
      JSON.stringify({ asset: a, prompt: item.prompt, model: item.model })
    );
  }

  const allItems = $derived([...ed.projectMedia.generated, ...ed.projectMedia.imported]);
  const filteredItems = $derived(filter === 'all' ? allItems : allItems.filter((x) => x.kind === filter));

  function statusLabel(j: QueueJob): string {
    return { pending: 'Pending', generating: 'Generating', enhancing: 'Enhancing', interpolating: 'Interpolating FPS', completed: 'Completed', failed: 'Failed', cancelled: 'Cancelled' }[j.display_status] ?? j.status;
  }
  function stepsText(applied: Record<string, any> | null | undefined, params: Record<string, any> | null | undefined): string {
    const st = applied?.steps ?? params?.steps;
    return st ? `${st} steps` : '';
  }
</script>

{#if mode === 'queue'}
  <div class="pane" data-testid="studio-queue-panel">
    <div class="q-summary">
      <span><strong>{queue.counts.active}</strong> running · <strong>{queue.counts.pending}</strong> pending · <strong>{queue.counts.completed}</strong> done</span>
    </div>

    {#if queue.error}
      <div class="notice bad tiny" role="alert"><div>{queue.error}</div></div>
    {/if}

    {#if !queue.active.length && !queue.pending.length && !queue.finished.length}
      <div class="empty-box">
        <Icon name="video" size={22} />
        <p class="small">No generations queued for this project yet.</p>
        <p class="tiny muted">Use the <strong>Generate</strong> tab to create images or queue multiple videos directly inside this workspace.</p>
      </div>
    {:else}
      {#if queue.active.length}
        <h4 class="sec-h">Generating now</h4>
        {#each queue.active as j (j.id)}
          <div class="qcard active" data-testid="studio-queue-item" data-status={j.display_status}>
            <div class="qtop">
              <span class="pill live">{statusLabel(j)}</span>
              <span class="tiny muted">{j.kind === 'image' ? 'Image' : 'Video'}{j.model ? ` · ${j.model}` : ''}</span>
              {#if j.can_cancel}
                <button type="button" class="ibtn" disabled={!!queue.busyIds[j.id]} onclick={() => queue.cancel(j.id)} title="Cancel" aria-label="Cancel"><Icon name="x" size={13} /></button>
              {/if}
            </div>
            <p class="qprompt">{j.prompt}</p>
            <div class="pbar"><span style:width={`${Math.round((j.progress ?? 0.08) * 100)}%`}></span></div>
            <div class="qmeta tiny muted">
              <span>{j.progress_text || 'Working…'}</span>
              {#if j.progress != null}<span>{Math.round(j.progress * 100)}%</span>{/if}
            </div>
          </div>
        {/each}
      {/if}

      {#if queue.pending.length}
        <h4 class="sec-h">Pending ({queue.pending.length})</h4>
        {#each queue.pending as j, idx (j.id)}
          <div class="qcard" data-testid="studio-queue-item" data-status={j.display_status}>
            <div class="qtop">
              <span class="pill">#{j.queue_position ?? idx + 1} {statusLabel(j)}</span>
              <span class="tiny muted">{j.kind === 'image' ? 'Image' : 'Video'}{j.model ? ` · ${j.model}` : ''}</span>
              <span class="qacts">
                {#if j.can_reorder}
                  <button type="button" class="ibtn" disabled={idx === 0} onclick={() => queue.move(j.id, -1)} title="Move up" aria-label="Move up"><Icon name="up" size={12} /></button>
                  <button type="button" class="ibtn" disabled={idx >= queue.pending.length - 1} onclick={() => queue.move(j.id, 1)} title="Move down" aria-label="Move down"><Icon name="down" size={12} /></button>
                {/if}
                {#if j.can_cancel}
                  <button type="button" class="ibtn" disabled={!!queue.busyIds[j.id]} onclick={() => queue.cancel(j.id)} title="Cancel" aria-label="Cancel"><Icon name="x" size={13} /></button>
                {/if}
              </span>
            </div>
            <p class="qprompt">{j.prompt}</p>
            {#if j.params?.seconds || j.params?.steps}
              <p class="tiny muted">{[j.params?.seconds ? `${j.params.seconds}s` : '', stepsText(j.applied, j.params)].filter(Boolean).join(' · ')}</p>
            {/if}
          </div>
        {/each}
      {/if}

      {#if queue.finished.length}
        <h4 class="sec-h">Finished ({queue.finished.length})</h4>
        {#each queue.finished as j (j.id)}
          {@const firstAsset = j.assets?.[0] as Asset | undefined}
          <div class="qcard done" data-testid="studio-queue-item" data-status={j.display_status}>
            <div class="qtop">
              <span class="pill" class:ok={j.status === 'completed'} class:bad={j.status === 'failed'}>{statusLabel(j)}</span>
              <span class="tiny muted">{j.kind === 'image' ? 'Image' : 'Video'}{j.model ? ` · ${j.model}` : ''}</span>
              <span class="qacts">
                {#if j.can_retry}
                  <button type="button" class="ibtn" disabled={!!queue.busyIds[j.id]} onclick={() => queue.retry(j.id)} title="Retry" aria-label="Retry"><Icon name="refresh" size={12} /></button>
                {/if}
                <button type="button" class="ibtn" onclick={() => onregenerate?.({ kind: j.kind, prompt: j.prompt, modelId: j.model_id })} title="Reuse prompt & settings" aria-label="Regenerate"><Icon name="edit" size={12} /></button>
              </span>
            </div>
            <p class="qprompt">{j.prompt}</p>
            {#if j.error}<p class="tiny err">{j.error}</p>{/if}
            {#if j.status === 'completed' && firstAsset}
              <div class="qprev">
                {#if j.kind === 'video'}
                  <!-- svelte-ignore a11y_media_has_caption -->
                  <video class="qvid" controls preload="metadata" src={contentUrl(firstAsset)} data-testid="studio-queue-video"></video>
                {:else}
                  <img class="qimg" src={contentUrl(firstAsset)} alt={j.prompt} data-testid="studio-queue-image" />
                {/if}
                <div class="qfoot">
                  <span class="tiny muted">{[firstAsset.width && firstAsset.height ? `${firstAsset.width}×${firstAsset.height}` : '', firstAsset.duration ? `${firstAsset.duration.toFixed(1)}s` : '', stepsText(j.applied, j.params)].filter(Boolean).join(' · ')}</span>
                  <button type="button" class="btn sm primary" onclick={() => ed.add([firstAsset], { prompt: j.prompt, model: j.model })} data-testid="queue-add-timeline">
                    <Icon name="plus" size={12} /> Timeline
                  </button>
                </div>
              </div>
            {/if}
          </div>
        {/each}
      {/if}
    {/if}
  </div>
{:else}
  <div class="pane" data-testid="studio-media-panel">
    <div class="mbar">
      <div class="chips" role="radiogroup" aria-label="Filter project media">
        {#each [['all', 'All'], ['image', 'Images'], ['video', 'Videos'], ['audio', 'Audio']] as [k, lbl] (k)}
          <button type="button" role="radio" aria-checked={filter === k} class="chip" class:on={filter === k} onclick={() => (filter = k as any)}>{lbl}</button>
        {/each}
      </div>
      <div class="imp-btns">
        <button type="button" class="btn sm" onclick={() => onupload?.()} title="Upload video, image, or audio from your computer" data-testid="studio-upload-btn"><Icon name="upload" size={13} /> Upload</button>
        <button type="button" class="btn sm" onclick={() => onlibrary?.()} title="Import from your Semechka Library" data-testid="studio-library-btn"><Icon name="library" size={13} /> Library</button>
      </div>
    </div>

    {#if previewItem}
      {@const pa = activeAsset(previewItem)}
      {#if pa}
        <div class="lightbox" data-testid="studio-media-preview">
          <div class="lb-head">
            <strong class="tiny trunc">{previewItem.name}</strong>
            <button type="button" class="ibtn" onclick={() => (previewItem = null)} aria-label="Close preview"><Icon name="x" size={14} /></button>
          </div>
          {#if previewItem.kind === 'video'}
            <!-- svelte-ignore a11y_media_has_caption -->
            <video class="lb-media" controls autoplay playsinline src={contentUrl(pa)}></video>
          {:else if previewItem.kind === 'audio'}
            <audio class="lb-audio" controls src={contentUrl(pa)}></audio>
          {:else}
            <img class="lb-media" src={contentUrl(pa)} alt={previewItem.prompt || previewItem.name} />
          {/if}
          {#if previewItem.prompt}<p class="tiny muted lb-p">{previewItem.prompt}</p>{/if}
          <div class="lb-acts">
            <button type="button" class="btn sm primary" onclick={() => addItem(previewItem!, 0)} data-testid="preview-add-timeline"><Icon name="plus" size={13} /> Add to Timeline</button>
            {#if previewItem.kind !== 'audio'}
              <button type="button" class="btn sm" onclick={() => addItem(previewItem!, 1)}>+ Overlay (V2)</button>
            {/if}
            {#if previewItem.kind === 'image'}
              <button type="button" class="btn sm" onclick={() => { onuseasstart?.(pa); previewItem = null; }}>Animate (I2V)</button>
            {/if}
          </div>
        </div>
      {/if}
    {/if}

    {#if !filteredItems.length}
      <div class="empty-box">
        <Icon name="imajutsu" size={22} />
        <p class="small">No {filter === 'all' ? 'project media' : filter} yet.</p>
        <p class="tiny muted">Generate images or videos in the <strong>Generate</strong> tab — they appear here automatically ready to drag or add onto your timeline.</p>
      </div>
    {:else}
      <div class="mgrid" data-testid="studio-media-list">
        {#each filteredItems as item (item.id)}
          {@const a = activeAsset(item)}
          {#if a}
            <div class="mcard" role="listitem" draggable="true" ondragstart={(e) => onDragStart(e, item)} data-testid="studio-media-card" data-kind={item.kind}>
              <button type="button" class="mthumb" onclick={() => (previewItem = previewItem?.id === item.id ? null : item)} title="Preview asset">
                <MediaThumb id={a.id} kind={item.kind} name={item.name} duration={a.duration} ratio="16 / 9" />
                <span class="badge-k">{item.origin === 'generated' ? 'AI' : 'File'} · {item.kind}</span>
              </button>
              <div class="mbody">
                <p class="mname" title={item.prompt || item.name}>{item.prompt || item.name}</p>
                <p class="tiny muted mmeta">
                  {[
                    item.model,
                    a.width && a.height ? `${a.width}×${a.height}` : '',
                    a.duration ? fmtDuration(a.duration, true) : '',
                    stepsText(item.applied, item.params)
                  ].filter(Boolean).join(' · ')}
                </p>
                {#if item.variants.length > 1}
                  <div class="vrow">
                    {#each item.variants as v, vi (v.id)}
                      <button type="button" class="vpill" class:on={(selectedVariant[item.id] ?? 0) === vi} onclick={() => (selectedVariant = { ...selectedVariant, [item.id]: vi })}>
                        {v.label || v.variant || `V${vi + 1}`}
                      </button>
                    {/each}
                  </div>
                {/if}
                <div class="macts">
                  <button type="button" class="btn sm primary" onclick={() => addItem(item, 0)} data-testid="media-add-timeline">
                    <Icon name="plus" size={12} /> Add to Timeline
                  </button>
                  {#if item.kind !== 'audio'}
                    <button type="button" class="btn sm" onclick={() => addItem(item, 1)} title="Add as V2 Overlay">+ V2</button>
                  {/if}
                  {#if item.kind === 'image'}
                    <button type="button" class="ibtn" onclick={() => onuseasstart?.(a)} title="Animate as Video (I2V)" aria-label="Animate as Video"><Icon name="video" size={13} /></button>
                  {/if}
                  {#if item.origin === 'generated' && (item.kind === 'image' || item.kind === 'video')}
                    <button type="button" class="ibtn" onclick={() => onregenerate?.({ kind: item.kind as 'image' | 'video', prompt: item.prompt, modelId: item.model_id ?? undefined })} title="Regenerate with prompt" aria-label="Regenerate"><Icon name="refresh" size={13} /></button>
                  {/if}
                </div>
              </div>
            </div>
          {/if}
        {/each}
      </div>
    {/if}
  </div>
{/if}

<style>
  .pane { display: grid; gap: 10px; align-content: start; min-width: 0; }
  .q-summary { font-size: 12px; color: var(--fg-muted); padding: 6px 8px; border-radius: var(--radius-sm); background: var(--bg-2); border: 1px solid var(--border); }
  .q-summary strong { color: var(--fg); }
  .sec-h { margin: 4px 0 0; font-size: 11.5px; text-transform: uppercase; letter-spacing: 0.04em; color: var(--fg-muted); }
  .empty-box { display: grid; justify-items: center; text-align: center; gap: 6px; padding: 20px 10px; color: var(--fg-muted); border: 1px dashed var(--border); border-radius: var(--radius-sm); }
  .empty-box p { margin: 0; }
  .qcard { display: grid; gap: 6px; padding: 8px; border-radius: var(--radius-sm); border: 1px solid var(--border); background: var(--bg-2); min-width: 0; }
  .qcard.active { border-color: var(--accent); }
  .qtop { display: flex; align-items: center; gap: 6px; min-width: 0; }
  .qacts { margin-left: auto; display: inline-flex; gap: 2px; }
  .pill { font-size: 11px; font-weight: 600; padding: 2px 7px; border-radius: 999px; background: var(--card-bg); border: 1px solid var(--border); color: var(--fg-2); }
  .pill.live { border-color: var(--accent); color: var(--accent); }
  .pill.ok { color: var(--ok, #2aa876); }
  .pill.bad { color: var(--danger); }
  .qprompt { margin: 0; font-size: 12.5px; line-height: 1.35; display: -webkit-box; line-clamp: 2; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
  .pbar { height: 5px; border-radius: 3px; background: var(--card-bg); overflow: hidden; }
  .pbar span { display: block; height: 100%; background: var(--accent); transition: width 0.25s var(--ease); }
  .qmeta { display: flex; justify-content: space-between; gap: 6px; }
  .qprev { display: grid; gap: 6px; }
  .qvid, .qimg { width: 100%; max-height: 168px; border-radius: 6px; background: #000; object-fit: contain; display: block; }
  .qfoot { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
  .err { color: var(--danger); margin: 0; }

  .mbar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 6px; }
  .chips { display: flex; gap: 4px; flex-wrap: wrap; }
  .chip { all: unset; box-sizing: border-box; height: 24px; padding: 0 8px; border-radius: 999px; border: 1px solid var(--border); font-size: 11.5px; color: var(--fg-muted); cursor: pointer; }
  .chip:hover { background: var(--hover); color: var(--fg); }
  .chip.on { background: var(--selected); color: var(--fg); border-color: var(--accent); font-weight: 600; }
  .imp-btns { display: inline-flex; gap: 4px; }

  .lightbox { display: grid; gap: 8px; padding: 8px; border-radius: var(--radius-sm); border: 1px solid var(--accent); background: var(--bg-2); }
  .lb-head { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
  .lb-media { width: 100%; max-height: 200px; border-radius: 6px; background: #000; object-fit: contain; }
  .lb-audio { width: 100%; }
  .lb-p { margin: 0; line-height: 1.35; }
  .lb-acts { display: flex; flex-wrap: wrap; gap: 6px; }

  .mgrid { display: grid; gap: 8px; min-width: 0; }
  .mcard { display: grid; gap: 6px; padding: 6px; border-radius: var(--radius-sm); border: 1px solid var(--border); background: var(--bg-2); cursor: grab; min-width: 0; }
  .mcard:hover { border-color: var(--border-strong); }
  .mthumb { all: unset; position: relative; display: block; border-radius: 6px; overflow: hidden; border: 1px solid var(--border); cursor: pointer; }
  .badge-k { position: absolute; left: 5px; top: 5px; font-size: 10.5px; font-weight: 600; padding: 2px 6px; border-radius: 5px; background: rgba(10, 12, 14, 0.78); color: #f5f5f5; text-transform: capitalize; }
  .mbody { display: grid; gap: 4px; min-width: 0; }
  .mname { margin: 0; font-size: 12.5px; font-weight: 500; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .mmeta { margin: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .vrow { display: flex; flex-wrap: wrap; gap: 4px; }
  .vpill { all: unset; font-size: 10.5px; padding: 1px 6px; border-radius: 4px; border: 1px solid var(--border); color: var(--fg-muted); cursor: pointer; }
  .vpill.on { border-color: var(--accent); color: var(--fg); background: var(--selected); font-weight: 600; }
  .macts { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; margin-top: 2px; }
  .ibtn { all: unset; width: 26px; height: 26px; border-radius: 6px; display: grid; place-items: center; color: var(--fg-muted); cursor: pointer; }
  .ibtn:hover:not(:disabled) { background: var(--hover); color: var(--fg); }
  .ibtn:disabled { opacity: 0.35; cursor: default; }
  .trunc { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
</style>
