<script lang="ts">
  // Reference analysis: Qwen3-VL-32B reads up to 16 photos and says, for each, which viewpoint it is and what is visible, then recommends how to build the model.
  import Icon from '$lib/components/Icon.svelte';
  import PictureDrop from './PictureDrop.svelte';
  import { Tray } from '$lib/studio3d/tray.svelte';
  import { errText } from '$lib/chat/thread.svelte';
  import type { Studio3D } from '$lib/studio3d/store.svelte';

  let { store }: { store: Studio3D } = $props();
  const tray = new Tray();
  let subject = $state(''), question = $state(''), busy = $state(false), err = $state('');
  const vl = $derived(store.status?.models.find((m) => m.id === 'qwen3-vl'));
  const lim = $derived(store.status?.limits);
  const room = $derived(Math.max(0, (lim?.max_active ?? 4) - store.active.length));
  const why = $derived(!store.status ? 'Checking what the Spark can do…' : !store.status.service.reachable ? 'The 3D service is not reachable right now.' : vl && !vl.installed ? 'Qwen3-VL is not installed on the Spark.' : room < 1 ? `You already have ${store.active.length} jobs queued or running.` : tray.busy ? 'Photos are still being sent.' : !tray.ready.length ? 'Add at least one photo.' : '');
  const sys = $derived(store.status?.system);
  const short = $derived.by(() => {
    if (!sys || !vl) return '';
    const p: string[] = [];
    if (sys.swap_used_frac != null && sys.swap_limit != null && sys.swap_used_frac > sys.swap_limit) p.push(`swap is ${Math.round(sys.swap_used_frac * 100)}% used (jobs wait above ${Math.round(sys.swap_limit * 100)}%)`);
    if (!sys.vlm_loaded && sys.avail_gib != null && sys.avail_gib < (vl.est_gib ?? 0) + (sys.reserve_gib ?? 0)) p.push(`${sys.avail_gib} GiB of memory is available and the model needs about ${vl.est_gib} GiB plus a ${sys.reserve_gib} GiB reserve`);
    return p.join('; ');
  });
  async function go() {
    busy = true; err = '';
    try { await store.begin({ type: 'analyze_references', images: tray.ready.map((r) => r.id), subject: subject.trim(), question: question.trim() }); } catch (e) { err = errText(e); } finally { busy = false; }
  }
</script>
<form class="an" onsubmit={(e) => { e.preventDefault(); if (!why) go(); }}>
  <p class="small muted lead">A vision model (Qwen3-VL-32B) looks at your photos and tells you, for each one, which side of the object it shows and what is visible, then recommends how to build the model: from the photos, from a set of views, or from one picture. It loads onto the Spark's GPU, so it can wait for memory.</p>
  {#if vl && !vl.installed}<div class="notice warn"><div><strong>Not installed on the Spark.</strong> {vl.problem}</div></div>{/if}
  <PictureDrop {tray} id="an" max={lim?.max_references ?? 16} maxMb={lim?.max_upload_mb ?? 40} label="Add photos to analyse" hint={`Up to ${lim?.max_references ?? 16} photos`} />
  <div class="field"><label for="an-subject">What is the object? <span class="muted">(optional)</span></label><input id="an-subject" class="input" maxlength="120" bind:value={subject} placeholder="For example: an electric motorbike" data-testid="an-subject" /></div>
  <div class="field"><label for="an-q">A question for the model <span class="muted">(optional)</span></label><textarea id="an-q" class="input" rows="2" maxlength="600" bind:value={question} placeholder="For example: can this be rebuilt from these photos?" data-testid="an-question"></textarea></div>
  {#if short}<div class="notice info" data-testid="memory-note"><div><strong>The model would wait right now.</strong> {short}. The job is queued and starts by itself when there is room. That is normal, not an error.</div></div>{/if}
  {#if err}<div class="notice bad" role="alert"><div>{err}</div></div>{/if}
  <div class="acts"><button type="submit" class="btn primary" disabled={!!why || busy} data-testid="start-analysis"><Icon name="search" size={15} />Analyse photos</button>{#if why}<span class="small muted" data-testid="why">{why}</span>{/if}</div>
</form>
<style>
  .an { display: grid; gap: 12px; min-width: 0; } .lead { margin: 0; } .field { margin: 0; } .acts { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; } .notice { margin: 0; } textarea { resize: vertical; }
</style>
