<script lang="ts">
  // The job being looked at. Not finished: its real progress, the stage the service reports, and, when the Spark has no memory for it, the reason the service gives
  // (waiting is shown as waiting, not as an error). Failed: the readable error and the service's log. Finished: the model in the viewer with the server's statistics,
  // where it came from, and every file that can be downloaded.
  import { onMount } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import Viewer3D from './Viewer3D.svelte';
  import MeshStats from './MeshStats.svelte';
  import AnalysisView from './AnalysisView.svelte';
  import { ACTIVE, type Job, type Mesh } from '$lib/studio3d/types';
  import { fileUrl, jobLog } from '$lib/studio3d/api';
  import { errText } from '$lib/chat/thread.svelte';
  import type { Studio3D } from '$lib/studio3d/store.svelte';

  let { job, store, error = '' }: { job: Job; store: Studio3D; error?: string } = $props();
  let now = $state(Date.now());
  let log = $state<string[] | null>(null), logErr = $state(''), busy = $state(false), actionErr = $state('');
  onMount(() => { const t = setInterval(() => (now = Date.now()), 1000); return () => clearInterval(t); });
  $effect(() => { void job.id; log = null; logErr = ''; actionErr = ''; });

  const meshes = $derived<Mesh[]>(job.result?.meshes ?? []);
  const mesh = $derived(meshes.find((m) => m.valid) ?? meshes[0] ?? null);
  const files = $derived((job.result?.files ?? []).filter((f) => /\.(glb|obj|mtl|ply|stl|fbx)$/i.test(f.path)));
  const viewPath = $derived.by(() => {
    if (job.view_file) return job.view_file;
    const ok = meshes.filter((m) => m.valid !== false && /\.(glb|obj|ply|stl)$/i.test(m.path));
    return (ok.find((m) => /\.glb$/i.test(m.path)) ?? ok[0])?.path ?? null;
  });
  const hasObj = $derived(files.some((f) => /\.obj$/i.test(f.path)));
  const glbPath = $derived(files.find((f) => /\.glb$/i.test(f.path))?.path ?? null);
  const analysis = $derived(job.result?.analysis ?? null);
  const MESH_OPS = ['trellis2', 'hunyuan21', 'hunyuan2mv', 'refine', 'uv', 'scale', 'export'];
  const waiting = $derived(job.status === 'queued' && !!job.wait_reason);
  const elapsed = $derived(Math.max(0, Math.round((now - job.created_at * 1000) / 1000)));
  const dur = (s: number) => (s >= 3600 ? `${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min` : s >= 90 ? `${Math.round(s / 60)} min` : `${Math.round(s)} s`);
  const when = (t: number) => new Date(t * 1000).toLocaleString(undefined, { day: 'numeric', month: 'short', hour: 'numeric', minute: '2-digit' });
  const size = (b?: number) => (b == null ? '' : b >= 1048576 ? `${(b / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1024))} KB`);
  const pct = $derived(Math.round(Math.min(1, Math.max(0, job.progress)) * 100));
  const stageOf = (s: string) => ({ done: 'Done', running: 'Running', pending: '' }[s] ?? s);

  async function showLog() { try { log = (await jobLog(job.id)).lines; logErr = ''; } catch (e) { logErr = errText(e); } }
  async function act(body: Record<string, unknown>) {
    busy = true; actionErr = '';
    try { await store.begin(body); } catch (e) { actionErr = errText(e); } finally { busy = false; }
  }
  const makeObj = () => glbPath && act({ type: 'export', format: 'obj', title: `${job.title} (OBJ)`, source: { job: job.id, path: glbPath } });
  const cleanUp = () => glbPath && act({ type: 'refine', title: `${job.title} (cleaned)`, source: { job: job.id, path: glbPath }, options: { merge_distance: 0.00001, smooth_shading: true } });
  const again = () => {
    const ins = job.inputs, s = job.settings;
    if (job.type === 'hunyuan2mv') return act({ type: job.type, title: job.title, seed: s.seed ?? 0, views: Object.fromEntries(ins.map((i) => [i.slot, i.id])) });
    if (job.type === 'analyze_references') return act({ type: job.type, title: job.title, images: ins.map((i) => i.id), subject: s.subject ?? '', question: s.question ?? '' });
    return act({ type: job.type, title: job.title, image: ins[0]?.id, ...s });
  };
  const canAgain = $derived(['trellis2', 'hunyuan21', 'hunyuan2mv', 'analyze_references'].includes(job.type) && job.inputs.every((i) => i.id));
