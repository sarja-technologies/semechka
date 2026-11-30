<script lang="ts">
  // The run's agents as a tree: each one's name and its state in words. Nothing else (no thoughts, no activity): what an agent
  // thinks and does is read in its chat, which opens when one is picked.
  import StatusMark from './StatusMark.svelte';
  import { agentName, tree, type RunFold, type Tree } from '$lib/work2/fold';
  let { f, selected = null, onselect }: { f: RunFold; selected?: string | null; onselect: (id: string) => void } = $props();
  const t = $derived(tree(f));
</script>

{#snippet rows(list: Tree, depth: number)}
  {#each list as { a, kids } (a.id)}
    <li role="treeitem" aria-selected={selected === a.id} aria-expanded={kids.length ? true : undefined}>
      <button type="button" class="row" class:on={selected === a.id} style:--d={depth} onclick={() => onselect(a.id)} data-agent={a.id}>
        <span class="name" title={agentName(a)}>{agentName(a)}</span>
        <StatusMark status={a.status} />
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
  .row { all: unset; box-sizing: border-box; display: flex; align-items: center; justify-content: space-between; gap: 8px; width: 100%;
    min-height: 32px; padding: 4px 8px 4px calc(8px + var(--d) * 16px); border-radius: var(--radius-sm); cursor: pointer; font-size: 13px; color: var(--fg-2); }
  .row:hover { background: var(--hover); color: var(--fg); }
  /* the open row: the accent faintly mixed into the right panel (8%, as in RunningAgents) and a bolder name; hover keeps it */
  .row.on, .row.on:hover { background: color-mix(in srgb, var(--accent) 8%, var(--bg)); color: var(--fg); }
  .row.on .name { font-weight: 600; }
  .row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .name { color: var(--fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
  @media (pointer: coarse) { .row { min-height: 44px; } }
</style>
