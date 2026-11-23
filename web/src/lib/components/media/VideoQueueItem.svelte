<script lang="ts">
  // One item in the shared Video Generation Queue: shows status, settings summary, live progress,
  // reorder/cancel/retry/reuse controls, and an independent inline video player once completed.
  import Icon from '$lib/components/Icon.svelte';
  import { openViewer } from '$lib/media/viewer.svelte';
  import { howMade, variantsOf, type Variant } from '$lib/media/resolution';
  import type { QueueJob } from '$lib/media/queue.svelte';

  let {
    job,
    index = 0,
    totalPending = 0,
    busy = false,
    oncancel,
    onretry,
    onmove,
    onreuse,
    onremove,
    ondragstart,
    ondragover,
    ondrop
  }: {
    job: QueueJob;
    index?: number;
    totalPending?: number;
    busy?: boolean;
    oncancel?: (id: string) => void;
    onretry?: (id: string) => void;
    onmove?: (id: string, delta: -1 | 1) => void;
    onreuse?: (job: QueueJob) => void;
    onremove?: (id: string) => void;
    ondragstart?: (e: DragEvent, id: string) => void;
    ondragover?: (e: DragEvent, id: string) => void;
    ondrop?: (e: DragEvent, id: string) => void;
  } = $props();

  const statusLabel: Record<string, string> = {
    pending: 'Pending',
    generating: 'Generating',
    enhancing: 'Enhancing',
    interpolating: 'Interpolating',
    completed: 'Completed',
    failed: 'Failed',
    cancelled: 'Cancelled'
  };

  const dstatus = $derived(job.display_status ?? (job.status === 'queued' ? 'pending' : job.status === 'running' ? 'generating' : job.status));
  const isActive = $derived(dstatus === 'generating' || dstatus === 'enhancing' || dstatus === 'interpolating');
  const isPending = $derived(dstatus === 'pending' && !job.dispatched);
  const pct = $derived(typeof job.progress === 'number' && job.progress > 0 ? Math.min(100, Math.round(job.progress * 100)) : null);

  const src = (a: any) => `/api/media/assets/${a.id}/content`;
  const dl = (a: any) => `/api/media/assets/${a.id}/content?download=true`;
  const durFmt = (s: number) => (s < 90 ? `${Math.round(s)} s` : `${Math.floor(s / 60)}m ${Math.round(s % 60)}s`);

  const vs = $derived(variantsOf(job.assets));
  const choices = $derived(
    vs.tagged
      ? ([
          vs.final && { id: 'final', a: vs.final },
          vs.twok && { id: 'enhanced_2k', a: vs.twok },
          vs.original && vs.original !== vs.final && { id: 'original', a: vs.original }
        ].filter(Boolean) as { id: Variant; a: any }[])
      : []
  );
  let picked = $state<Variant>('final');
  const activeAsset = $derived(vs.tagged ? (choices.find((c) => c.id === picked)?.a ?? vs.final ?? job.assets?.[0]) : job.assets?.[0]);
  const chipLabel = (id: Variant, a: any) => (id === 'final' ? (a.params?.res?.quality ?? 'Result') : id === 'enhanced_2k' ? '2K' : 'Original') + (a.width && a.height ? ` · ${a.width}×${a.height}` : '');

  const pills = $derived.by(() => {
    const p = job.params ?? {};
    const ap = job.applied ?? p.applied ?? {};
    const out: string[] = [];
    if (job.model) out.push(job.model);
    const secs = p.seconds ?? (p.frames && p.fps ? Math.round((p.frames / p.fps) * 10) / 10 : null) ?? activeAsset?.duration;
    if (secs) out.push(`${Math.round(Number(secs) * 10) / 10}s`);
    const ofps = p.output_fps ?? p.res?.output_fps ?? p.fps;
    if (ofps) out.push(`${Math.round(Number(ofps))} FPS${p.res?.post?.fps_method === 'rife_v4.26' ? ' (RIFE)' : ''}`);
    const res = p.res;
    if (res?.quality && res?.aspect) {
      out.push(`${res.quality} · ${res.aspect}`);
    } else if (p.width && p.height) {
      out.push(`${p.width}×${p.height}`);
    }
    if (p.h3_route?.label && p.h3_route.mode !== 't2v') out.push(p.h3_route.label);
    if (p.prompt_overrides?.applied && Object.keys(p.prompt_overrides.applied).length) {
      out.push('Prompt override');
    }
    const st = ap.steps ?? p.steps;
    const sp = ap.speed ?? p.speed;
    if (st) out.push(`${st} steps${sp ? ` (${String(sp)})` : ''}`);
    else if (sp) out.push(String(sp));
    if (p.guidance != null) out.push(`CFG ${p.guidance}`);
    const seed = activeAsset?.seed ?? p.seed;
    if (seed != null && seed >= 0) out.push(`seed ${seed}`);
    return out;
  });

  const warn = $derived<string[]>(job.params?.res?.post?.warnings ?? (job.params?.res?.post?.error ? [job.params.res.post.error] : []));
  const view = (a: any) => openViewer({ ...a, name: a.name ?? (job.prompt ? job.prompt.slice(0, 60) : 'Video'), origin: 'generated' }, { siblings: (job.assets ?? []).filter((x: any) => x.saved !== false) });
