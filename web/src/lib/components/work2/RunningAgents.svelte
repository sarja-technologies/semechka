<script lang="ts">
  // Every agent that works now, in all of the person's conversations: who it is and what it does (GET /runs?active=1, read
  // again every few seconds while something runs). Picking one opens its conversation with that agent in the panel, where its
  // thoughts, words and tool calls stream. Nothing is listed when nothing runs.
  import { goto } from '$app/navigation';
  import StatusMark from './StatusMark.svelte';
  import { doingText } from '$lib/work2/doing';
  import { agentActive, agentName } from '$lib/work2/fold';
  import { askFor, panel, showTab } from '$lib/work2/panel.svelte';
  import { loadActive, selectProfile, w2 } from '$lib/work2/store.svelte';
  import type { AgentRec, RunRec } from '$lib/work2/types';
  let { activeId = null, onpick }: { activeId?: string | null; onpick: () => void } = $props();

  const runs = $derived(w2.active.filter((r) => r.agents?.length));
  const any = $derived(w2.active.length > 0);
  let reading = false;
  $effect(() => {
    const t = setInterval(async () => {
      if (document.hidden || reading) return;
      reading = true;
      try { await loadActive(); } finally { reading = false; }
    }, any ? 2500 : 15000);
    return () => clearInterval(t);
  });

  const titleOf = (r: RunRec) => w2.conversations.find((c) => c.id === r.conversation_id)?.title || r.title || 'Untitled';
  const helpers = (r: RunRec, a: AgentRec) => (r.agents ?? []).filter((x) => x.parent_agent_id === a.id && agentActive(x)).length;
  async function open(r: RunRec, a: AgentRec) {
    onpick();
    if (r.conversation_id === activeId) { showTab('agents', { agent: a.id, run: r.id }); return; }
    askFor(r.conversation_id, a.id, r.id);
    if (r.profile_id && r.profile_id !== w2.profileId) await selectProfile(r.profile_id);
    await goto(`/work/c/${r.conversation_id}`);
  }
</script>

{#if runs.length}
  <section class="ra" aria-labelledby="wk-running" data-testid="running-agents">
    <h2 id="wk-running">Running agents</h2>
    {#each runs as r (r.id)}
      {#if runs.length > 1 || r.conversation_id !== activeId}<p class="conv" title={titleOf(r)}>{titleOf(r)}</p>{/if}
      <ul>
        {#each r.agents ?? [] as a (a.id)}
          {@const now = doingText(a.status, a.doing ?? {}, helpers(r, a), panel.thinking)}
          {@const on = r.conversation_id === activeId && panel.open && panel.tab === 'agents' && panel.agent === a.id}
          <li><button type="button" class="ci row" class:on class:kid={!!a.parent_agent_id} aria-current={on ? 'true' : undefined} onclick={() => open(r, a)} data-running={a.id}>
            <span class="mark"><StatusMark status={a.status} bare /></span>
            <span class="who">{agentName(a)}</span>
            <span class="now" title={now}>{now}</span>
          </button></li>
        {/each}
      </ul>
    {/each}
  </section>
{/if}

<style>
  h2 { font-size: 12px; font-weight: 500; color: var(--fg-muted); margin: 12px 8px 4px; }
  ul { list-style: none; margin: 0; padding: 0; }
  .conv { margin: 6px 8px 2px; font-size: 13px; color: var(--fg-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .row { all: unset; box-sizing: border-box; display: grid; grid-template-columns: 14px minmax(0, 1fr); column-gap: 8px; align-items: center; width: 100%; padding: 5px 8px; border-radius: var(--radius-sm); cursor: pointer; }
  .row.kid { padding-left: 22px; }
  .row:hover { background: var(--hover); } .row.on { background: var(--selected); }
  .row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .mark { display: grid; }
  .who { font-size: 14px; color: var(--fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .now { grid-column: 2; font-size: 12.5px; line-height: 1.4; color: var(--fg-muted); overflow: hidden; overflow-wrap: anywhere; display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; line-clamp: 2; }
</style>
