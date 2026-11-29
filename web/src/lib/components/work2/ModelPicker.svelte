<script lang="ts">
  // Which model each role uses in this conversation. "Inherit" keeps the project's or profile's choice. Capabilities are what
  // the server measured (GET /models): an unknown capability is left out, never claimed.
  import { ROLES, type ModelPrefs, type ModelRec, type Role } from '$lib/work2/types';
  import { modelOf, roleModel, w2, ROLE_LABEL } from '$lib/work2/store.svelte';
  let { overrides = {}, project = null, profile = null, onchange, scope = 'conversation' }:
    { overrides?: ModelPrefs | null; project?: ModelPrefs | null; profile?: ModelPrefs | null; onchange: (next: ModelPrefs) => Promise<boolean | void>; scope?: 'conversation' | 'project' | 'profile' } = $props();

  const usable = $derived(w2.models.filter((m) => m.work_ready));
  const unusable = $derived(w2.models.filter((m) => !m.work_ready));
  const inheritedFrom = (r: Role) => (scope === 'conversation' ? roleModel(r, null, project, profile) : scope === 'project' ? roleModel(r, null, null, profile) : { id: null, from: null });
  let busy = $state(false), err = $state('');
  async function pick(r: Role, v: string) {
    busy = true; err = '';
    const next: ModelPrefs = { ...(overrides ?? {}) };
    if (v) next[r] = v; else delete next[r];
    try { if ((await onchange(next)) === false) err = 'Not saved.'; } finally { busy = false; }
  }
  const lead = $derived(modelOf((overrides ?? {}).orchestrator ?? inheritedFrom('orchestrator').id));
</script>

{#snippet caps(m: ModelRec)}
  <ul class="caps" aria-label={`What ${m.label} can do`}>
    <li class:no={m.tools === 'none'}>{m.tools === 'native' ? 'Calls tools natively' : m.tools === 'json' ? 'Calls tools through JSON' : 'No tool calling'}</li>
    {#if m.reasoning}<li>Reasoning</li>{/if}
    {#if m.vision}<li>Reads pictures</li>{/if}
    {#if m.structured}<li>Structured output</li>{/if}
    {#if m.context}<li>{Math.round(m.context / 1024)}k context</li>{/if}
    {#if (m.parallel ?? 1) > 1}<li>{m.parallel} requests at once</li>{/if}
    <li class:no={m.state === 'unavailable'}>{m.state === 'loaded' ? 'Loaded' : m.state === 'loading' ? 'Loading' : m.state === 'unloaded' ? 'Loads on first use' : 'Unavailable now'}</li>
  </ul>
  {#if m.limitations?.length}<ul class="lim">{#each m.limitations as l (l)}<li>{l}</li>{/each}</ul>{/if}
{/snippet}

<div class="mp">
  <h3>Models{scope === 'conversation' ? ' for this conversation' : ''}</h3>
  {#if w2.modelsError}<p class="small err">{w2.modelsError}</p>{:else if !w2.models.length}<p class="small muted">The server reports no models for Work.</p>{/if}
  {#each ROLES as r (r)}
    {@const inh = inheritedFrom(r)}
    <div class="role">
      <label for={`mp-${scope}-${r}`}>{ROLE_LABEL[r]}</label>
      <select id={`mp-${scope}-${r}`} class="input" disabled={busy} value={(overrides ?? {})[r] ?? ''} onchange={(e) => pick(r, (e.currentTarget as HTMLSelectElement).value)}>
        <option value="">{inh.id ? `Inherit: ${modelOf(inh.id)?.label ?? inh.id} (${inh.from})` : scope === 'profile' ? 'Server default' : 'Inherit: server default'}</option>
        {#each usable as m (m.id)}<option value={m.id}>{m.label}{m.state === 'unavailable' ? ' (unavailable now)' : ''}</option>{/each}
        {#if unusable.length}<optgroup label="Not usable for Work">{#each unusable as m (m.id)}<option value={m.id} disabled>{m.label}</option>{/each}</optgroup>{/if}
      </select>
    </div>
  {/each}
  {#if lead}<div class="sel"><p class="small"><strong>{lead.label}</strong>{#if lead.family}<span class="muted"> {lead.family}</span>{/if}</p>{@render caps(lead)}</div>{/if}
  {#if err}<p class="small err" role="alert">{err}</p>{/if}
</div>

<style>
  .mp { display: grid; gap: 8px; }
  h3 { font-size: 14px; }
  .role { display: grid; grid-template-columns: 112px minmax(0, 1fr); align-items: center; gap: 8px; }
  .role label { font-size: 13px; color: var(--fg-2); }
  .role select { min-height: 30px; font-size: 13px; padding: 2px 6px; }
  .sel { border-top: 1px solid var(--border); padding-top: 8px; display: grid; gap: 4px; }
  .sel p { margin: 0; }
  .caps { list-style: none; margin: 0; padding: 0; display: flex; flex-wrap: wrap; gap: 4px 12px; font-size: 12px; color: var(--fg-2); }
  .caps .no { color: var(--fg-muted); }
  .lim { margin: 2px 0 0; padding-left: 16px; font-size: 12px; color: var(--fg-muted); }
</style>
