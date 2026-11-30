<script lang="ts">
  // The ONE model the person chooses, and its context size when the server has several for it (Fast, Long, Max, Extended:
  // the same model started with another window, so each is its own catalogue entry). It picks and loads every other model
  // itself. Capabilities are what the server measured (GET /models): an unknown capability is left out, never claimed.
  // The first entry gives the choice back to the project or profile (or to the automatic pick), named with its real value.
  import type { ModelPrefs, ModelRec } from '$lib/work2/types';
  import { CONTEXT_LABEL, CONTEXT_ORDER, baseKey, baseLabel, modelOf, w2 } from '$lib/work2/store.svelte';
  let { overrides = {}, shownId = '', inheritedLine = '', note = '', liveModel = '', onchange, scope = 'conversation' }:
    { overrides?: ModelPrefs | null;
      /** the model a run uses now (the server's answer), for the context sizes and what the model can do */ shownId?: string;
      /** the line for giving the choice back: "<model> (from the project)", or "Automatic: <model>" ("" = plain Automatic) */ inheritedLine?: string;
      /** why the saved choice is not used, when it is not ("" = nothing to say) */ note?: string;
      /** what the run working now uses */ liveModel?: string;
      onchange: (next: ModelPrefs) => Promise<boolean | void>; scope?: 'conversation' | 'project' | 'profile' } = $props();

  const usable = $derived(w2.models.filter((m) => m.work_ready));
  /** One entry per model, with its context sizes smallest label first (the standard preset leads). */
  const groups = $derived.by(() => {
    const by = new Map<string, ModelRec[]>();
    for (const m of usable) { const k = baseKey(m); by.set(k, [...(by.get(k) ?? []), m]); }
    const rank = (m: ModelRec) => { const i = CONTEXT_ORDER.indexOf(m.context_profile ?? ''); return i < 0 ? CONTEXT_ORDER.length : i; };
    return [...by.entries()].map(([key, list]) => ({ key, list: list.sort((a, b) => rank(a) - rank(b)) }));
  });
  const own = $derived((overrides ?? {}).orchestrator ?? '');
  const chosen = $derived(modelOf(own || shownId));
  const sizes = $derived(chosen ? groups.find((g) => g.key === baseKey(chosen))?.list ?? [] : []);

  let busy = $state(false), err = $state('');
  async function pick(id: string) {
    busy = true; err = '';
    const next: ModelPrefs = { ...(overrides ?? {}) };   // keeps the reasoning choice
    if (id) next.orchestrator = id; else delete next.orchestrator;
    try { if ((await onchange(next)) === false) err = 'Not saved.'; } finally { busy = false; }
  }
  /** Another model keeps the context size chosen now when it has it, else starts with its first one. */
  function pickModel(key: string) {
    if (!key) return pick('');
    const list = groups.find((g) => g.key === key)?.list ?? [];
    const same = own ? list.find((m) => (m.context_profile ?? '') === (chosen?.context_profile ?? '')) : undefined;
    return pick((same ?? list[0])?.id ?? '');
  }
  const k = (n: number) => (n >= 1_000_000 ? `${Math.round(n / 100_000) / 10}M` : `${Math.round(n / 1024)}K`);
  const size = (m: ModelRec) => `${CONTEXT_LABEL[m.context_profile ?? ''] ?? m.context_profile}${m.context ? `, ${k(m.context)} tokens` : ''}`;
  const giveBack = $derived(inheritedLine || 'Automatic');
</script>

<div class="mp">
  {#if w2.modelsError}<p class="small err">{w2.modelsError}</p>{:else if !usable.length}<p class="small muted">No model on this server can run Work yet.</p>{/if}
  <!-- the profile page's section already has this heading and says what the model does -->
  <label class={scope === 'conversation' ? 'lbl' : 'sr-only'} for={`mp-${scope}`}>Model</label>
  <select id={`mp-${scope}`} class="input" disabled={busy} value={own && chosen ? baseKey(chosen) : ''} onchange={(e) => pickModel((e.currentTarget as HTMLSelectElement).value)}>
    <option value="">{giveBack}</option>
    {#each groups as g (g.key)}<option value={g.key}>{baseLabel(g.list[0])}{g.list.every((m) => m.state === 'unavailable') ? ' (unavailable now)' : ''}</option>{/each}
  </select>
  {#if sizes.length > 1}
    <label class="lbl" for={`mc-${scope}`}>Context</label>
    <select id={`mc-${scope}`} class="input" disabled={busy} value={own ? chosen?.id : shownId} onchange={(e) => pick((e.currentTarget as HTMLSelectElement).value)}>
      {#each sizes as m (m.id)}<option value={m.id}>{size(m)}</option>{/each}
    </select>
  {/if}
  {#if chosen}
    <ul class="caps" aria-label={`What ${chosen.label} can do`}>
      {#if chosen.vision}<li>Reads pictures</li>{/if}
      {#if chosen.context && sizes.length < 2}<li>{k(chosen.context)} context</li>{/if}
      {#if chosen.memory_gib}<li>About {Math.round(chosen.memory_gib)} GB of memory</li>{/if}
      <li class:no={chosen.state === 'unavailable'}>{chosen.state === 'loaded' ? 'Loaded' : chosen.state === 'loading' ? 'Loading' : chosen.state === 'unloaded' ? 'Loads on first use' : 'Unavailable now'}</li>
    </ul>
  {/if}
  {#if note}<p class="small err">{note}</p>{/if}
  {#if liveModel && chosen && liveModel !== chosen.label}<p class="small">The work running now keeps using {liveModel}. Your choice applies to the next run.</p>{/if}
  {#if scope === 'conversation'}<p class="small muted">It chooses and loads the other models it needs: helpers, pictures and videos.</p>{/if}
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
