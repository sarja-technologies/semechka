<script lang="ts">
  // A generated picture or video inside the conversation. Follows its job while it runs (the engine's own progress;
  // a determinate bar only when the engine reports a number), then shows the result with its details and a download.
  import { onMount } from 'svelte';
  import { get, post, ApiError } from '$lib/api';
  import { toast } from '$lib/toast.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import { openViewer } from '$lib/media/viewer.svelte';
  import { app } from '$lib/session.svelte';
  import ImageUpscale from '$lib/components/media/ImageUpscale.svelte';
  import { STAGES, howMade, stageOf, variantsOf, type Variant } from '$lib/media/resolution';

  let { job: initial, kind, onchange, onuse, large = false }: { job: any; kind: 'image' | 'video'; onchange?: (job: any) => void; onuse?: (asset: any) => void; large?: boolean } = $props();
  let job = $state<any>(null);
  $effect.pre(() => { if (!job || initial?.id !== job.id || initial?.status !== job.status) job = initial; });
  let cancelling = $state(false);
  /** Results open in the shared viewer: zoom and pan, a full player, and (for saved files) trim and crop into a new copy. */
  const view = (a: any) => openViewer({ ...a, name: a.name ?? (job?.prompt ? job.prompt.slice(0, 60) : undefined), origin: a.origin ?? 'generated' }, { siblings: (job?.assets ?? []).filter((x: any) => x.saved !== false),
    useLabel: onuse && a.saved ? 'Use as source' : undefined, onuse: onuse && a.saved ? (n: any) => onuse?.(n) : undefined });
  const active = $derived(job && (job.status === 'queued' || job.status === 'running'));

  onMount(() => {
    let stop = false, t: ReturnType<typeof setTimeout>;
    const tick = async () => {
      if (stop) return;
      if (job && (job.status === 'queued' || job.status === 'running') && !document.hidden) {
        try {
          const j = await get(`/api/media/jobs/${job.id}`);
          if (stop) return;
          const changed = j.status !== job.status;
          job = j;
          if (changed) onchange?.(j);
        } catch (e) { if (e instanceof ApiError && e.status === 404) { stop = true; return; } }
      }
      if (job && (job.status === 'queued' || job.status === 'running')) t = setTimeout(tick, 1500);
    };
    t = setTimeout(tick, 800);
    const vis = () => { if (!document.hidden && active) { clearTimeout(t); tick(); } };
    document.addEventListener('visibilitychange', vis);
    return () => { stop = true; clearTimeout(t); document.removeEventListener('visibilitychange', vis); };
  });

  async function cancel() {
    cancelling = true;
    try { job = await post(`/api/media/jobs/${job.id}/cancel`); onchange?.(job); }
    catch (e) { toast(e instanceof ApiError ? e.message : 'Could not cancel.', 'bad'); }
    finally { cancelling = false; }
  }
  const src = (a: any) => `/api/media/assets/${a.id}/content`;
  const dl = (a: any) => `/api/media/assets/${a.id}/content?download=true`;
  const dur = (s: number) => (s < 90 ? `${Math.round(s)} s` : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`);
  const mins = (t: number) => Math.max(1, Math.round((t - Date.now() / 1000) / 60));
  function details(a: any) {
    const p = { ...(job?.params ?? {}), ...(a.params ?? {}) };
    const ap = job?.applied ?? p.applied ?? {};
    const st = ap.steps ?? p.steps;
    const sp = ap.speed ?? p.speed;
    const stepStr = st ? `${st} steps${sp ? ` (${String(sp)})` : ''}` : null;
    return [a.width && a.height ? `${a.width}×${a.height}` : null, a.duration ? `${Math.round(a.duration * 10) / 10} s` : p.frames && p.fps ? `${p.frames} frames at ${p.fps} fps` : null,
      stepStr, p.guidance != null ? `guidance ${p.guidance}` : null, a.seed != null && a.seed >= 0 ? `seed ${a.seed}` : p.seed != null && p.seed >= 0 ? `seed ${p.seed}` : null].filter(Boolean).join(' · ');
  }
  // a job made with a quality choice: the file asked for, the optional 2K copy and the original, one shown at a time
  // quality variants (a 2K copy, the original beside the final file) exist only for videos; a picture is the file the model made
  const vs = $derived(variantsOf(kind === 'video' ? job?.assets : []));
  const choices = $derived(vs.tagged ? ([vs.final && { id: 'final', a: vs.final }, vs.twok && { id: 'enhanced_2k', a: vs.twok }, vs.original && vs.original !== vs.final && { id: 'original', a: vs.original }].filter(Boolean) as { id: Variant; a: any }[]) : []);
  let picked = $state<Variant>('final');
  // making a finished picture larger is its own action, offered where the person can use it (Imajutsu's upscale routes) and only for a saved picture
  const canUpscale = $derived(kind === 'image' && !!app.me?.ui?.operations?.imajutsu?.enabled);
  let upscaling = $state<string | null>(null);
  const shown = $derived(vs.tagged ? [choices.find((c) => c.id === picked)?.a ?? vs.final].filter(Boolean) : (job?.assets ?? []));
  const stage = $derived(stageOf(job));
  const enhancing = $derived(active && (stage === 'enhancing' || stage === 'interpolating' || stage === 'encoding' || stage === 'finalizing'));
  const wants = $derived(
    kind === 'video' && !!job?.params?.res &&
      (job.params.res.enhance_2k ||
        (job.params.res.output_fps && job.params.res.output_fps > 24) ||
        (job.params.res.plan?.scaling && !['exact', 'trim', 'fit'].includes(job.params.res.plan.scaling)))
  );
  const warn = $derived<string[]>(job?.params?.res?.post?.warnings ?? (job?.params?.res?.post?.error ? [job.params.res.post.error] : []));
  const chip = (id: Variant, a: any) => (id === 'final' ? (a.params?.res?.quality ?? 'Result') : id === 'enhanced_2k' ? '2K' : 'Original') + ` · ${a.width}×${a.height}`;
  /** the pictures this video was made from, as the person numbered them (reference-to-video): Image 1, Image 2 ... */
  const refs = $derived<{ image: number; asset: string }[]>(Array.isArray(job?.params?.references) ? job.params.references.filter((r: any) => r && typeof r.asset === 'string') : []);
  const refSrc = (id: string) => (id.startsWith('at_') ? `/api/chat/attachments/${id}/content` : src({ id }));
  const pct = $derived(typeof job?.progress === 'number' && job.progress > 0 ? Math.round(job.progress * 100) : null);
</script>

{#if !job}
  <div class="mcard"><p class="muted small">This {kind === 'image' ? 'picture' : 'video'} is no longer available. Its job was removed.</p></div>
{:else}
  <div class="mcard" class:large data-job={job.id} data-status={job.status}>
    {#if active}
      <div class="run" role="status" aria-live="polite">
        <div class="ph" class:video={kind === 'video'} class:slim={enhancing} style:aspect-ratio={!enhancing && job.params?.width && job.params?.height ? `${job.params.width} / ${job.params.height}` : undefined}>
          <span class="lbl">{job.status === 'queued' ? (job.queue_position ? `In the engine's queue, position ${job.queue_position}` : 'Waiting for the engine') : (job.progress_text || 'Generating')}</span>
          {#if job.status === 'running'}
            {#if pct !== null}<progress max="100" value={pct} aria-label="Progress">{pct}%</progress><span class="tiny muted">{pct}%</span>
            {:else}<span class="bar" aria-hidden="true"></span>{/if}
          {/if}
          <span class="tiny muted">{dur(job.elapsed_s ?? 0)} so far</span>
        </div>
        {#if stage && wants}
          <ol class="stages" aria-label="Stages">{#each STAGES.filter((x) => x.id !== 'complete') as x (x.id)}<li class:on={x.id === stage} aria-current={x.id === stage ? 'step' : undefined}>{x.label}</li>{/each}</ol>
        {/if}
        {#if enhancing}<p class="tiny muted">The original is ready below; the higher resolution is on its way.</p>{/if}
        <button class="btn sm" onclick={cancel} disabled={cancelling}><Icon name="stop" size={14} /> {cancelling ? 'Cancelling…' : (enhancing ? 'Stop enhancing' : 'Cancel')}</button>
      </div>
    {:else if job.status === 'failed'}
      <div class="notice bad" role="alert"><div><strong>The {kind === 'image' ? 'picture' : 'video'} could not be generated.</strong> {job.error || 'The engine reported a failure without a reason.'}</div></div>
    {:else if job.status === 'cancelled'}
      <p class="muted small">Cancelled before it finished.</p>
    {:else if !job.assets?.length}
      <p class="muted small">The engine finished without returning a file.</p>
    {/if}
    {#if choices.length > 1}
      <div class="vs" role="radiogroup" aria-label="Which file">
        {#each choices as c (c.id)}<button type="button" role="radio" aria-checked={picked === c.id} class:on={picked === c.id} onclick={() => (picked = c.id)}>{chip(c.id, c.a)}</button>{/each}
      </div>
    {/if}
    {#if refs.length}
      <ul class="refs" aria-label="Reference pictures used" data-testid="job-refs">
        {#each refs as r (r.image)}
          <li><button type="button" class="rth" onclick={() => openViewer({ id: r.asset, kind: 'image', mime: 'image/png', name: `Image ${r.image}`, origin: 'upload', url: refSrc(r.asset) } as any)} title={`Image ${r.image}`} aria-label={`Image ${r.image}: open`}>
            <img src={refSrc(r.asset)} alt="" loading="lazy" /><span>Image {r.image}</span></button></li>
        {/each}
      </ul>
    {/if}
    {#if warn.length && !active}<p class="tiny warnline" role="status">{warn[0]}{job.params?.res?.post?.state === 'failed' ? ' The original is kept.' : ''}</p>{/if}
    {#each shown as a (a.id)}
      <figure class="res">
        {#if a.kind === 'image' || a.mime?.startsWith('image/')}
          <button class="zoom" onclick={() => view(a)} aria-label="Open the picture larger">
            <img src={src(a)} alt={`Generated from: ${job.prompt}`} loading="lazy" width={a.width} height={a.height} />
          </button>
        {:else}
          <!-- svelte-ignore a11y_media_has_caption -->
          <div class="vbox"><video src={src(a)} controls preload="metadata" width={a.width} height={a.height} playsinline></video>
            <button class="exp" type="button" onclick={() => view(a)} aria-label="Open the video larger" title="Open larger"><Icon name="expand" size={14} /></button></div>
        {/if}
        <figcaption>
          <span class="tiny muted">{[job.model, details(a)].filter(Boolean).join(' · ')}</span>
          {#if vs.tagged && howMade(a)}<span class="tiny muted how" data-testid="how-made">{howMade(a)}</span>{/if}
          <span class="acts">
            <a class="btn ghost sm" href={dl(a)} download><Icon name="download" size={14} /> Download</a>
            {#if onuse && a.saved}<button class="btn ghost sm" onclick={() => onuse?.(a)}><Icon name="edit" size={14} /> Use as source</button>{/if}
            {#if canUpscale && a.saved && a.width && a.height}<button class="btn ghost sm" aria-expanded={upscaling === a.id} onclick={() => (upscaling = upscaling === a.id ? null : a.id)} data-testid="image-upscale-open"><Icon name="zoomin" size={14} /> Upscale</button>{/if}
          </span>
          {#if !a.saved && a.expires_at}<span class="tiny muted">Not saved: available for about {mins(a.expires_at)} more minute{mins(a.expires_at) === 1 ? '' : 's'}. Download it to keep it.</span>{/if}
        </figcaption>
      </figure>
      {#if upscaling === a.id}<ImageUpscale asset={a} onclose={() => (upscaling = null)} />{/if}
    {/each}
  </div>
{/if}


<style>
  .mcard { display: grid; gap: 8px; max-width: min(100%, 560px); }
  .refs { list-style: none; margin: 0; padding: 0; display: flex; flex-wrap: wrap; gap: 6px; }
  .rth { all: unset; box-sizing: border-box; cursor: zoom-in; display: grid; gap: 2px; width: 56px; font-size: 11px; color: var(--fg-muted); text-align: center; }
  .rth img { width: 56px; height: 56px; object-fit: cover; border-radius: 8px; border: 1px solid var(--border); } .rth:hover img { border-color: var(--border-strong); } .rth:focus-visible { outline: 2px solid var(--m-ring); outline-offset: 2px; }
  .run { display: grid; gap: 8px; justify-items: start; }
  .ph { width: min(100%, 420px); aspect-ratio: 1; max-height: 320px; border: 1px dashed var(--border-strong); border-radius: var(--radius); background: var(--bg-2);
    display: grid; place-content: center; justify-items: center; gap: 8px; padding: 16px; text-align: center; }
  .ph.video { aspect-ratio: 16 / 9; }
  /* the original is already below: while the higher resolution is made, the status is a short strip, not a second empty picture */
  .mcard .ph.slim { aspect-ratio: auto; width: 100%; min-height: 0; max-height: none; padding: 12px 16px; }
  .lbl { font-size: 13px; font-weight: 500; }
  progress { width: 180px; accent-color: var(--accent); }
  /* indeterminate: a solid segment travelling along a track (the engine gave no number to show) */
  .bar { position: relative; width: 160px; height: 3px; border-radius: 2px; background: var(--border); overflow: hidden; }
  .bar::after { content: ''; position: absolute; inset: 0 auto 0 0; width: 35%; background: var(--accent); border-radius: 2px; }
  @media (prefers-reduced-motion: no-preference) { .bar::after { animation: slide 1.3s ease-in-out infinite; } @keyframes slide { from { transform: translateX(-100%); } to { transform: translateX(290%); } } }
  .res { margin: 0; display: grid; gap: 4px; }
  .zoom { all: unset; cursor: zoom-in; display: block; border-radius: var(--radius); overflow: hidden; border: 1px solid var(--border); }
  .zoom:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .res img, .res video { display: block; width: 100%; height: auto; max-height: 520px; object-fit: contain; background: var(--bg-2); }
  .res video { border-radius: var(--radius); border: 1px solid var(--border); }
  figcaption { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 8px; }
  .acts { display: inline-flex; gap: 2px; margin-left: auto; }
  .vbox { position: relative; } .exp { all: unset; position: absolute; right: 8px; top: 8px; width: 26px; height: 26px; display: grid; place-items: center; border-radius: 7px; background: rgba(14, 15, 16, 0.7); color: #fff; cursor: pointer; opacity: 0; transition: opacity var(--fast) var(--ease); }
  .vbox:hover .exp, .exp:focus-visible { opacity: 1; } .exp:focus-visible { outline: 2px solid var(--accent); }
  /* the Images and Videos screens show the result large: it is what the person came for */
  .stages { list-style: none; display: flex; flex-wrap: wrap; gap: 4px 14px; margin: 0; padding: 0; font-size: 13px; color: var(--fg-muted); }
  .stages li.on { color: var(--fg); font-weight: 600; }
  .vs { display: inline-flex; flex-wrap: wrap; gap: 4px; padding: 3px; border: 1px solid var(--border); border-radius: var(--radius); width: fit-content; max-width: 100%; }
  .vs button { all: unset; cursor: pointer; padding: 4px 10px; border-radius: calc(var(--radius) - 3px); font-size: 13px; }
  .vs button.on { background: var(--bg-2); font-weight: 600; } .vs button:focus-visible { outline: 2px solid var(--accent); }
  .warnline { margin: 0; color: var(--danger); } .how { flex-basis: 100%; }
  .mcard.large { max-width: none; }
  .large .ph { width: 100%; max-height: 60vh; min-height: 220px; }
  .large .res img, .large .res video { max-height: min(72vh, 900px); }
  .large .res img { margin-inline: auto; width: auto; max-width: 100%; }
  .large .res video { width: 100%; }
  .large .zoom { justify-self: center; max-width: 100%; }
</style>
