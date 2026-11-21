<script lang="ts">
  // Photo reconstruction (COLMAP and OpenMVS on the Spark): the 3D shape is measured from many photos of a real object, it is not generated. A project holds the photos;
  // a job runs the pipeline stage by stage. Whether the result has a real-world scale, and how it was checked, is stated with the result.
  import { onMount } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import * as api from '$lib/studio3d/api';
  import { errText } from '$lib/chat/thread.svelte';
  import type { Studio3D } from '$lib/studio3d/store.svelte';

  let { store }: { store: Studio3D } = $props();
  let projects = $state<api.ReconProject[]>([]), pid = $state(''), proj = $state<Awaited<ReturnType<typeof api.reconGet>> | null>(null);
  let presets = $state<{ id: string; label: string; summary: string }[]>([]), preset = $state('balanced');
  let name = $state(''), busy = $state(false), err = $state(''), up = $state(''), over = $state(false);
  let input: HTMLInputElement | undefined = $state();
  const lim = $derived(store.status?.limits);
  const used = $derived((proj?.images ?? []).filter((i) => !i.excluded));
  const min = $derived(lim?.min_photos ?? 8);
  const room = $derived(Math.max(0, (lim?.max_active ?? 4) - store.active.length));
  const why = $derived(!pid ? 'Create or choose a project.' : used.length < min ? `Add at least ${min} photos (30 or more are recommended for a whole object). ${used.length} will be used.` : room < 1 ? `You already have ${store.active.length} jobs queued or running.` : !store.status?.recon.reachable ? 'The photogrammetry service is not reachable right now.' : '');

  async function loadProjects(select?: string) {
    try { projects = (await api.reconProjects()).items; if (select) pid = select; else if (!pid && projects[0]) pid = projects[0].id; } catch (e) { err = errText(e); }
  }
  async function loadProject() { if (!pid) { proj = null; return; } try { proj = await api.reconGet(pid); } catch (e) { err = errText(e); proj = null; } }
  onMount(() => { loadProjects(); api.reconPresets().then((r) => (presets = r.presets)).catch(() => {}); });
  $effect(() => { void pid; loadProject(); });

  async function create() {
    const n = name.trim(); if (!n) return;
    busy = true; err = '';
    try { const p = await api.reconCreate(n); name = ''; await loadProjects(p.id); } catch (e) { err = errText(e); } finally { busy = false; }
  }
  async function add(list: FileList | File[] | null) {
    if (!list?.length || !pid) return;
    busy = true; err = '';
    const files = [...list], notes: string[] = [];
    try {
      let n = 0;
      for (let i = 0; i < files.length; i += 20) {
        up = `Sending photos ${i + 1} to ${Math.min(files.length, i + 20)} of ${files.length}…`;
        const r = await api.reconUpload(pid, files.slice(i, i + 20));
        n += r.added.length; notes.push(...r.errors.map((e) => e.message));
      }
      if (notes.length) err = notes.slice(0, 4).join(' ') + (notes.length > 4 ? ` (and ${notes.length - 4} more)` : '');
      await loadProject(); await loadProjects();
    } catch (e) { err = errText(e); } finally { busy = false; up = ''; }
  }
  async function toggle(iid: string, excluded: boolean) {
    try { await api.reconExclude(pid, iid, excluded); await loadProject(); } catch (e) { err = errText(e); }
  }
  async function start() {
    busy = true; err = '';
    try { await store.adopt(await api.reconStart(pid, preset)); } catch (e) { err = errText(e); } finally { busy = false; }
  }
  const drop = (e: DragEvent) => { e.preventDefault(); over = false; add(e.dataTransfer?.files ?? null); };
</script>

