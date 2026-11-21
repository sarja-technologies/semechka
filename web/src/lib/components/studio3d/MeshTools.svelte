<script lang="ts">
  // Mesh tools on a file you open (GLB, OBJ, PLY or STL): look at it, check it, clean it up, convert it, unwrap its UVs, or set its real size. These run in Blender on the Spark
  // (on the CPU, so they do not wait for GPU memory). The file is shown from your computer at once; it is sent when you start a tool.
  import Icon from '$lib/components/Icon.svelte';
  import Viewer3D from './Viewer3D.svelte';
  import { uploadFiles } from '$lib/studio3d/api';
  import { errText } from '$lib/chat/thread.svelte';
  import type { Studio3D } from '$lib/studio3d/store.svelte';

  let { store }: { store: Studio3D } = $props();
  type Op = 'refine' | 'export' | 'uv' | 'scale' | 'inspect';
  const OPS: { id: Op; label: string; what: string }[] = [
    { id: 'refine', label: 'Clean up', what: 'Merge duplicate points, remove loose pieces, make the faces point outwards, and optionally fill holes or reduce the face count.' },
    { id: 'export', label: 'Convert', what: 'Save the same mesh in another format.' },
    { id: 'uv', label: 'Unwrap UVs', what: 'Add a UV map to a mesh that has none, so it can be textured. It does not paint anything.' },
    { id: 'scale', label: 'Set real size', what: 'Scale the whole mesh so one side has the real length you give.' },
    { id: 'inspect', label: 'Check only', what: 'Measure the mesh (faces, size, closed surface, UV map, textures) without changing it.' }
  ];
  let file = $state<File | null>(null), op = $state<Op>('refine'), format = $state('glb'), busy = $state(false), err = $state('');
  let merge = $state(0.00001), fill = $state(false), smooth = $state(true), keep = $state(100), angle = $state(66), margin = $state(0.003), axis = $state('longest'), target = $state<number | null>(null);
  const max = $derived(store.status?.limits.max_upload_mb ?? 40);
  const room = $derived(Math.max(0, (store.status?.limits.max_active ?? 4) - store.active.length));
  const why = $derived(!file ? 'Open a mesh file.' : file.size > max * 1048576 ? `The file is larger than ${max} MB.` : room < 1 ? `You already have ${store.active.length} jobs queued or running.` : op === 'scale' && !(target && target > 0) ? 'Give the real length of that side.' : !store.status?.service.reachable ? 'The 3D service is not reachable right now.' : '');

  function pick(f: File | undefined | null) {
    err = '';
    if (!f) return;
    if (!/\.(glb|obj|ply|stl)$/i.test(f.name)) { err = `${f.name}: open a GLB, OBJ, PLY or STL file.`; return; }
    file = f;
  }
  function options(): Record<string, number | boolean | string> {
    if (op === 'refine') return { merge_distance: merge, fill_holes: fill, smooth_shading: smooth, ...(keep < 100 ? { decimate_ratio: keep / 100 } : {}) };
    if (op === 'uv') return { angle_limit_deg: angle, island_margin: margin };
    if (op === 'scale') return { axis, target: target! };
    return {};
  }
  async function go() {
    busy = true; err = '';
    try {
      const r = await uploadFiles([file!], 'mesh');
      if (!r.uploads.length) throw new Error(r.errors[0]?.message ?? 'The server did not accept this file.');
      await store.begin({ type: op, format: op === 'inspect' ? 'glb' : format, source: { upload: r.uploads[0].id }, options: options(), title: file!.name.replace(/\.[^.]+$/, '') });
    } catch (e) { err = e instanceof Error && !(e as any).status ? e.message : errText(e); } finally { busy = false; }
  }
  const cur = $derived(OPS.find((o) => o.id === op)!);
</script>
<form class="mt" onsubmit={(e) => { e.preventDefault(); if (!why) go(); }}>
  <label class="open btn" for="mt-file"><Icon name="upload" size={15} />{file ? 'Choose another file' : 'Open a mesh file'}</label>
  <input id="mt-file" type="file" accept=".glb,.obj,.ply,.stl" class="sr-only" onchange={(e) => { pick(e.currentTarget.files?.[0]); e.currentTarget.value = ''; }} data-testid="mesh-input" />
  {#if file}
    <p class="small"><strong>{file.name}</strong> <span class="muted">({(file.size / 1048576).toFixed(file.size < 1048576 ? 2 : 1)} MB)</span></p>
    {#key file}<Viewer3D {file} name={file.name} label={file.name} />{/key}
    <div class="field"><label for="mt-op">Tool</label>
      <select id="mt-op" class="input" bind:value={op} data-testid="mesh-op">{#each OPS as o (o.id)}<option value={o.id}>{o.label}</option>{/each}</select>
      <span class="hint">{cur.what}</span></div>
    {#if op === 'refine'}
      <div class="row2">
        <div class="field"><label for="mt-merge">Merge points closer than</label><input id="mt-merge" class="input" type="number" min="0" max="0.1" step="0.000001" bind:value={merge} /></div>
        <div class="field"><label for="mt-keep">Keep this much of the faces: {keep}%</label><input id="mt-keep" type="range" min="2" max="100" step="1" bind:value={keep} /></div>
      </div>
      <label class="chk"><input type="checkbox" bind:checked={fill} /> Fill holes</label>
      <label class="chk"><input type="checkbox" bind:checked={smooth} /> Smooth shading</label>
    {:else if op === 'uv'}
      <div class="row2"><div class="field"><label for="mt-ang">Angle limit (degrees)</label><input id="mt-ang" class="input" type="number" min="1" max="89" step="1" bind:value={angle} /></div>
        <div class="field"><label for="mt-mar">Island margin</label><input id="mt-mar" class="input" type="number" min="0" max="0.1" step="0.001" bind:value={margin} /></div></div>
    {:else if op === 'scale'}
      <div class="row2"><div class="field"><label for="mt-axis">Side</label><select id="mt-axis" class="input" bind:value={axis}><option value="longest">Longest side</option><option value="x">X</option><option value="y">Y</option><option value="z">Z</option></select></div>
        <div class="field"><label for="mt-target">Real length (in the file's units)</label><input id="mt-target" class="input" type="number" min="0" step="any" bind:value={target} data-testid="scale-target" /></div></div>
    {/if}
    {#if op !== 'inspect'}
      <div class="field"><label for="mt-fmt">Save as</label><select id="mt-fmt" class="input" bind:value={format} data-testid="mesh-format"><option value="glb">GLB</option><option value="obj">OBJ</option><option value="ply">PLY</option><option value="stl">STL</option></select></div>
    {/if}
  {/if}
  {#if err}<div class="notice bad" role="alert"><div>{err}</div></div>{/if}
  <div class="acts"><button type="submit" class="btn primary" disabled={!!why || busy} data-testid="start-mesh">{cur.label}</button>{#if why}<span class="small muted" data-testid="why">{why}</span>{/if}</div>
</form>
<style>
  .mt { display: grid; gap: 12px; min-width: 0; } .open { justify-self: start; cursor: pointer; } .open:has(+ input:focus-visible) { outline: 2px solid var(--accent); outline-offset: 2px; }
  p { margin: 0; } .field { margin: 0; } .row2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; } .chk { display: flex; gap: 8px; align-items: center; font-size: 14px; } .chk input { accent-color: var(--accent); }
  .acts { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; } .notice { margin: 0; } input[type='range'] { width: 100%; accent-color: var(--accent); }
</style>
