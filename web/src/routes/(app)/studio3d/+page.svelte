<script lang="ts">
  // 3D Studio: make a 3D model from a picture, from several views or from photos of a real object, have a vision model read your reference photos, work on a mesh file,
  // and look at every result in an interactive viewer. The models run on the Spark; this page only shows what the Spark really reports.
  import { page } from '$app/state';
  import { goto } from '$app/navigation';
  import { onMount } from 'svelte';
  import { app } from '$lib/session.svelte';
  import ExpBack from '$lib/components/ExpBack.svelte';
  import ImageTo3D from '$lib/components/studio3d/ImageTo3D.svelte';
  import PhotoRecon from '$lib/components/studio3d/PhotoRecon.svelte';
  import Analyse from '$lib/components/studio3d/Analyse.svelte';
  import MeshTools from '$lib/components/studio3d/MeshTools.svelte';
  import JobResult from '$lib/components/studio3d/JobResult.svelte';
  import JobHistory from '$lib/components/studio3d/JobHistory.svelte';
  import { Studio3D } from '$lib/studio3d/store.svelte';

  type Tab = 'image' | 'photos' | 'analyse' | 'mesh';
  const op = $derived(app.me?.ui?.operations?.studio3d);
  const store = new Studio3D();
  const TABS: { id: Tab; label: string }[] = [{ id: 'image', label: 'Image to 3D' }, { id: 'photos', label: 'Photos to 3D' }, { id: 'analyse', label: 'Analyse photos' }, { id: 'mesh', label: 'Mesh tools' }];
  const tabs = $derived(TABS.filter((t) => t.id !== 'photos' || store.status?.recon.available !== false));
  let tab = $state<Tab>((page.url.searchParams.get('tab') as Tab) || 'image');
  const sys = $derived(store.status?.system);
  const busy = $derived((sys?.jobs?.running ?? 0) + (sys?.jobs?.queued ?? 0));

  onMount(() => { store.start(); const j = page.url.searchParams.get('job'); if (j) store.select(j); return () => store.stop(); });
  function choose(t: Tab) { if (t === tab) return; tab = t; goto(`/studio3d?tab=${t}`, { replaceState: true }); }
</script>

<svelte:head><title>3D Studio</title></svelte:head>

<div class="s3">
  <header class="top">
    <div class="head"><ExpBack /><h1>3D Studio</h1></div>
    <div class="tabs" role="tablist" aria-label="What to do">
      {#each tabs as t (t.id)}
        <button type="button" role="tab" id={`s3-tab-${t.id}`} aria-selected={tab === t.id} aria-controls="s3-panel" class:on={tab === t.id} onclick={() => choose(t.id)} data-testid={`tab-${t.id}`}>{t.label}</button>
      {/each}
    </div>
  </header>

  {#if op && !op.enabled}
    <div class="gate"><div class="notice warn" role="status"><div><strong>3D Studio is not available to you.</strong> {op.reason}</div></div><a class="btn" href="/chat">Go to chat</a></div>
  {:else}
    {#if store.status && !store.status.service.reachable}
      <div class="notice warn" role="status" data-testid="service-down"><div><strong>The 3D service on the Spark cannot be reached right now.</strong> {store.status.service.message} Jobs you already started are safe and are listed below.</div><button type="button" class="btn sm" onclick={() => store.loadStatus()}>Check again</button></div>
    {:else if store.statusError}
      <div class="notice warn" role="status"><div>{store.statusError}</div></div>
    {/if}
    {#if sys}
      <p class="spark small muted" data-testid="spark-status">Spark right now: {sys.avail_gib != null ? `${sys.avail_gib} GiB of memory available` : 'memory unknown'}{sys.swap_used_frac != null ? `, swap ${(sys.swap_used_frac * 100).toFixed(0)}% used` : ''}{busy ? `, ${sys.jobs.running ?? 0} running and ${sys.jobs.queued ?? 0} queued` : ''}. GPU jobs wait while swap is above {sys.swap_limit != null ? Math.round(sys.swap_limit * 100) : '?'}% or memory is short.</p>
    {/if}

    <div class="cols">
      <div class="form" id="s3-panel" role="tabpanel" aria-labelledby={`s3-tab-${tab}`}>
        {#if tab === 'image'}<ImageTo3D {store} />
        {:else if tab === 'photos'}<PhotoRecon {store} />
        {:else if tab === 'analyse'}<Analyse {store} />
        {:else if tab === 'mesh'}<MeshTools {store} />{/if}
      </div>
      <section class="res" aria-label="Result">
        {#if store.selected}
          {#key store.selected.id}<JobResult job={store.selected} {store} error={store.detailError} />{/key}
        {:else if store.selectedId && !store.detailError}
          <p class="muted small" role="status">Opening the job…</p>
        {:else}
          <div class="empty"><p><strong>Nothing open yet.</strong></p><p class="small muted">Start a job on the left, or open one from the history. The model appears here with its statistics and downloads.</p>
            {#if store.detailError}<div class="notice bad" role="alert"><div>{store.detailError}</div></div>{/if}</div>
        {/if}
      </section>
    </div>
    <JobHistory {store} />
  {/if}
</div>

<style>
  .s3 { width: 100%; max-width: 1440px; margin: 0 auto; padding: 16px 24px 48px; display: grid; grid-template-columns: minmax(0, 1fr); gap: 14px; align-content: start; min-width: 0; }
  .top { display: flex; align-items: center; justify-content: space-between; gap: 12px 24px; flex-wrap: wrap; }
  .head { display: flex; align-items: center; flex-wrap: wrap; gap: 4px; } .top h1 { margin: 0; font-size: 20px; }
  .tabs { display: inline-flex; flex-wrap: wrap; gap: 2px; padding: 2px; border-radius: 18px; background: var(--bg-2); max-width: 100%; }
  .tabs button { all: unset; box-sizing: border-box; height: 32px; padding: 0 16px; border-radius: 16px; cursor: pointer; font-size: 13.5px; color: var(--fg-muted); display: inline-flex; align-items: center; white-space: nowrap; }
  .tabs button:hover { color: var(--fg); } .tabs button.on { background: var(--surface); color: var(--fg); font-weight: 600; box-shadow: var(--shadow-sm); } .tabs button:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .spark { margin: 0; max-width: 96ch; }
  .cols { display: grid; grid-template-columns: minmax(0, 1fr); gap: 24px; align-items: start; }
  .form, .res { min-width: 0; }
  .form { padding: 16px; border: 1px solid var(--border); border-radius: var(--radius-menu); background: var(--card-bg); }
  .empty { display: grid; gap: 4px; padding: 24px 4px; } .empty p { margin: 0; }
  .gate { max-width: 560px; margin: 32px auto; display: grid; gap: var(--s3); } .notice { margin: 0; align-items: center; justify-content: space-between; }
  @media (min-width: 1000px) { .cols { grid-template-columns: minmax(360px, 440px) minmax(0, 1fr); } .form { position: sticky; top: 12px; max-height: calc(100vh - 24px); overflow: auto; } }
  @media (max-width: 899px) { .s3 { padding: 12px 16px 32px; } }
</style>
