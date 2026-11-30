<script lang="ts">
  // The run's agents as a tree: each one's name and state, and what a working one does now, from its own words (once a
  // second, so it can be read). Selecting an agent shows it in full below, live, so its own line is not repeated here.
  import { untrack } from 'svelte';
  import { panel } from '$lib/work2/panel.svelte';
  import StatusMark from './StatusMark.svelte';
  import { agentActive, agentName, doingNow, isDone, tree, type RunFold, type Tree } from '$lib/work2/fold';
  let { f, selected = null, onselect, now }: { f: RunFold; selected?: string | null; onselect: (id: string) => void; now: number } = $props();
  const t = $derived(tree(f));
  const says = $derived.by(() => { void now; const th = panel.thinking; return untrack(() => Object.fromEntries(f.order.map((id) => [id, doingNow(f, f.agents[id], th, th)]))); });
</script>

{#snippet rows(list: Tree, depth: number)}
  {#each list as { a, kids } (a.id)}
    <li role="treeitem" aria-selected={selected === a.id} aria-expanded={kids.length ? true : undefined}>
      <button type="button" class="row" class:on={selected === a.id} style:--d={depth} onclick={() => onselect(a.id)} data-agent={a.id}>
        <StatusMark status={a.status} bare />
        <span class="name" title={agentName(a)}>{agentName(a)}</span>
        {#if selected !== a.id && agentActive(a) && !isDone(f)}<span class="now" data-testid="agent-now">{says[a.id] ?? doingNow(f, a, panel.thinking, panel.thinking)}</span>{/if}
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
  .row { all: unset; box-sizing: border-box; display: grid; grid-template-columns: 14px minmax(0, 1fr); align-items: center; gap: 8px; width: 100%;
    min-height: 30px; padding: 4px 8px 4px calc(8px + var(--d) * 16px); border-radius: var(--radius-sm); cursor: pointer; font-size: 13px; color: var(--fg-2); }
  .row:hover { background: var(--hover); color: var(--fg); }
  .row.on { background: var(--selected); color: var(--fg); }
  .row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .name { color: var(--fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .now { grid-column: 2 / -1; font-size: 12.5px; line-height: 1.4; color: var(--fg-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  @media (pointer: coarse) { .row { min-height: 40px; } }
</style>
