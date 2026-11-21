<script lang="ts">
  // Pictures to a 3D model with one of three models on the Spark: TRELLIS.2 and Hunyuan3D 2.1 turn ONE picture into a model, Hunyuan3D-2mv reads a fixed set of views
  // (front, back, left, right, and optionally top). The settings offered are the ones the service really takes. Memory and availability come from the service.
  import Icon from '$lib/components/Icon.svelte';
  import PictureDrop from './PictureDrop.svelte';
  import { Tray, type TrayItem } from '$lib/studio3d/tray.svelte';
  import { VIEW_SLOTS, type Slot } from '$lib/studio3d/types';
  import { errText } from '$lib/chat/thread.svelte';
  import type { Studio3D } from '$lib/studio3d/store.svelte';

  let { store }: { store: Studio3D } = $props();
  type Model = 'trellis2' | 'hunyuan21' | 'hunyuan2mv';
  const MODELS: { id: Model; what: string }[] = [
    { id: 'trellis2', what: 'One picture to a textured model.' },
    { id: 'hunyuan21', what: 'One picture to a shape, then a second pass that paints physically based (PBR) materials on it.' },
    { id: 'hunyuan2mv', what: 'Several views of the same object to one model. It reads a fixed set of views.' }
  ];
  const tray = new Tray();
  let model = $state<Model>('trellis2');
  let picked = $state<string | null>(null);
  let slots = $state<Record<Slot, string | null>>({ front: null, back: null, left: null, right: null, top: null });
  let seed = $state(0), resolution = $state(1024), texture = $state(2048), title = $state('');
  let busy = $state(false), err = $state('');

  const info = $derived(Object.fromEntries((store.status?.models ?? []).map((m) => [m.id, m])));
  const sys = $derived(store.status?.system ?? null);
  const lim = $derived(store.status?.limits);
  const mv = $derived(model === 'hunyuan2mv');
  const chosen = $derived(info[model]);
  const room = $derived(Math.max(0, (lim?.max_active ?? 4) - store.active.length));
  const ready = $derived(tray.ready);
  const slotIds = $derived(VIEW_SLOTS.map((s) => slots[s]));
  const dupes = $derived(new Set(slotIds.filter((x, i) => x && slotIds.indexOf(x) !== i)).size > 0);
  const missing = $derived((['front', 'back', 'left', 'right'] as Slot[]).filter((s) => !slots[s]));
  const why = $derived.by(() => {
    if (!store.status) return 'Checking what the Spark can do…';
    if (!store.status.service.reachable) return 'The 3D service is not reachable right now.';
    if (chosen && !chosen.installed) return `${chosen.title} is not installed on the Spark.`;
    if (room < 1) return `You already have ${store.active.length} jobs queued or running. Wait for one to finish or cancel one.`;
    if (tray.busy) return 'Pictures are still being sent.';
    if (mv) return missing.length ? `Fill the ${missing.length > 1 ? missing.slice(0, -1).join(', ') + ' and ' + missing[missing.length - 1] : missing[0]} slot${missing.length > 1 ? 's' : ''}.` : dupes ? 'Each view needs its own picture.' : '';
    return picked && tray.byKey(picked)?.state === 'ready' ? '' : ready.length ? 'Choose the picture to use.' : 'Add a picture.';
  });
  const short = $derived.by(() => {
    if (!sys || !chosen) return '';
    const need = (chosen.est_gib ?? 0) + (sys.reserve_gib ?? 0), parts: string[] = [];
    if (sys.swap_used_frac != null && sys.swap_limit != null && sys.swap_used_frac > sys.swap_limit) parts.push(`swap is ${Math.round(sys.swap_used_frac * 100)}% used (jobs wait above ${Math.round(sys.swap_limit * 100)}%)`);
    if (sys.avail_gib != null && sys.avail_gib < need) parts.push(`${sys.avail_gib} GiB of memory is available and the job needs about ${chosen.est_gib} GiB plus a ${sys.reserve_gib} GiB reserve`);
    return parts.join('; ');
  });

  function added(items: TrayItem[]) {
    if (mv) {
      for (const it of items) { const free = VIEW_SLOTS.find((s) => !slots[s]); if (free) slots[free] = it.key; }
    } else if (!picked || !tray.byKey(picked)) picked = items[0]?.key ?? null;
  }
  $effect(() => {   // a picture removed from the tray leaves its slot / selection
    const keys = new Set(tray.items.map((i) => i.key));
    for (const s of VIEW_SLOTS) if (slots[s] && !keys.has(slots[s]!)) slots[s] = null;
    if (picked && !keys.has(picked)) picked = ready[0]?.key ?? null;
  });
  $effect(() => {   // the model chosen first is one the Spark can run: when the default is not installed, start on the first that is
    const i = info[model];
    if (i && !i.installed) { const ok = MODELS.find((m) => info[m.id]?.installed); if (ok) model = ok.id; }
  });
  const randomSeed = () => (seed = Math.floor(Math.random() * 2 ** 31));

  function body(key?: string): Record<string, unknown> {
    const t = title.trim() ? { title: title.trim() } : {};
    if (mv) return { type: model, seed, views: Object.fromEntries(VIEW_SLOTS.filter((s) => slots[s]).map((s) => [s, tray.byKey(slots[s])!.id])), ...t };
    return { type: model, seed, image: tray.byKey(key ?? picked)!.id, ...(model === 'trellis2' ? { resolution, texture_size: texture } : {}), ...t };
  }
  async function go(all = false) {
    busy = true; err = '';
    try {
      const keys = all ? ready.map((r) => r.key) : [picked!];
      for (const k of keys) await store.begin(mv ? body() : { ...body(k), ...(all ? { title: tray.byKey(k)!.name.replace(/\.[^.]+$/, '') } : {}) });
    } catch (e) { err = errText(e); } finally { busy = false; }
  }
