<script lang="ts">
  // Clean model picker for Work: compact accessible radiogroup of models with SVG ModelIcon, active check,
  // search when > 6 models, concise context selector, and optional metadata tucked behind "Show details" (gated by ui.model_meta).
  import Icon from '$lib/components/Icon.svelte';
  import Select from '$lib/components/ui/Select.svelte';
  import ModelIcon from '$lib/components/chat/ModelIcon.svelte';
  import { app } from '$lib/session.svelte';
  import type { ModelPrefs, ModelRec } from '$lib/work2/types';
  import { CONTEXT_LABEL, CONTEXT_ORDER, baseKey, baseLabel, modelIcon, modelOf, w2 } from '$lib/work2/store.svelte';
  import * as S from '$lib/work2/setting';
  import { moveRadio } from './radiokeys';

  let { overrides = {}, shownId = '', inheritedId = '', inheritedLine = '', note = '', liveModel = '', onchange, scope = 'conversation' }:
    {
      overrides?: ModelPrefs | null;
      shownId?: string;
      inheritedId?: string;
      inheritedLine?: string;
      note?: string;
      liveModel?: string;
      onchange: (next: ModelPrefs) => Promise<boolean | void>;
      scope?: 'conversation' | 'project' | 'profile';
    } = $props();

  let filter = $state('');
  let showDetails = $state(false);
  const allowMeta = $derived(app.me?.ui?.ui?.model_meta !== false);
  const usable = $derived(w2.models.filter((m) => m.work_ready));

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

  let busy = $state(false), err = $state('');
  async function pick(id: string) {
    if (busy) return;
    busy = true; err = '';
    const next: ModelPrefs = { ...(overrides ?? {}) };
    if (id) next.orchestrator = id; else delete next.orchestrator;
    try { if ((await onchange(next)) === false) err = 'Not saved.'; }
    catch { err = 'Not saved.'; }
    finally { busy = false; }
  }

  function pickModel(key: string) {
    if (busy || (key === activeKey && (key || !own))) return;
    if (!key) return pick('');
    const list = groups.find((g) => g.key === key)?.list ?? [];
    const same = own ? list.find((m) => (m.context_profile ?? '') === (chosen?.context_profile ?? '')) : undefined;
    return pick((same ?? list[0])?.id ?? '');
  }

  const k = (n: number) => (n >= 1_000_000 ? `${Math.round(n / 100_000) / 10}M` : `${Math.round(n / 1024)}K`);
  const sizeLabel = (m: ModelRec) => `${CONTEXT_LABEL[m.context_profile ?? ''] ?? m.context_profile}${m.context ? ` · ${k(m.context)}` : ''}`;
  const giveBack = $derived(inheritedLine || S.compactInheritLabel(scope === 'conversation' ? 'profile' : null));
  const selKey = $derived(own && chosen ? baseKey(chosen) : '');
  const keys = $derived(['', ...groups.map((g) => g.key)]);
  const activeKey = $derived(keys.includes(selKey) ? selKey : '');
  const inheritedName = $derived(modelOf(inheritedId) ? baseLabel(modelOf(inheritedId)!) : '');

  const metaItems = $derived.by(() => {
    if (!chosen || !showDetails || !allowMeta) return [];
    const out: string[] = [];
    if (chosen.reasoning_mode === 'effort' && (chosen.reasoning_levels?.length ?? 0) > 0) out.push('Configurable effort');
    else if (chosen.reasoning_mode === 'toggle' || chosen.reasoning) out.push('Thinking');
    if (chosen.vision) out.push('Vision');
    if (chosen.context) out.push(`${k(chosen.context)} context`);
    if (chosen.memory_gib) out.push(`${Math.round(chosen.memory_gib)} GB`);
    out.push(chosen.state === 'loaded' ? 'Ready' : chosen.state === 'loading' ? 'Loading' : chosen.state === 'unloaded' ? 'On demand' : 'Offline');
    return out;
  });
</script>

