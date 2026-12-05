<script lang="ts">
  // The ONE model the person chooses, and its context size when the server has several for it (Fast, Long, Max, Extended:
  // the same model started with another window, so each is its own catalogue entry). It picks and loads every other model
  // itself. Capabilities are what the server measured (GET /models): an unknown capability is left out, never claimed.
  // The first entry gives the choice back to the project or profile (or to the automatic pick), named with its real value.
  // Every model is a row with its logo; the rows are radio buttons (arrow keys move the focus; Enter, Space or a click chooses).
  import Icon from '$lib/components/Icon.svelte';
  import ModelIcon from '$lib/components/chat/ModelIcon.svelte';
  import type { ModelPrefs, ModelRec } from '$lib/work2/types';
  import { CONTEXT_LABEL, CONTEXT_ORDER, baseKey, baseLabel, modelIcon, modelOf, w2 } from '$lib/work2/store.svelte';
  import { moveRadio } from './radiokeys';
  let { overrides = {}, shownId = '', inheritedId = '', inheritedLine = '', note = '', liveModel = '', onchange, scope = 'conversation' }:
    { overrides?: ModelPrefs | null;
      /** the model a run uses now (the server's answer), for the context sizes and what the model can do */ shownId?: string;
      /** the model the choice given back to the project, profile or automatic pick uses (its logo is shown there) */ inheritedId?: string;
      /** the line for giving the choice back: "<model> (from the project)", or "Automatic: <model>" ("" = plain Automatic) */ inheritedLine?: string;
      /** why the saved choice is not used, when it is not ("" = nothing to say) */ note?: string;
      /** what the run working now uses */ liveModel?: string;
      onchange: (next: ModelPrefs) => Promise<boolean | void>; scope?: 'conversation' | 'project' | 'profile' } = $props();

  let filter = $state('');
  const usable = $derived(w2.models.filter((m) => m.work_ready));
  /** One entry per model, with its context sizes smallest label first (the standard preset leads). */
  const groups = $derived.by(() => {
    const by = new Map<string, ModelRec[]>();
    for (const m of usable) { const k = baseKey(m); by.set(k, [...(by.get(k) ?? []), m]); }
    const rank = (m: ModelRec) => { const i = CONTEXT_ORDER.indexOf(m.context_profile ?? ''); return i < 0 ? CONTEXT_ORDER.length : i; };
    return [...by.entries()].map(([key, list]) => ({ key, list: list.sort((a, b) => rank(a) - rank(b)) }));
  });
  const shownGroups = $derived.by(() => {
    const q = filter.trim().toLowerCase();
    if (!q) return groups;
    return groups.filter((g) => {
      const m = g.list[0];
      return `${baseLabel(m)} ${m.label} ${m.id} ${m.family ?? ''}`.toLowerCase().includes(q);
    });
  });
  const own = $derived((overrides ?? {}).orchestrator ?? '');
  const chosen = $derived(modelOf(own || shownId));
  const sizes = $derived(chosen ? groups.find((g) => g.key === baseKey(chosen))?.list ?? [] : []);

  function reasoningBadge(m: ModelRec): string {
    if (m.reasoning_mode === 'effort' && (m.reasoning_levels?.length ?? 0) > 0) return 'Effort';
    if (m.reasoning_mode === 'toggle' || m.reasoning) return 'Thinking';
    return '';
  }

  // a save in progress: the rows stay focusable (aria-disabled, not disabled) so the keyboard position is kept
  let busy = $state(false), err = $state('');
  async function pick(id: string) {
    if (busy) return;
    busy = true; err = '';
    const next: ModelPrefs = { ...(overrides ?? {}) };   // keeps the reasoning choice
    if (id) next.orchestrator = id; else delete next.orchestrator;
    try { if ((await onchange(next)) === false) err = 'Not saved.'; }
    catch { err = 'Not saved.'; }
    finally { busy = false; }
  }
  /** Another model keeps the context size chosen now when it has it, else starts with its first one. Choosing the row that is
   * already chosen, or a row while a save is running, sends nothing; the first row still clears a saved model that is gone. */
  function pickModel(key: string) {
    if (busy || (key === activeKey && (key || !own))) return;
    if (!key) return pick('');
    const list = groups.find((g) => g.key === key)?.list ?? [];
    const same = own ? list.find((m) => (m.context_profile ?? '') === (chosen?.context_profile ?? '')) : undefined;
    return pick((same ?? list[0])?.id ?? '');
  }
  const k = (n: number) => (n >= 1_000_000 ? `${Math.round(n / 100_000) / 10}M` : `${Math.round(n / 1024)}K`);
  const size = (m: ModelRec) => `${CONTEXT_LABEL[m.context_profile ?? ''] ?? m.context_profile}${m.context ? `, ${k(m.context)} tokens` : ''}`;
  const giveBack = $derived(inheritedLine || 'Automatic');
  // the rows: the give-back row ('') first, then one per model; the chosen one is ticked, and only it is in the tab order
  const selKey = $derived(own && chosen ? baseKey(chosen) : '');
  const keys = $derived(['', ...groups.map((g) => g.key)]);
  const activeKey = $derived(keys.includes(selKey) ? selKey : '');
  // the name of the model the give-back row uses, for its logo's lettermark: never another model's name
  const inheritedName = $derived(modelOf(inheritedId) ? baseLabel(modelOf(inheritedId)!) : '');
</script>

