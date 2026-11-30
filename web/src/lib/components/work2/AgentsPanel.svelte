<script lang="ts">
  // The Agents section of the list: the run's agents by name and state. Picking one opens its chat in the main column; on a
  // phone the panel's sheet closes so that chat is visible.
  import AgentTree from './AgentTree.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import type { RunFold } from '$lib/work2/fold';
  import { closePanel, openAgent, panel } from '$lib/work2/panel.svelte';
  import { openedAgent } from '$lib/work2/sidebar.ts';

  let { f, chatRun = null }: { f: RunFold; chatRun?: RunFold | null } = $props();
  // a row is highlighted only while its chat is open in the main column: a nested helper of the run in view (never the orchestrator)
  const sel = $derived(openedAgent(f.run.id, chatRun, panel.agent));
  function pick(id: string) {
    openAgent(f.run.id, id);
    if (matchMedia('(max-width: 899px)').matches) closePanel();
  }
</script>

<section class="ap" data-section="agents" aria-labelledby="sb-agents">
  <!-- the same heading as the other sections of the list, but not a button: Agents has no full view of its own -->
  <div class="hd"><h2 id="sb-agents"><span class="sec"><Icon name="network" size={14} />Agents</span></h2></div>
  <div class="tree"><AgentTree {f} selected={sel} onselect={pick} /></div>
</section>

<style>
  .hd { display: flex; align-items: center; justify-content: space-between; gap: 8px; min-width: 0; min-height: 36px; padding: 4px 10px 0 12px; }
  h2 { display: flex; align-items: center; min-width: 0; margin: 0; font-size: 13px; font-weight: 600; color: var(--fg-2); }
  /* the same box and icon size as the list's section buttons (SidebarList.svelte), without the button's pointer or hover */
  .sec { box-sizing: border-box; max-width: 100%; min-width: 0; display: inline-flex; align-items: center; gap: 6px; min-height: 32px; padding: 0 6px; margin-left: -6px; font: inherit; font-weight: 600; color: var(--fg-2); }
  .sec :global(svg) { flex: none; }
  .tree { padding: 0 6px; }
</style>