<div class="mp" data-testid="model-picker">
  {#if w2.modelsError}<p class="small err">{w2.modelsError}</p>{:else if !usable.length}<p class="small muted">No model on this server can run Work yet.</p>{/if}
  <span id={`mp-${scope}`} class="sr-only">Model</span>

  {#if groups.length > 6}
    <div class="mf-wrap">
      <Icon name="search" size={14} />
      <input type="search" class="mf" placeholder="Filter models…" aria-label="Filter models" bind:value={filter} />
    </div>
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
      {@const ctxChip = (g.list.length > 1 || showDetails) && m.context ? k(m.context) : ''}
      <button type="button" role="radio" aria-checked={on} aria-disabled={busy} class="row" class:on tabindex={on ? 0 : -1}
        onclick={() => pickModel(g.key)} title={baseLabel(m)}>
        <span class="lg"><ModelIcon icon={m.icon} label={baseLabel(m)} size={18} /></span>
        <span class="nm">
          <span class="tn">{baseLabel(m)}</span>
          {#if unavailable}
            <span class="tag off">Offline</span>
          {:else if ctxChip}
            <span class="tag">{ctxChip}</span>
          {/if}
        </span>
        <span class="ck">{#if on}<Icon name="check" size={15} />{/if}</span>
      </button>
    {:else}
      {#if filter.trim()}<p class="small muted pad-s">No matching models.</p>{/if}
    {/each}
  </div>

  {#if sizes.length > 1}
    <div class="ctx-row">
      <label class="lbl" for={`mc-${scope}`}>Context</label>
      <Select
        id={`mc-${scope}`}
        compact
        value={own ? chosen?.id ?? '' : shownId}
        options={sizes.map((m) => ({ value: m.id, label: sizeLabel(m) }))}
        onchange={(v) => pick(v)}
      />
    </div>
  {/if}

  {#if allowMeta && chosen}
    <div class="det-bar">
      <button type="button" class="det-tog" aria-expanded={showDetails} onclick={() => (showDetails = !showDetails)}>
        <span>{showDetails ? 'Hide details' : 'Show details'}</span>
        <Icon name={showDetails ? 'chevup' : 'chevdown'} size={12} />
      </button>
    </div>
    {#if showDetails && metaItems.length}
      <ul class="caps" aria-label={`Details for ${baseLabel(chosen)}`}>
        {#each metaItems as item (item)}
          <li>{item}</li>
        {/each}
      </ul>
    {/if}
  {/if}

  {#if note}<p class="small err">{note}</p>{/if}
  {#if liveModel && chosen && liveModel !== chosen.label}<p class="tiny muted">Active run keeps using {liveModel}; change applies next run.</p>{/if}
  {#if err}<p class="small err" role="alert">{err}</p>{/if}
</div>

<style>
  .mp { display: grid; gap: 6px; min-width: 256px; }
  .mf-wrap { display: flex; align-items: center; gap: 6px; padding: 0 8px; height: 30px; border-radius: var(--radius-sm); background: var(--bg-2); border: 1px solid var(--border); color: var(--fg-muted); }
  .mf { all: unset; flex: 1; min-width: 0; font-size: 13px; color: var(--fg); }
  .mf::placeholder { color: var(--fg-muted); }
  .rg { display: grid; gap: 1px; max-height: 240px; overflow-y: auto; overscroll-behavior: contain; }
  .row { all: unset; box-sizing: border-box; display: flex; align-items: center; gap: 8px; width: 100%; min-height: 34px; padding: 5px 8px; border-radius: var(--radius-sm); cursor: pointer; font-size: 13.5px; color: var(--fg); }
  .row:hover:not(:disabled) { background: var(--hover); }
  .row.on { background: var(--selected); }
  .row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .row[aria-disabled='true'] { cursor: progress; opacity: 0.7; }
  .lg { flex: none; display: grid; place-items: center; width: 18px; height: 18px; }
  .nm { flex: 1; min-width: 0; display: flex; align-items: center; gap: 6px; white-space: nowrap; }
  .tn { min-width: 0; overflow: hidden; text-overflow: ellipsis; }
  .tag { flex: none; font-size: 11px; color: var(--fg-muted); background: var(--bg-2); border: 1px solid var(--border); padding: 0 6px; border-radius: 999px; line-height: 17px; }
  .tag.off { color: var(--fg-muted); }
  .ck { flex: none; width: 15px; display: grid; color: var(--fg); }
  .ctx-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding-top: 4px; border-top: 1px solid var(--border); }
  .lbl { font-size: 12.5px; color: var(--fg-2); font-weight: 500; }
  .det-bar { display: flex; justify-content: flex-start; }
  .det-tog { all: unset; display: inline-flex; align-items: center; gap: 4px; font-size: 12px; color: var(--fg-muted); cursor: pointer; padding: 2px 4px; border-radius: var(--radius-sm); }
  .det-tog:hover { color: var(--fg); background: var(--hover); }
  .det-tog:focus-visible { outline: 2px solid var(--accent); }
  .caps { list-style: none; margin: 0; padding: 4px 6px; display: flex; flex-wrap: wrap; gap: 4px 10px; font-size: 11.5px; color: var(--fg-muted); background: var(--bg-2); border-radius: var(--radius-sm); }
  .pad-s { padding: 6px 8px; }
  @media (pointer: coarse) { .row { min-height: 44px; } }
  p { margin: 0; }
</style>