<div class="mp">
  {#if w2.modelsError}<p class="small err">{w2.modelsError}</p>{:else if !usable.length}<p class="small muted">No model on this server can run Work yet.</p>{/if}
  <!-- the profile page's section already has this heading and says what the model does -->
  <span id={`mp-${scope}`} class={scope === 'conversation' ? 'lbl' : 'sr-only'}>Model</span>
  {#if groups.length > 6}
    <input type="search" class="input mf" placeholder="Filter models…" aria-label="Filter models" bind:value={filter} />
  {/if}
  <div class="rg" role="radiogroup" tabindex="-1" aria-labelledby={`mp-${scope}`} onkeydown={moveRadio}>
    {#if !filter.trim()}
      <button type="button" role="radio" aria-checked={activeKey === ''} aria-disabled={busy} class="row" class:on={activeKey === ''} tabindex={activeKey === '' ? 0 : -1}
        onclick={() => pickModel('')} title={giveBack}>
        <span class="lg">{#if inheritedId && modelIcon(inheritedId)}<ModelIcon icon={modelIcon(inheritedId)} label={inheritedName} size={18} />{:else}<Icon name="cpu" size={16} />{/if}</span>
        <span class="nm"><span class="tn">{giveBack}</span></span>
        <span class="ck">{#if activeKey === ''}<Icon name="check" size={15} />{/if}</span>
      </button>
    {/if}
    {#each shownGroups as g (g.key)}
      {@const m = g.list[0]}
      {@const on = activeKey === g.key}
      {@const unavailable = g.list.every((x) => x.state === 'unavailable')}
      {@const rBadge = reasoningBadge(m)}
      <button type="button" role="radio" aria-checked={on} aria-disabled={busy} class="row" class:on tabindex={on ? 0 : -1}
        onclick={() => pickModel(g.key)} title={baseLabel(m)}>
        <span class="lg"><ModelIcon icon={m.icon} label={baseLabel(m)} size={18} /></span>
        <span class="nm"><span class="tn">{baseLabel(m)}</span>{#if unavailable}<span class="unav"> (unavailable now)</span>{:else if rBadge}<span class="rtag">{rBadge}</span>{/if}</span>
        <span class="ck">{#if on}<Icon name="check" size={15} />{/if}</span>
      </button>
    {:else}
      {#if filter.trim()}<p class="small muted">No matching models.</p>{/if}
    {/each}
  </div>
  {#if sizes.length > 1}
    <label class="lbl" for={`mc-${scope}`}>Context</label>
    <select id={`mc-${scope}`} class="input" value={own ? chosen?.id : shownId} onchange={(e) => pick((e.currentTarget as HTMLSelectElement).value)}>
      {#each sizes as m (m.id)}<option value={m.id}>{size(m)}</option>{/each}
    </select>
  {/if}
  {#if chosen}
    <ul class="caps" aria-label={`What ${baseLabel(chosen)} can do`}>
      {#if chosen.reasoning_mode === 'effort' && (chosen.reasoning_levels?.length ?? 0) > 0}<li>Configurable effort</li>{:else if chosen.reasoning_mode === 'toggle' || chosen.reasoning}<li>Thinking mode</li>{/if}
      {#if chosen.vision}<li>Reads pictures</li>{/if}
      {#if chosen.context && sizes.length < 2}<li>{k(chosen.context)} context</li>{/if}
      {#if chosen.memory_gib}<li>About {Math.round(chosen.memory_gib)} GB of memory</li>{/if}
      <li class:no={chosen.state === 'unavailable'}>{chosen.state === 'loaded' ? 'Loaded' : chosen.state === 'loading' ? 'Loading' : chosen.state === 'unloaded' ? 'Loads on first use' : 'Unavailable now'}</li>
    </ul>
  {/if}
  {#if note}<p class="small err">{note}</p>{/if}
  {#if liveModel && chosen && liveModel !== chosen.label}<p class="small">The work running now keeps using {liveModel}. Your choice applies to the next run.</p>{/if}
  {#if scope === 'conversation'}<p class="small muted">Acts as the primary agent and orchestrator; subagents use this model by default.</p>{/if}
  {#if err}<p class="small err" role="alert">{err}</p>{/if}
</div>

<style>
  .mp { display: grid; gap: 6px; min-width: 260px; }
  .lbl { font-size: 13px; color: var(--fg-2); }
  .mf { min-height: 30px; font-size: 13px; padding: 3px 8px; }
  select { min-height: 30px; font-size: 13px; padding: 2px 6px; }
  .rg { display: grid; gap: 2px; max-height: 240px; overflow-y: auto; overscroll-behavior: contain; }
  .row { all: unset; box-sizing: border-box; display: flex; align-items: center; gap: 8px; width: 100%; min-height: 36px; padding: 6px 8px; border-radius: var(--radius-sm); cursor: pointer; font-size: 14px; color: var(--fg); }
  .row:hover:not(:disabled) { background: var(--hover); }
  .row.on { background: var(--bg-2); }
  .row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .row[aria-disabled='true'] { cursor: progress; opacity: 0.7; }
  .lg { flex: none; display: grid; place-items: center; width: 18px; height: 18px; }
  /* a long name is cut with "…"; "(unavailable now)" is never cut */
  .nm { flex: 1; min-width: 0; display: flex; align-items: baseline; gap: 6px; white-space: nowrap; }
  .tn { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
  .unav { flex: none; color: var(--fg-muted); }
  .rtag { flex: none; font-size: 11px; color: var(--fg-muted); background: var(--bg-2); border: 1px solid var(--border); padding: 0 5px; border-radius: 999px; line-height: 16px; }
  .ck { flex: none; width: 15px; display: grid; color: var(--fg); }
  @media (pointer: coarse) { .row { min-height: 44px; } }
  .caps { list-style: none; margin: 0; padding: 0; display: flex; flex-wrap: wrap; gap: 4px 12px; font-size: 12px; color: var(--fg-2); }
  .caps .no { color: var(--fg-muted); }
  p { margin: 0; }
</style>
