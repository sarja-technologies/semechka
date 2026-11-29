<script lang="ts">
  // The run's agents as a tree: who (role and objective), which model, the state, and the real counters (tokens, time).
  // Selecting an agent focuses it: its live output streams into the Agents panel.
  import StatusMark from './StatusMark.svelte';
  import { tree, roleLabel, tokens, type RunFold, type Tree } from '$lib/work2/fold';
  import { duration, elapsed, tokensText } from '$lib/work2/format';
  import { modelLabel } from '$lib/work2/store.svelte';
  let { f, selected = null, onselect, now }: { f: RunFold; selected?: string | null; onselect: (id: string) => void; now: number } = $props();
  const t = $derived(tree(f));
  function time(a: Tree[number]['a']) {
    const ms = a.used_wall_ms ?? elapsed(a.started_at, a.finished_at, now);
    return ms != null ? duration(ms) : '';
  }
</script>

{#snippet rows(list: Tree, depth: number)}
  {#each list as { a, kids } (a.id)}
    <li role="treeitem" aria-selected={selected === a.id} aria-expanded={kids.length ? true : undefined}>
      <button type="button" class="row" class:on={selected === a.id} style:--d={depth} onclick={() => onselect(a.id)} data-agent={a.id}>
        <StatusMark status={a.status} bare />
        <span class="role">{roleLabel(a.role)}</span>
        <span class="obj" title={a.title ?? ''}>{a.title ?? ''}</span>
        <span class="meta">
          {#if a.model_id || a.model_label}<span class="mdl" title="Model">{a.model_label ?? modelLabel(a.model_id)}</span>{/if}
          {#if tokens(a)}<span title={`${a.used_tokens_in ?? 0} in, ${a.used_tokens_out ?? 0} out`}>{tokensText(tokens(a))} tok</span>{/if}
          {#if time(a)}<span>{time(a)}</span>{/if}
        </span>
      </button>
      {#if kids.length}<ul role="group">{@render rows(kids, depth + 1)}</ul>{/if}
    </li>
  {/each}
{/snippet}

{#if t.length}
  <ul class="tree" role="tree" aria-label="Agents of this run">{@render rows(t, 0)}</ul>
{/if}

<style>
  ul { list-style: none; margin: 0; padding: 0; }
  .tree { display: grid; gap: 1px; }
  .row { all: unset; box-sizing: border-box; display: grid; grid-template-columns: 14px max-content minmax(0, 1fr) auto; align-items: center; gap: 8px; width: 100%;
    min-height: 30px; padding: 0 8px 0 calc(8px + var(--d) * 16px); border-radius: var(--radius-sm); cursor: pointer; font-size: 13px; color: var(--fg-2); }
  .row:hover { background: var(--hover); color: var(--fg); }
  .row.on { background: var(--selected); color: var(--fg); }
  .row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .role { font-weight: 600; color: var(--fg); white-space: nowrap; }
  .obj { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .meta { display: inline-flex; gap: 10px; color: var(--fg-muted); font-size: 12px; font-variant-numeric: tabular-nums; white-space: nowrap; }
  .mdl { max-width: 14ch; overflow: hidden; text-overflow: ellipsis; }
  @media (max-width: 560px) { .mdl { display: none; } }
  @media (pointer: coarse) { .row { min-height: 40px; } }
</style>
