<script lang="ts">
  // Make a finished picture larger: a separate action the person starts on a result, never part of making it. The picture the model made is not touched;
  // the larger one is saved next to it as a new picture and says how it was made (scaled, or drawn by an AI upscaler). Nothing here runs unless the button is pressed.
  import { onMount } from 'svelte';
  import { toast } from '$lib/toast.svelte';
  import { errText } from '$lib/chat/thread.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import { openViewer } from '$lib/media/viewer.svelte';
  import { followTask, upscale, upscaleEngines, type UpscaleEngine, type UpscaleEngineId } from '$lib/imajutsu/api';
  import type { Asset } from '$lib/media/assets';

  let { asset, onclose }: { asset: { id: string; width?: number | null; height?: number | null; name?: string }; onclose?: () => void } = $props();
  let engines = $state<UpscaleEngine[]>([]), loadErr = $state(''), engine = $state<UpscaleEngineId>('lanczos'), factor = $state(2), sharpen = $state(false);
  let busy = $state(false), progress = $state(0), err = $state(''), made = $state<Asset | null>(null), stopped = false;
  onMount(() => { upscaleEngines().then((r) => (engines = r.engines)).catch((e) => (loadErr = errText(e))); return () => { stopped = true; }; });

  const w0 = $derived(asset.width ?? 0), h0 = $derived(asset.height ?? 0);
  const eng = $derived(engines.find((e) => e.id === engine));
  const size = (k: number) => ({ w: Math.round(w0 * k), h: Math.round(h0 * k) });
  const factors = [2, 3, 4];
  /** Why this size cannot be made with the chosen method, or ''. */
  const tooBig = (k: number) => {
    const z = size(k);
    if (!eng) return '';
    if (z.w * z.h > eng.max_pixels || Math.max(z.w, z.h) > eng.max_edge) return `More than ${eng.label.split('·')[0].trim()} can make.`;
    if (eng.max_scale && k > eng.max_scale) return `This method enlarges at most ${eng.max_scale}×.`;
    if (eng.max_source_pixels && w0 * h0 > eng.max_source_pixels) return 'This picture is too large for this method to start from.';
    return '';
  };
  const blocked = $derived(!w0 || !h0 || !eng || !eng.ready ? (eng && !eng.ready ? eng.reason ?? 'Not available right now.' : '') : tooBig(factor));

  async function run() {
    if (busy || blocked || !eng?.ready) return;
    busy = true; err = ''; progress = 0; made = null;
    try {
      const z = size(factor);
      const t = await upscale(asset.id, z.w, z.h, engine, engine === 'lanczos' ? sharpen : false);
      made = await followTask(t.task, (p) => (progress = p), () => stopped);
      toast('The larger picture is saved in your Library.', 'ok');
    } catch (e) { err = e instanceof Error ? e.message : errText(e); } finally { busy = false; }
  }
</script>

<div class="up" data-testid="image-upscale" role="group" aria-label="Make this picture larger">
  <div class="top"><strong>Make it larger</strong><button type="button" class="btn ghost sm" onclick={() => onclose?.()} aria-label="Close"><Icon name="x" size={14} /></button></div>
  <p class="tiny muted">This makes a new, larger copy. The picture the model made stays exactly as it is.</p>
  {#if loadErr}<p class="err small" role="alert">{loadErr}</p>
  {:else if !engines.length}<p class="muted small" role="status">Checking what is available…</p>
  {:else}
    <div class="row" role="radiogroup" aria-label="Method">
      {#each engines as e (e.id)}
        <button type="button" role="radio" aria-checked={engine === e.id} class="opt" class:on={engine === e.id} disabled={busy || !e.ready} title={e.ready ? (e.note ?? '') : (e.reason ?? 'Not available')} onclick={() => (engine = e.id)}>
          {e.ai ? e.label : 'Plain scaling'}<span class="tiny muted">{e.ai ? 'AI draws new detail' : 'no new detail'}</span>
        </button>
      {/each}
    </div>
    <div class="row" role="radiogroup" aria-label="How much larger">
      {#each factors as k (k)}
        {@const why = tooBig(k)}
        <button type="button" role="radio" aria-checked={factor === k} class="opt" class:on={factor === k} disabled={busy || !!why} title={why} onclick={() => (factor = k)}>{k}×<span class="tiny muted">{size(k).w} × {size(k).h}</span></button>
      {/each}
    </div>
    {#if engine === 'lanczos'}<label class="chk"><input type="checkbox" bind:checked={sharpen} disabled={busy} /> Sharpen lightly after scaling</label>{/if}
    {#if blocked && !busy}<p class="tiny err" role="status">{blocked}</p>{/if}
    <div class="go">
      <button type="button" class="btn primary" onclick={run} disabled={busy || !!blocked} data-testid="image-upscale-go">{busy ? `Working… ${Math.round(progress * 100)}%` : 'Make larger copy'}</button>
    </div>
  {/if}
  {#if err}<p class="err small" role="alert">{err}</p>{/if}
  {#if made}
    <div class="made" data-testid="image-upscale-result">
      <button type="button" class="thumb" onclick={() => openViewer(made!, {})} aria-label="Open the larger picture"><img src={`/api/media/assets/${made.id}/content`} alt="Larger copy" width={made.width ?? undefined} height={made.height ?? undefined} /></button>
      <span class="tiny muted">{made.width} × {made.height}</span>
      <a class="btn ghost sm" href={`/api/media/assets/${made.id}/content?download=true`} download><Icon name="download" size={14} /> Download</a>
    </div>
  {/if}
</div>

<style>
  .up { display: grid; gap: 10px; padding: 12px 14px; border: 1px solid var(--border); border-radius: var(--radius); background: var(--card-bg, var(--bg)); }
  .top { display: flex; align-items: center; justify-content: space-between; }
  .row { display: flex; flex-wrap: wrap; gap: 6px; }
  .opt { all: unset; box-sizing: border-box; cursor: pointer; display: grid; gap: 1px; padding: 6px 12px; min-height: 44px; border: 1px solid var(--border); border-radius: var(--radius); font-size: 13px; }
  .opt:hover:not(:disabled) { background: var(--hover); }
  .opt.on { border-color: var(--border-strong); background: var(--bg-2); font-weight: 600; }
  .opt:disabled { opacity: 0.5; cursor: not-allowed; }
  .opt:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .chk { display: flex; align-items: center; gap: 8px; font-size: 13px; cursor: pointer; width: fit-content; }
  .go { display: flex; }
  .made { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .thumb { all: unset; cursor: zoom-in; display: block; border: 1px solid var(--border); border-radius: var(--radius-sm); overflow: hidden; }
  .thumb img { display: block; max-width: 160px; max-height: 120px; object-fit: contain; background: var(--bg-2); }
  .thumb:focus-visible { outline: 2px solid var(--accent); }
  @media (pointer: coarse), (max-width: 560px) { .chk { min-height: 44px; } .chk input { width: 18px; height: 18px; } .go :global(.btn) { min-height: 44px; } .top :global(.btn) { min-width: 44px; min-height: 44px; } }
</style>
