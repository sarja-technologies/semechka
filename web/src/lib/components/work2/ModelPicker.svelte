<script lang="ts">
  // The ONE model the person chooses: the orchestrator. It picks and loads every other model itself (helpers, pictures,
  // videos). "Inherit" keeps the project's or profile's choice. Capabilities are what the server measured (GET /models): an
  // unknown capability is left out, never claimed.
  import type { ModelPrefs, ModelRec } from '$lib/work2/types';
  import { modelOf, roleModel, w2 } from '$lib/work2/store.svelte';
  let { overrides = {}, project = null, profile = null, onchange, scope = 'conversation' }:
    { overrides?: ModelPrefs | null; project?: ModelPrefs | null; profile?: ModelPrefs | null; onchange: (next: ModelPrefs) => Promise<boolean | void>; scope?: 'conversation' | 'project' | 'profile' } = $props();

  const usable = $derived(w2.models.filter((m) => m.work_ready));
  const inherited = $derived(scope === 'conversation' ? roleModel('orchestrator', null, project, profile) : scope === 'project' ? roleModel('orchestrator', null, null, profile) : { id: null, from: null });
  let busy = $state(false), err = $state('');
  async function pick(v: string) {
    busy = true; err = '';
    const next: ModelPrefs = {};
    if (v) next.orchestrator = v;
    try { if ((await onchange(next)) === false) err = 'Not saved.'; } finally { busy = false; }
  }
  const chosen = $derived(modelOf((overrides ?? {}).orchestrator ?? inherited.id));
</script>

{#snippet caps(m: ModelRec)}
  <ul class="caps" aria-label={`What ${m.label} can do`}>
    {#if m.reasoning}<li>Reasoning</li>{/if}
    {#if m.vision}<li>Reads pictures</li>{/if}
    {#if m.context}<li>{Math.round(m.context / 1024)}k context</li>{/if}
    <li class:no={m.state === 'unavailable'}>{m.state === 'loaded' ? 'Loaded' : m.state === 'loading' ? 'Loading' : m.state === 'unloaded' ? 'Loads on first use' : 'Unavailable now'}</li>
  </ul>
{/snippet}

<div class="mp">
  {#if w2.modelsError}<p class="small err">{w2.modelsError}</p>{:else if !usable.length}<p class="small muted">No model on this server can run Work yet.</p>{/if}
  <label class="lbl" for={`mp-${scope}`}>Model</label>
  <select id={`mp-${scope}`} class="input" disabled={busy} value={(overrides ?? {}).orchestrator ?? ''} onchange={(e) => pick((e.currentTarget as HTMLSelectElement).value)}>
    <option value="">{inherited.id ? `${modelOf(inherited.id)?.label ?? inherited.id} (from the ${inherited.from})` : 'Automatic'}</option>
    {#each usable as m (m.id)}<option value={m.id}>{m.label}{m.state === 'unavailable' ? ' (unavailable now)' : ''}</option>{/each}
  </select>
  {#if chosen}{@render caps(chosen)}{/if}
  <p class="small muted">It chooses and loads the other models it needs: helpers, pictures and videos.</p>
  {#if err}<p class="small err" role="alert">{err}</p>{/if}
</div>

<style>
  .mp { display: grid; gap: 6px; min-width: 260px; }
  .lbl { font-size: 13px; color: var(--fg-2); }
  select { min-height: 30px; font-size: 13px; padding: 2px 6px; }
  .caps { list-style: none; margin: 0; padding: 0; display: flex; flex-wrap: wrap; gap: 4px 12px; font-size: 12px; color: var(--fg-2); }
  .caps .no { color: var(--fg-muted); }
  p { margin: 0; }
</style>
