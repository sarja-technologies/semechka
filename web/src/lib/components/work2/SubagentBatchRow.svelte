<script lang="ts">
  // Chronological inline subagent lifecycle batch row:
  // `[<AgentIcon/>...] Timeline research, Human impact, and Strategic context started working` or `... finished`
  import AgentIcon from './AgentIcon.svelte';

  export type SubagentBatchItem = {
    agentId: string;
    name: string;
    role: string;
    iconKey: number | null;
    status: string;
  };

  let {
    phase,
    agents,
    onopen
  }: {
    phase: 'started' | 'finished';
    agents: SubagentBatchItem[];
    onopen: (agentId: string) => void;
  } = $props();

  const verb = $derived.by(() => {
    if (phase === 'started') return 'started working';
    if (agents.length === 1) {
      const st = (agents[0].status || '').toLowerCase();
      if (st === 'failed') return 'failed';
      if (st === 'cancelled') return 'stopped';
    }
    const failedCount = agents.filter((a) => (a.status || '').toLowerCase() === 'failed').length;
    return failedCount > 0 ? `finished (${failedCount} failed)` : 'finished';
  });
</script>

{#if agents.length}
  <div class="sb" data-testid="subagent-batch" data-phase={phase}>
    <span class="icons" aria-hidden="true">
      {#each agents.slice(0, 6) as ag (ag.agentId)}
        <AgentIcon agentId={ag.agentId} iconKey={ag.iconKey} size={13} />
      {/each}
    </span>
    <span class="text">
      {#each agents as ag, i (ag.agentId)}
        {#if i > 0}
          {#if agents.length === 2}<span class="sep"> and </span>
          {:else if i === agents.length - 1}<span class="sep">, and </span>
          {:else}<span class="sep">, </span>{/if}
        {/if}
        <button
          type="button"
          class="ag"
          onclick={() => onopen(ag.agentId)}
          title={`Inspect ${ag.name}`}
        >{ag.name}</button>
      {/each}
      <span class="verb"> {verb}</span>
    </span>
  </div>
{/if}

<style>
  .sb {
    display: flex;
    align-items: flex-start;
    gap: 8px;
    padding: 4px 0;
    min-height: 26px;
    font-size: 13px;
    line-height: 1.45;
    color: var(--fg-muted);
    min-width: 0;
  }
  .icons {
    display: inline-flex;
    align-items: center;
    gap: 3px;
    flex: none;
    height: 19px;
  }
  .text {
    min-width: 0;
    overflow-wrap: anywhere;
  }
  .ag {
    all: unset;
    cursor: pointer;
    color: var(--fg-muted);
    font-weight: 500;
    border-radius: 3px;
    transition: color var(--fast) var(--ease);
  }
  .ag:hover {
    color: var(--fg);
    text-decoration: underline;
    text-underline-offset: 2px;
  }
  .ag:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 1px;
  }
  .sep, .verb {
    color: var(--fg-muted);
  }
</style>