</script>

<section class="jr" aria-live="polite" data-testid="job-result" data-status={job.status}>
  <header>
    <div class="t"><h2>{job.title || job.label}</h2>
      <span class="chip" class:ok={job.status === 'succeeded'} class:bad={job.status === 'failed'} class:info={job.status === 'running'} class:warn={waiting} data-testid="job-status">{waiting ? 'Waiting for memory' : { queued: 'Queued', running: 'Running', succeeded: 'Done', failed: 'Failed', cancelled: 'Cancelled' }[job.status]}</span></div>
    <p class="small muted">{job.label} · started {when(job.created_at)}{job.finished_at && job.elapsed_s ? ` · took ${dur(job.elapsed_s)}` : ''}{job.person ? ` · ${job.person}` : ''}</p>
  </header>

  {#if error}<div class="notice bad" role="alert"><div>{error}</div></div>{/if}
  {#if job.service_down && ACTIVE(job)}<div class="notice warn"><div>The 3D service on the Spark cannot be reached right now, so this is the last progress that was recorded. The job is not lost; this page keeps trying.</div></div>{/if}

  {#if ACTIVE(job)}
    {#if waiting}
      <div class="notice info" data-testid="wait-reason"><div><strong>Waiting for memory on the Spark.</strong> The Spark shares one memory pool between jobs and other work, and runs GPU jobs one at a time. This job starts by itself as soon as there is room; nothing has gone wrong.<br /><span class="reason">{job.wait_reason}</span></div></div>
    {/if}
    <div class="prog">
      <div class="bar" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow={job.status === 'running' ? pct : undefined} aria-label="Progress"><i style:width={`${job.status === 'running' ? Math.max(pct, 2) : 0}%`}></i></div>
      <p class="small"><span data-testid="job-stage">{job.stage || (job.status === 'queued' ? 'Queued' : 'Running')}</span>{job.status === 'running' ? ` · ${pct}%` : ''} · {dur(elapsed)} since you started it</p>
    </div>
    {#if job.stages?.length}
      <ol class="stages">{#each job.stages as s (s.key)}<li class={s.status}><span>{s.label}</span><span class="small muted">{stageOf(s.status)}{s.status === 'running' ? ` ${Math.round(s.progress * 100)}%` : ''}</span></li>{/each}</ol>
    {/if}
    <div class="acts"><button type="button" class="btn danger" onclick={() => store.cancel(job.id)} data-testid="cancel-job"><Icon name="stop" size={14} />Cancel job</button></div>
  {:else if job.status === 'failed'}
    <div class="notice bad" role="alert" data-testid="job-error"><div><strong>This job failed.</strong><br />{job.error || 'The service gave no reason.'}</div></div>
    <div class="acts">
      {#if canAgain}<button type="button" class="btn" onclick={again} disabled={busy}><Icon name="refresh" size={14} />Start again</button>{/if}
      <button type="button" class="btn" onclick={showLog}>Show the service log</button>
    </div>
  {:else if job.status === 'cancelled'}
    <div class="notice"><div>This job was cancelled.</div></div>
    {#if canAgain}<div class="acts"><button type="button" class="btn" onclick={again} disabled={busy}><Icon name="refresh" size={14} />Start again</button></div>{/if}
  {:else if job.status === 'succeeded'}
    {#if analysis}
      <AnalysisView {analysis} names={job.inputs.map((i) => i.name)} />
    {:else if !job.result}
      <p class="muted small" role="status">Loading the result…</p>
    {:else}
      {#if job.provenance === 'ai_estimate'}<p class="prov">AI-generated model. Its shape, proportions and the sides the picture does not show are the model's estimate, not measurements.</p>{/if}
      {#if job.recon}<p class="prov" class:ok={job.recon.scale.validated} data-testid="scale-label">{job.recon.scale.label} The shape is measured from your photos, not generated.</p>{/if}
      {#if viewPath}<Viewer3D url={fileUrl(job.id, viewPath)} name={viewPath} label={job.title} />{:else}<div class="notice warn"><div>This job has no mesh the viewer can show.</div></div>{/if}
      {#if job.view_file && job.view_file !== (files.find((f) => /^model\.glb$/i.test(f.path))?.path ?? '') && /preview/i.test(job.view_file)}<p class="small muted">The viewer shows the lighter preview; the download is the full model.</p>{/if}
      <div class="grid"><MeshStats {mesh} recon={job.recon ?? null} /></div>
      <section class="dl" aria-label="Downloads">
        <h3>Download</h3>
        <ul>{#each files as f (f.path)}<li><a class="btn sm" href={fileUrl(job.id, f.path, true)} download data-testid="download"><Icon name="download" size={14} />{f.path}{size(f.bytes) ? ` (${size(f.bytes)})` : ''}</a></li>{/each}</ul>
        {#if MESH_OPS.includes(job.type) && glbPath}
          <div class="acts">
            {#if !hasObj}<button type="button" class="btn sm" onclick={makeObj} disabled={busy} data-testid="make-obj">Create an OBJ file</button>{/if}
            {#if job.type !== 'refine'}<button type="button" class="btn sm" onclick={cleanUp} disabled={busy} data-testid="clean-up">Clean up the mesh</button>{/if}
          </div>
        {/if}
        {#if actionErr}<p class="err small" role="alert">{actionErr}</p>{/if}
      </section>
    {/if}
  {/if}

  {#if log || logErr}
    <section class="log"><h3>Service log</h3>{#if logErr}<p class="err small">{logErr}</p>{:else if !log?.length}<p class="small muted">The log is empty.</p>{:else}<pre>{log.join('\n')}</pre>{/if}</section>
  {/if}
  {#if job.parent && (job.status === 'succeeded' || job.status === 'running' || job.status === 'queued')}<p class="small"><button type="button" class="linkish" onclick={() => store.select(job.parent!)}>Back to the model this was made from</button></p>{/if}
</section>

<style>
  .jr { display: grid; gap: 12px; min-width: 0; align-content: start; }
  header { display: grid; gap: 2px; } .t { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; } .t h2 { overflow-wrap: anywhere; } header p { margin: 0; }
  .reason { display: inline-block; margin-top: 4px; font-family: var(--mono); font-size: 13px; overflow-wrap: anywhere; }
  .prog { display: grid; gap: 6px; } .prog p { margin: 0; }
  .bar { height: 8px; border-radius: 999px; background: var(--bg-2); border: 1px solid var(--border); overflow: hidden; } .bar i { display: block; height: 100%; background: var(--accent); transition: width var(--medium) var(--ease); }
  .stages { list-style: none; margin: 0; padding: 0; display: grid; gap: 2px; font-size: 13px; }
  .stages li { display: flex; justify-content: space-between; gap: 8px; padding: 4px 0; border-bottom: 1px solid var(--border); color: var(--fg-muted); } .stages li.running { color: var(--fg); font-weight: 600; } .stages li.done { color: var(--fg); }
  .acts { display: flex; gap: 8px; flex-wrap: wrap; }
  .prov { margin: 0; font-size: 13px; color: var(--fg-2); } .prov.ok { color: var(--success); }
  .grid { display: grid; gap: 16px; }
  .dl { display: grid; gap: 8px; } .dl h3 { font-size: 14px; } .dl ul { list-style: none; margin: 0; padding: 0; display: flex; gap: 8px; flex-wrap: wrap; } .dl p { margin: 0; }
  .log pre { margin: 6px 0 0; white-space: pre-wrap; overflow-wrap: anywhere; font: 12px/1.5 var(--mono); background: var(--bg-2); border: 1px solid var(--border); border-radius: var(--radius-sm); padding: 10px 12px; max-height: 260px; overflow: auto; }
  .notice { margin: 0; }
</style>