</script>

<article
  class="qi"
  class:active={isActive}
  class:pending={isPending}
  class:failed={dstatus === 'failed'}
  class:cancelled={dstatus === 'cancelled'}
  draggable={isPending && job.can_reorder && totalPending > 1}
  data-testid="queue-item"
  data-job-id={job.id}
  data-display-status={dstatus}
  ondragstart={(e) => isPending && ondragstart?.(e, job.id)}
  ondragover={(e) => isPending && ondragover?.(e, job.id)}
  ondrop={(e) => isPending && ondrop?.(e, job.id)}
>
  <header class="qi-head">
    <div class="qi-status">
      <span class="st-pill" data-state={dstatus} data-testid="queue-status">
        {#if isPending && job.queue_position}#{job.queue_position} · {/if}{statusLabel[dstatus] ?? dstatus}
      </span>
      {#if job.origin_client && job.origin_client !== 'Semechka UI'}
        <span class="tiny client-badge" data-testid="queue-client">{job.origin_client}</span>
      {/if}
      {#if job.retry_of}<span class="tiny muted">Retry</span>{/if}
      {#if dstatus === 'completed' && job.save && job.assets?.length}
        <span class="tiny lib-badge" data-testid="saved-to-library">Saved to Library</span>
      {/if}
    </div>
    <div class="qi-acts">
      {#if isPending && job.can_reorder && totalPending > 1}
        <button type="button" class="btn ghost sm" disabled={busy || index === 0} onclick={() => onmove?.(job.id, -1)} aria-label="Move up in queue" title="Move up" data-testid="queue-move-up">↑</button>
        <button type="button" class="btn ghost sm" disabled={busy || index >= totalPending - 1} onclick={() => onmove?.(job.id, 1)} aria-label="Move down in queue" title="Move down" data-testid="queue-move-down">↓</button>
      {/if}
      {#if onreuse && job.prompt}
        <button type="button" class="btn ghost sm" onclick={() => onreuse?.(job)} title="Copy prompt & settings into form" data-testid="queue-reuse">Reuse</button>
      {/if}
      {#if job.can_cancel}
        <button type="button" class="btn sm" disabled={busy} onclick={() => oncancel?.(job.id)} data-testid="queue-cancel">
          <Icon name="stop" size={13} /> {dstatus === 'enhancing' ? 'Stop enhancing' : 'Cancel'}
        </button>
      {/if}
      {#if job.can_retry}
        <button type="button" class="btn sm" disabled={busy} onclick={() => onretry?.(job.id)} data-testid="queue-retry">
          Retry
        </button>
      {/if}
      {#if !job.can_cancel && onremove}
        <button type="button" class="btn ghost sm" disabled={busy} onclick={() => onremove?.(job.id)} aria-label="Remove from queue" title="Remove" data-testid="queue-remove">
          <Icon name="x" size={13} />
        </button>
      {/if}
    </div>
  </header>

  <p class="qi-prompt" data-testid="queue-prompt">{job.prompt || '(No-save prompt not stored)'}</p>

  {#if pills.length}
    <div class="qi-pills" data-testid="queue-meta">
      {#each pills as pill (pill)}<span class="pill">{pill}</span>{/each}
    </div>
  {/if}

  {#if isActive}
    <div class="qi-prog" role="status" aria-live="polite" data-testid="queue-progress">
      <div class="prog-row">
        <span class="small">{job.progress_text || (dstatus === 'enhancing' ? 'Enhancing resolution…' : 'Generating…')}</span>
        <span class="tiny muted">{pct !== null ? `${pct}% · ` : ''}{durFmt(job.elapsed_s ?? 0)}</span>
      </div>
      {#if pct !== null}
        <progress max="100" value={pct} aria-label="Generation progress">{pct}%</progress>
      {:else}
        <span class="indet" aria-hidden="true"></span>
      {/if}
      {#if dstatus === 'enhancing' && job.assets?.length}
        <p class="tiny muted">Base video is ready below; enhanced copy is being rendered.</p>
      {/if}
    </div>
  {:else if isPending && job.progress_text && job.progress_text !== 'Pending in queue'}
    <p class="tiny muted qi-wait">{job.progress_text}</p>
  {:else if dstatus === 'failed'}
    <p class="tiny err-txt" role="alert" data-testid="queue-error">{job.error || 'Generation failed.'}</p>
  {:else if dstatus === 'cancelled'}
    <p class="tiny muted">Cancelled before completion.</p>
  {/if}

  {#if warn.length && !isActive}
    <p class="tiny err-txt">{warn[0]}</p>
  {/if}

  {#if activeAsset && (dstatus === 'completed' || dstatus === 'enhancing')}
    <div class="qi-media" data-testid="queue-player">
      {#if choices.length > 1}
        <div class="variants" role="radiogroup" aria-label="Video variant">
          {#each choices as c (c.id)}
            <button type="button" role="radio" aria-checked={picked === c.id} class:on={picked === c.id} onclick={() => (picked = c.id)}>{chipLabel(c.id, c.a)}</button>
          {/each}
        </div>
      {/if}
      <div class="vbox">
        <!-- svelte-ignore a11y_media_has_caption -->
        <video src={src(activeAsset)} controls preload="metadata" playsinline width={activeAsset.width} height={activeAsset.height}></video>
      </div>
      <div class="qi-foot">
        <span class="tiny muted">
          {[
            activeAsset.width && activeAsset.height ? `${activeAsset.width}×${activeAsset.height}` : null,
            activeAsset.duration ? `${Math.round(activeAsset.duration * 10) / 10} s` : null,
            (job.applied?.steps ?? job.params?.steps) ? `${job.applied?.steps ?? job.params?.steps} steps` : null,
            vs.tagged && howMade(activeAsset) ? howMade(activeAsset) : null
          ].filter(Boolean).join(' · ')}
        </span>
        <span class="qi-f-acts">
          <button type="button" class="btn ghost sm" onclick={() => view(activeAsset)}><Icon name="expand" size={13} /> Expand</button>
          <a class="btn ghost sm" href={dl(activeAsset)} download><Icon name="download" size={13} /> Download</a>
        </span>
      </div>
    </div>
  {/if}
</article>

<style>
  .qi { display: grid; gap: 8px; padding: 12px 14px; border: 1px solid var(--border); border-radius: var(--radius); background: var(--card-bg, var(--bg)); }
  .qi.active { border-color: var(--accent); box-shadow: 0 0 0 1px color-mix(in srgb, var(--accent) 25%, transparent); }
  .qi.pending { cursor: grab; }
  .qi.pending:active { cursor: grabbing; }
  .qi.failed { border-color: color-mix(in srgb, var(--danger) 45%, var(--border)); }
  .qi-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
  .qi-status { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .qi-acts { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; }
  .st-pill { font-size: 11.5px; font-weight: 600; padding: 2px 8px; border-radius: 999px; background: var(--bg-2); color: var(--fg); }
  .st-pill[data-state='generating'], .st-pill[data-state='enhancing'] { background: color-mix(in srgb, var(--accent) 18%, transparent); color: var(--accent); }
  .st-pill[data-state='completed'] { background: color-mix(in srgb, #2e9e5b 18%, transparent); color: #2e9e5b; }
  .st-pill[data-state='failed'] { background: color-mix(in srgb, var(--danger) 18%, transparent); color: var(--danger); }
  .st-pill[data-state='cancelled'] { opacity: 0.7; }
  .lib-badge { color: var(--fg-muted); }
  .client-badge { padding: 1px 7px; border-radius: 999px; background: var(--bg-2); border: 1px solid var(--border-strong); color: var(--fg); font-weight: 600; }
  .qi-prompt { margin: 0; font-size: 14px; line-height: 1.4; word-break: break-word; }
  .qi-pills { display: flex; flex-wrap: wrap; gap: 5px; }
  .pill { font-size: 11.5px; padding: 2px 7px; border-radius: 6px; background: var(--bg-2); color: var(--fg-muted); border: 1px solid var(--border); }
  .qi-prog { display: grid; gap: 5px; }
  .prog-row { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; }
  progress { width: 100%; height: 6px; accent-color: var(--accent); }
  .indet { position: relative; display: block; width: 100%; height: 4px; border-radius: 2px; background: var(--border); overflow: hidden; }
  .indet::after { content: ''; position: absolute; inset: 0 auto 0 0; width: 35%; background: var(--accent); border-radius: 2px; animation: slide 1.3s ease-in-out infinite; }
  @keyframes slide { from { transform: translateX(-100%); } to { transform: translateX(290%); } }
  .qi-wait { margin: 0; }
  .err-txt { margin: 0; color: var(--danger); }
  .qi-media { display: grid; gap: 6px; }
  .variants { display: inline-flex; flex-wrap: wrap; gap: 4px; padding: 2px; border: 1px solid var(--border); border-radius: var(--radius-sm); width: fit-content; }
  .variants button { all: unset; cursor: pointer; padding: 3px 8px; border-radius: 5px; font-size: 12px; color: var(--fg-muted); }
  .variants button.on { background: var(--bg-2); color: var(--fg); font-weight: 600; }
  .vbox video { display: block; width: 100%; max-height: 360px; border-radius: var(--radius-sm); border: 1px solid var(--border); background: #000; }
  .qi-foot { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 6px; }
  .qi-f-acts { display: inline-flex; gap: 4px; }
</style>
