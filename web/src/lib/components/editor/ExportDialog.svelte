<script lang="ts">
  // Export: choose size, format and quality, render on the server with ffmpeg, then play or download the finished file (it is also kept in the Library).
  import { onDestroy } from 'svelte';
  import Modal from '$lib/components/Modal.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import { api, get, post } from '$lib/api';
  import { errText } from '$lib/chat/thread.svelte';
  import { contentUrl, fmtSize, type Asset } from '$lib/media/assets';
  import type { Editor } from '$lib/editor/store.svelte';
  import { canvasRatio } from '$lib/editor/geometry';

  let { ed, open = $bindable(false) }: { ed: Editor; open: boolean } = $props();
  let height = $state(720), format = $state<'mp4' | 'webm'>('mp4'), quality = $state<'draft' | 'standard' | 'high'>('standard'), fps = $state(0), name = $state('');
  let task = $state<{ id: string; status: string; progress: number; error: string | null; asset: Asset | null } | null>(null), err = $state(''), poll: ReturnType<typeof setInterval> | null = null;
  const running = $derived(task?.status === 'running');
  const ratio = $derived(canvasRatio(ed.doc, ed.dim));
  const out = $derived.by(() => { const e = (n: number) => { const r = Math.round(n); return r - (r % 2); }; return ratio >= 1 ? [e(height * ratio), e(height)] : [e(height), e(height / ratio)]; });
  const SIZES: [number, string][] = [[360, '360p'], [480, '480p'], [720, '720p (HD)'], [1080, '1080p (Full HD)'], [1440, '1440p'], [2160, '2160p (4K)']];
  $effect(() => { if (open && !name && ed.project) name = ed.project.title; });
  $effect(() => { if (!open && !running) { task = null; err = ''; } });

  async function start() {
    err = ''; task = null;
    if (!(await ed.save()) && ed.saveState !== 'saved') { err = 'The project could not be saved first. ' + (ed.saveError || ''); return; }
    try {
      const t = await post(`/api/editor/projects/${ed.project!.id}/export`, { height, format, quality, fps: fps || null, name: name.trim() || null });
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
  async function cancel() { if (task) { try { task = await post(`/api/media/edits/${task.id}/cancel`, {}); } catch (e) { err = errText(e); } } }
  onDestroy(() => { if (poll) clearInterval(poll); });
</script>

<Modal bind:open title="Export video" wide>
  {#if task?.status === 'completed' && task.asset}
    <div class="done" data-testid="export-done">
      <!-- svelte-ignore a11y_media_has_caption -->
      <video class="res" controls preload="metadata" src={contentUrl(task.asset as Asset)}></video>
      <p class="small"><strong>{task.asset.name}</strong> · {task.asset.width} × {task.asset.height} · {fmtSize(task.asset.size)}. It is also in your Library.</p>
    </div>
  {:else if task && (running || task.status === 'failed' || task.status === 'cancelled')}
    <div class="prog" role="status" aria-live="polite">
      <p>{running ? 'Rendering your video…' : task.status === 'cancelled' ? 'The export was cancelled.' : 'The export failed.'}</p>
      {#if running}<div class="bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow={Math.round(task.progress * 100)}><span style:width="{Math.round(task.progress * 100)}%"></span></div><p class="tiny muted">{Math.round(task.progress * 100)}%</p>{/if}
      {#if task.error}<div class="notice bad" role="alert"><div>{task.error}</div></div>{/if}
    </div>
  {:else}
    <div class="form">
      <label class="f"><span>File name</span><input class="input" bind:value={name} maxlength="120" placeholder="Untitled project" /></label>
      <div class="grid">
        <label class="f"><span>Size</span><select class="input" bind:value={height}>{#each SIZES as [h, l] (h)}<option value={h}>{l}</option>{/each}</select></label>
        <label class="f"><span>Format</span><select class="input" bind:value={format}><option value="mp4">MP4 (plays everywhere)</option><option value="webm">WebM (VP9, slower to make)</option></select></label>
        <label class="f"><span>Quality</span><select class="input" bind:value={quality}><option value="draft">Draft (small file, quick)</option><option value="standard">Standard</option><option value="high">High (larger file)</option></select></label>
        <label class="f"><span>Frame rate</span><select class="input" bind:value={fps}><option value={0}>As in the project</option>{#each [24, 25, 30, 50, 60] as f (f)}<option value={f}>{f} fps</option>{/each}</select></label>
      </div>
      <p class="small muted">{ed.clips.length} {ed.clips.length === 1 ? 'clip' : 'clips'}, {ed.total.toFixed(1)} s. The picture will be {out[0]} × {out[1]}.</p>
      {#if err}<div class="notice bad" role="alert"><div>{err}</div></div>{/if}
    </div>
  {/if}
  {#snippet footer()}
    {#if running}<button type="button" class="btn" onclick={cancel}><Icon name="stop" size={14} /> Cancel export</button>
    {:else if task?.status === 'completed' && task.asset}
      <a class="btn" href="/library">Open Library</a>
      <a class="btn primary" href={contentUrl(task.asset as Asset, { download: true })} download><Icon name="download" size={14} /> Download</a>
    {:else}
      <button type="button" class="btn ghost" onclick={() => (open = false)}>Close</button>
      <button type="button" class="btn primary" onclick={start} disabled={!ed.clips.length} data-testid="export-start">{task ? 'Export again' : 'Export'}</button>
    {/if}
  {/snippet}
</Modal>

<style>
  .form { display: grid; gap: 14px; } .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 12px; }
  .f { display: grid; gap: 4px; } .f > span { font-size: 12.5px; color: var(--fg-muted); }
  .prog { display: grid; gap: 8px; } .prog p { margin: 0; }
  .bar { height: 6px; background: var(--bg-2); border-radius: 3px; overflow: hidden; } .bar span { display: block; height: 100%; background: var(--accent); transition: width 0.3s var(--ease); }
  .done { display: grid; gap: 10px; } .res { width: 100%; max-height: 52vh; background: #000; border-radius: var(--radius-sm); } .done p { margin: 0; }
  @media (prefers-reduced-motion: reduce) { .bar span { transition: none; } }
</style>