</script>

<form class="it" onsubmit={(e) => { e.preventDefault(); if (!why) go(); }}>
  <fieldset class="models">
    <legend>Model</legend>
    {#each MODELS as m (m.id)}
      {@const i = info[m.id]}
      <label class="m" class:on={model === m.id} class:off={i && !i.installed}>
        <input type="radio" name="model" value={m.id} bind:group={model} disabled={!!i && !i.installed} data-testid={`model-${m.id}`} />
        <span class="tx"><strong>{i?.title ?? m.id}</strong><span class="small muted">{m.what}</span>
          {#if i && !i.installed}<span class="small bad">Not installed on the Spark. {i.problem}</span>{/if}</span>
      </label>
    {/each}
    {#if chosen?.license}<p class="small muted lic">Licence: {chosen.license}</p>{/if}
  </fieldset>

  {#if mv}
    <div class="field">
      <span class="label">Views</span>
      <p class="small muted">Hunyuan3D-2mv takes a fixed set of views of one object: front, back, left and right, and optionally top. Add your pictures (they fill the slots in that order) and move them between slots if needed. Each slot needs its own picture.</p>
      <PictureDrop {tray} id="mv" max={VIEW_SLOTS.length * 2} maxMb={lim?.max_upload_mb ?? 40} label="Add pictures of the views" hint="PNG, JPEG or WebP, at least 256 px on the shorter side" onadded={added} />
      <div class="slots" data-testid="slots">
        {#each VIEW_SLOTS as s (s)}
          {@const it = tray.byKey(slots[s])}
          <div class="slot" class:filled={!!it} data-testid={`slot-${s}`}>
            <div class="th">{#if it}<img src={it.preview} alt={`${s} view: ${it.name}`} />{:else}<span class="small muted">{s === 'top' ? 'optional' : 'empty'}</span>{/if}</div>
            <label class="small" for={`slot-${s}`}>{s[0].toUpperCase() + s.slice(1)}</label>
            <select id={`slot-${s}`} class="input" bind:value={slots[s]} aria-label={`Picture for the ${s} view`} data-testid={`slot-select-${s}`}>
              <option value={null}>{s === 'top' ? 'None' : 'Choose…'}</option>
              {#each ready as r (r.key)}<option value={r.key}>{r.name}</option>{/each}
            </select>
          </div>
        {/each}
      </div>
    </div>
  {:else}
    <div class="field">
      <span class="label">Picture</span>
      <PictureDrop {tray} id="one" max={16} maxMb={lim?.max_upload_mb ?? 40} label="Add a picture" hint="PNG, JPEG or WebP, at least 256 px on the shorter side. Add several to choose one, or to make one model from each." {picked} onpick={(k) => (picked = k)} onadded={added} />
    </div>
  {/if}

  <div class="row2">
    <div class="field"><label for="s3-seed">Seed</label>
      <div class="seed"><input id="s3-seed" class="input" type="number" min="0" max="2147483647" step="1" bind:value={seed} data-testid="seed" /><button type="button" class="btn" onclick={randomSeed}>Random</button></div>
      <span class="hint">The same picture and seed give the same model.</span></div>
    {#if model === 'trellis2'}
      <div class="field"><label for="s3-res">Detail</label>
        <select id="s3-res" class="input" bind:value={resolution} data-testid="resolution"><option value={512}>512 (fastest)</option><option value={1024}>1024</option><option value={1536}>1536 (most detail)</option></select></div>
      <div class="field"><label for="s3-tex">Texture size</label>
        <select id="s3-tex" class="input" bind:value={texture} data-testid="texture-size"><option value={1024}>1024 px</option><option value={2048}>2048 px</option><option value={4096}>4096 px</option></select></div>
    {/if}
  </div>
  <div class="field"><label for="s3-title">Name <span class="muted">(optional)</span></label><input id="s3-title" class="input" maxlength="80" bind:value={title} placeholder="Taken from the picture's file name" /></div>

  {#if short}<div class="notice info" data-testid="memory-note"><div><strong>A GPU job would wait right now.</strong> {short}. It is queued and starts by itself when there is room. That is normal, not an error.</div></div>{/if}
  {#if err}<div class="notice bad" role="alert"><div>{err}</div></div>{/if}
  <div class="acts">
    <button type="submit" class="btn primary" disabled={!!why || busy} data-testid="start-job"><Icon name="cube" size={15} />Make 3D model</button>
    {#if !mv && ready.length > 1}<button type="button" class="btn" disabled={busy || !!(why && why !== 'Choose the picture to use.') || ready.length > room} onclick={() => go(true)} title={ready.length > room ? `You can have ${lim?.max_active} jobs queued or running` : ''} data-testid="start-all">One model per picture ({ready.length})</button>{/if}
    {#if why}<span class="small muted" data-testid="why">{why}</span>{/if}
  </div>
</form>

<style>
  .it { display: grid; gap: 12px; min-width: 0; }
  fieldset { border: 0; padding: 0; margin: 0; display: grid; gap: 6px; min-width: 0; } legend { font-weight: 500; font-size: 13px; padding: 0; margin-bottom: 4px; }
  .m { display: grid; grid-template-columns: 18px minmax(0, 1fr); gap: 10px; align-items: start; padding: 10px 12px; border: 1px solid var(--border); border-radius: var(--radius); cursor: pointer; background: var(--surface); }
  .m:hover { background: var(--hover); } .m.on { border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent); } .m.off { opacity: 0.65; cursor: not-allowed; } .m:has(input:focus-visible) { outline: 2px solid var(--accent); outline-offset: 2px; }
  .m input { margin: 3px 0 0; accent-color: var(--accent); } .tx { display: grid; gap: 2px; } .bad { color: var(--danger); } .lic { margin: 0; }
  .field { margin: 0; } .label { font-weight: 500; font-size: 13px; }
  .slots { display: grid; grid-template-columns: repeat(auto-fill, minmax(132px, 1fr)); gap: 10px; }
  .slot { display: grid; gap: 4px; align-content: start; } .th { aspect-ratio: 1; border: 1px dashed var(--border-strong); border-radius: var(--radius-sm); display: grid; place-items: center; overflow: hidden; background: var(--bg-2); }
  .slot.filled .th { border-style: solid; border-color: var(--border); } .th img { width: 100%; height: 100%; object-fit: cover; } .slot label { font-weight: 500; }
  .row2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; align-items: start; } .seed { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 6px; }
  .acts { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; } .notice { margin: 0; }
</style>
