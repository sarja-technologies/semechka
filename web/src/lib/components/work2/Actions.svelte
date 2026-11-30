<script lang="ts">
  // What an agent did between two things it said: its tool calls as one quiet line that opens to each of them. A failed
  // call is named on the line; a call that needs the person has its own approval card.
  import Icon from '$lib/components/Icon.svelte';
  import StatusMark from './StatusMark.svelte';
  import ToolRow from './ToolRow.svelte';
  import type { ToolView } from '$lib/work2/fold';
  let { tools, who, onterminal }: { tools: ToolView[]; who?: (agentId: string) => string; onterminal?: () => void } = $props();
  let open = $state(false);
  const running = $derived(tools.some((t) => t.status === 'running' || t.status === 'approved'));
  const failed = $derived(tools.filter((t) => t.status === 'failed').length);
</script>

<div data-testid="actions">
  <button type="button" class="line" aria-expanded={open} onclick={() => (open = !open)}>
    <span class="chev" class:shut={!open} aria-hidden="true"><Icon name="chevdown" size={12} /></span>
    <span>{tools.length} action{tools.length === 1 ? '' : 's'}{failed ? `, ${failed} failed` : ''}</span>
    {#if running}<StatusMark status="running" bare />{/if}
  </button>
  <div class="list" hidden={!open}>
    {#each tools as t (t.id)}<ToolRow {t} who={who?.(t.agent_id) ?? ''} {onterminal} />{/each}
  </div>
</div>

<style>
  .line { all: unset; box-sizing: border-box; display: inline-flex; align-items: center; gap: 8px; min-height: 28px; padding: 0 6px; border-radius: var(--radius-sm); cursor: pointer; font-size: 13px; color: var(--fg-muted); }
  .line:hover { background: var(--hover); color: var(--fg); }
  .line:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .chev { display: grid; transition: transform var(--fast) var(--ease); } .chev.shut { transform: rotate(-90deg); }
  .list { padding-left: 12px; min-width: 0; }
  @media (pointer: coarse) { .line { min-height: 40px; } }
</style>