<div class="pr">
  <p class="small muted lead">Photographs of a real object, taken from all sides, are turned into a 3D model by measuring where the camera was for each one (COLMAP) and building the surface (OpenMVS). Unlike the AI models, the shape here comes from your photos. It takes a long time and needs 8 or more photos; 30 or more give a whole object.</p>
  <div class="field">
    <label for="rp-proj">Project</label>
    <div class="seed">
      <select id="rp-proj" class="input" bind:value={pid} data-testid="recon-project">
        {#if !projects.length}<option value="">No projects yet</option>{/if}
        {#each projects as p (p.id)}<option value={p.id}>{p.name}{p.image_count != null ? ` (${p.image_count} photos)` : ''}</option>{/each}
      </select>
    </div>
    <form class="seed" onsubmit={(e) => { e.preventDefault(); create(); }}>
      <input class="input" aria-label="Name of a new project" placeholder="Name for a new project" maxlength="100" bind:value={name} data-testid="recon-name" />
      <button class="btn" type="submit" disabled={busy || !name.trim()} data-testid="recon-create"><Icon name="plus" size={14} />New project</button>
    </form>
  </div>

  {#if pid}
    <button type="button" class="zone" class:over ondragover={(e) => { e.preventDefault(); over = true; }} ondragleave={() => (over = false)} ondrop={drop} onclick={() => input?.click()} disabled={busy} data-testid="recon-zone">
      <Icon name="upload" size={18} /><span><strong>Add photos to this project</strong><span class="small muted">{up || `JPEG, PNG, WebP, TIFF or HEIC, up to ${lim?.max_photo_mb ?? 60} MB each`}</span></span>
    </button>
    <input bind:this={input} type="file" multiple accept="image/*,.heic,.heif,.tif,.tiff" class="sr-only" tabindex="-1" aria-label="Add photos" data-testid="recon-input" onchange={(e) => { add(e.currentTarget.files); e.currentTarget.value = ''; }} />
    {#if proj?.images.length}
      <p class="small"><strong>{used.length}</strong> of {proj.images.length} photos will be used. Exclude a photo that is blurred or shows something else.</p>
      <ul class="grid" data-testid="recon-photos">
        {#each proj.images as im (im.id)}
          <li class:ex={im.excluded}>
            <img src={api.reconThumb(pid, im.id)} alt={im.name} loading="lazy" />
            <button type="button" class="btn sm" onclick={() => toggle(im.id, !im.excluded)} aria-label={`${im.excluded ? 'Use' : 'Exclude'} ${im.name}`}>{im.excluded ? 'Use' : 'Exclude'}</button>
          </li>
        {/each}
      </ul>
    {/if}
    {#if proj?.jobs?.length}
      <p class="small">Earlier runs of this project:
        {#each proj.jobs as j (j.id)}<button type="button" class="linkish" onclick={() => store.adopt(j)}>{new Date(j.created_at * 1000).toLocaleDateString(undefined, { day: 'numeric', month: 'short' })} ({j.status})</button>{' '}{/each}</p>
    {/if}
    <div class="field"><label for="rp-preset">Quality</label>
      <select id="rp-preset" class="input" bind:value={preset} data-testid="recon-preset">{#each presets as p (p.id)}<option value={p.id}>{p.label}</option>{:else}<option value="balanced">Balanced</option>{/each}</select>
      {#if presets.find((p) => p.id === preset)}<span class="hint">{presets.find((p) => p.id === preset)?.summary}</span>{/if}</div>
  {/if}
  {#if err}<div class="notice bad" role="alert"><div>{err}</div></div>{/if}
  <div class="acts">
    <button type="button" class="btn primary" onclick={start} disabled={!!why || busy} data-testid="recon-start"><Icon name="cube" size={15} />Start reconstruction</button>
    {#if why}<span class="small muted" data-testid="why">{why}</span>{/if}
  </div>
</div>

<style>
  .pr { display: grid; gap: 12px; min-width: 0; } .lead { margin: 0; } .field { margin: 0; } .seed { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 6px; margin-top: 6px; } .seed:first-of-type { margin-top: 0; }
  .zone { all: unset; box-sizing: border-box; display: flex; align-items: center; gap: 12px; padding: 14px 16px; border: 1px dashed var(--border-strong); border-radius: var(--radius); cursor: pointer; color: var(--fg-2); }
  .zone > span { display: grid; gap: 1px; } .zone :global(svg) { flex: none; } .zone strong { font-weight: 600; color: var(--fg); } .zone:hover, .zone.over { background: var(--hover); border-color: var(--accent); } .zone:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; } .zone:disabled { opacity: 0.6; cursor: progress; }
  .grid { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(auto-fill, minmax(92px, 1fr)); gap: 8px; max-height: 340px; overflow: auto; }
  li { display: grid; gap: 4px; } li img { width: 100%; aspect-ratio: 1; object-fit: cover; border-radius: var(--radius-sm); border: 1px solid var(--border); background: var(--bg-2); } li.ex img { opacity: 0.35; }
  .acts { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; } .notice { margin: 0; } p { margin: 0; }
</style>
