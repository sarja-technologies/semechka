<script lang="ts">
  // Video Studio FFmpeg Export dialog:
  // Renders the full multitrack composition (images, videos, transitions, V2 overlays, animated text, multitrack audio)
  // on the server into a playable MP4/WebM saved in the Library, with optional SeedVR2 2K enhancement.
  import { onDestroy } from 'svelte';
  import Modal from '$lib/components/Modal.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import { get, post } from '$lib/api';
  import { errText } from '$lib/chat/thread.svelte';
  import { contentUrl, fmtSize, type Asset } from '$lib/media/assets';
  import type { Editor } from '$lib/editor/store.svelte';
  import { canvasRatio } from '$lib/editor/geometry';

  let { ed, open = $bindable(false) }: { ed: Editor; open: boolean } = $props();
  let height = $state<360 | 480 | 720 | 1080 | 1440 | 2160>(720);
  let format = $state<'mp4' | 'webm'>('mp4');
  let quality = $state<'draft' | 'standard' | 'high'>('standard');
  let fps = $state(0);
  let enhance2k = $state(false);
  let name = $state('');
  let task = $state<{ id: string; status: string; progress: number; stage?: string | null; note?: string | null; error: string | null; asset: Asset | null } | null>(null);
  let err = $state('');
  let poll: ReturnType<typeof setInterval> | null = null;

  const running = $derived(task?.status === 'running');
  const ratio = $derived(canvasRatio(ed.doc, ed.dim));
  const out = $derived.by(() => {
    const e = (n: number) => { const r = Math.round(n); return r - (r % 2); };
    return ratio >= 1 ? [e(height * ratio), e(height)] : [e(height), e(height / ratio)];
  });
  const SIZES: [360 | 480 | 720 | 1080 | 1440 | 2160, string][] = [
    [360, '360p (Fast preview)'],
    [480, '480p'],
    [720, '720p (HD)'],
    [1080, '1080p (Full HD)'],
    [1440, '1440p (2K)'],
    [2160, '2160p (4K)']
  ];

  $effect(() => {
    if (open && ed.project) {
      if (!name) name = ed.project.title;
      const p = ed.doc.export_preset;
      if (p && !task) {
        height = p.height;
        format = p.format;
        quality = p.quality;
        fps = p.fps ?? 0;
        enhance2k = Boolean(p.enhance_2k);
      }
    }
  });
  $effect(() => { if (!open && !running) { task = null; err = ''; } });

  async function start() {
    err = ''; task = null;
    ed.setExportPreset({ height, format, quality, fps: fps || null, enhance_2k: enhance2k });
    if (!(await ed.save()) && ed.saveState !== 'saved') {
      err = 'The project could not be saved first. ' + (ed.saveError || '');
      return;
    }
    try {
      const t = await post(`/api/editor/projects/${ed.project!.id}/export`, {
        height,
        format,
        quality,
        fps: fps || null,
        name: name.trim() || null,
        enhance_2k: enhance2k
      });
      task = t;
      poll = setInterval(follow, 800);
    } catch (e) { err = errText(e); }
  }
  async function follow() {
    if (!task) return;
    try {
      const t = await get(`/api/media/edits/${task.id}`);
      task = t;
      if (t.status !== 'running') { clearInterval(poll!); poll = null; }
    } catch (e) { err = errText(e); clearInterval(poll!); poll = null; }
  }
  async function cancel() {
    if (task) {
      try { task = await post(`/api/media/edits/${task.id}/cancel`, {}); } catch (e) { err = errText(e); }
    }
  }
  onDestroy(() => { if (poll) clearInterval(poll); });
</script>

