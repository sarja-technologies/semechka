<script lang="ts">
  // The right panel's Agents tab: the agents of the run, by name and state. Picking one opens its chat in the main column
  // (its thoughts, words and tool calls are read there); on a phone the panel's sheet closes so that chat is visible.
  import AgentTree from './AgentTree.svelte';
  import type { RunFold } from '$lib/work2/fold';
  import { closePanel, openAgent, panel } from '$lib/work2/panel.svelte';

  let { f }: { f: RunFold | null } = $props();
  const sel = $derived(f && panel.agent && f.agents[panel.agent] ? panel.agent : null);
  function pick(id: string) {
    if (!f) return;
    openAgent(f.run.id, id);
    if (matchMedia('(max-width: 899px)').matches) closePanel();
  }
</script>

<div class="ap">
  {#if !f || !f.order.length}
    <p class="small muted pad">Agents appear here once the work starts.</p>
  {:else}
    <div class="treebox"><AgentTree {f} selected={sel} onselect={pick} /></div>
  {/if}
</div>

<style>
  .ap { display: flex; flex-direction: column; min-height: 0; flex: 1; overflow: auto; overscroll-behavior: contain; position: relative; }
  .pad { margin: 12px; }
  .treebox { padding: 6px 6px 8px; }
</style>