<Modal bind:open title="Export video" wide>
  {#if task?.status === 'completed' && task.asset}
    <div class="done" data-testid="export-done">
      <!-- svelte-ignore a11y_media_has_caption -->
      <video class="res" controls preload="metadata" src={contentUrl(task.asset as Asset)} data-testid="export-video"></video>
      <p class="small"><strong>{task.asset.name}</strong> · {task.asset.width} × {task.asset.height} · {fmtSize(task.asset.size)}. Saved to your Library.</p>
      {#if task.note}<p class="tiny muted" data-testid="export-note">{task.note}</p>{/if}
    </div>
  {:else if task && (running || task.status === 'failed' || task.status === 'cancelled')}
    <div class="prog" role="status" aria-live="polite">
      <p data-testid="export-stage">{running ? (task.stage || 'Rendering multitrack video with FFmpeg…') : task.status === 'cancelled' ? 'The export was cancelled.' : 'The export failed.'}</p>
      {#if running}
        <div class="bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow={Math.round(task.progress * 100)}>
          <span style:width="{Math.round(task.progress * 100)}%"></span>
        </div>
        <p class="tiny muted">{Math.round(task.progress * 100)}%</p>
      {/if}
      {#if task.error}<div class="notice bad" role="alert"><div>{task.error}</div></div>{/if}
    </div>
  {:else}
    <div class="form">
      <label class="f"><span>File name</span><input class="input" bind:value={name} maxlength="120" placeholder="Untitled project" /></label>
      <div class="grid">
        <label class="f"><span>Resolution</span><select class="input" bind:value={height} data-testid="export-height">{#each SIZES as [h, l] (h)}<option value={h}>{l}</option>{/each}</select></label>
        <label class="f"><span>Format</span><select class="input" bind:value={format}><option value="mp4">MP4 (H.264 + AAC)</option><option value="webm">WebM (VP9 + Opus)</option></select></label>
        <label class="f"><span>Quality</span><select class="input" bind:value={quality} data-testid="export-quality"><option value="draft">Draft (fast)</option><option value="standard">Standard</option><option value="high">High</option></select></label>
        <label class="f"><span>Frame rate</span><select class="input" bind:value={fps}><option value={0}>Project ({ed.doc.canvas.fps ?? 30} fps)</option>{#each [24, 25, 30, 50, 60] as f (f)}<option value={f}>{f} fps</option>{/each}</select></label>
      </div>
      {#if format === 'mp4' && height < 1440}
        <label class="chk">
          <input type="checkbox" bind:checked={enhance2k} data-testid="export-enhance-2k" />
          <span>Enhance final render to 2K (SeedVR2 AI upscale when available)</span>
        </label>
      {/if}
      <p class="small muted">
        {ed.mainClips.length} main {ed.mainClips.length === 1 ? 'clip' : 'clips'}
        {#if ed.overlayClips.length} · {ed.overlayClips.length} overlays{/if}
        {#if ed.texts.length} · {ed.texts.length} text{/if}
        {#if ed.audioClips.length} · {ed.audioClips.length} audio{/if}
        · {ed.total.toFixed(1)} s · {out[0]} × {out[1]}.
      </p>
      {#if err}<div class="notice bad" role="alert"><div>{err}</div></div>{/if}
    </div>
  {/if}
  {#snippet footer()}
    {#if running}
      <button type="button" class="btn" onclick={cancel}><Icon name="stop" size={14} /> Cancel export</button>
    {:else if task?.status === 'completed' && task.asset}
      <a class="btn" href="/library">Open Library</a>
      <a class="btn primary" href={contentUrl(task.asset as Asset, { download: true })} download><Icon name="download" size={14} /> Download MP4</a>
    {:else}
      <button type="button" class="btn ghost" onclick={() => (open = false)}>Close</button>
      <button type="button" class="btn primary" onclick={start} disabled={!ed.mainClips.length} data-testid="export-start">{task ? 'Export again' : 'Export'}</button>
    {/if}
  {/snippet}
</Modal>

<style>
  .form { display: grid; gap: 14px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(185px, 1fr)); gap: 12px; }
  .f { display: grid; gap: 4px; } .f > span { font-size: 12.5px; color: var(--fg-muted); }
  .chk { display: flex; align-items: center; gap: 8px; font-size: 13.5px; cursor: pointer; }
  .prog { display: grid; gap: 8px; } .prog p { margin: 0; }
  .bar { height: 6px; background: var(--bg-2); border-radius: 3px; overflow: hidden; }
  .bar span { display: block; height: 100%; background: var(--accent); transition: width 0.3s var(--ease); }
  .done { display: grid; gap: 10px; }
  .res { width: 100%; max-height: 52vh; background: #000; border-radius: var(--radius-sm); }
  .done p { margin: 0; }
</style>
