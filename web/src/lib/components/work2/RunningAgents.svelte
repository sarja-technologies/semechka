<script lang="ts">
  // Every agent that works now, in all of the person's conversations: its name and its state in words, the same words as the
  // panel's list (GET /runs?active=1, read again every few seconds while something runs). Nothing here shows thoughts, words or
  // activity: those are in the agent's chat, which opens when its row is picked. Nothing is listed when nothing runs.
  import { goto } from '$app/navigation';
  import StatusMark from './StatusMark.svelte';
  import { agentName } from '$lib/work2/fold';
  import { askFor, openAgent, panel } from '$lib/work2/panel.svelte';
  import { loadActive, selectProfile, w2 } from '$lib/work2/store.svelte';
  import type { AgentRec, RunRec } from '$lib/work2/types';
  import { plainTitle } from '$lib/mdfix';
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

  const titleOf = (r: RunRec) => plainTitle(w2.conversations.find((c) => c.id === r.conversation_id)?.title || r.title) || 'Untitled';
  async function open(r: RunRec, a: AgentRec) {
    onpick();
    if (r.conversation_id === activeId) { openAgent(r.id, a.id); return; }
    askFor(r.conversation_id, a.id, r.id);
    if (r.profile_id && r.profile_id !== w2.profileId) await selectProfile(r.profile_id);
    await goto(`/work/c/${r.conversation_id}`);
  }
</script>

{#if runs.length}
  <section class="ra" aria-labelledby="wk-running">
    <h2 id="wk-running">Running agents</h2>
    <div data-testid="running-agents">
      {#each runs as r (r.id)}
        {#if runs.length > 1 || r.conversation_id !== activeId}<p class="conv" title={titleOf(r)}>{titleOf(r)}</p>{/if}
        <ul>
          {#each r.agents ?? [] as a (a.id)}
            {@const on = r.conversation_id === activeId && panel.agent === a.id}
            <li><button type="button" class="ci row" class:on class:kid={!!a.parent_agent_id} aria-current={on ? 'true' : undefined} onclick={() => open(r, a)} data-running={a.id}>
              <span class="who">{agentName(a)}</span>
              <span class="state"><StatusMark status={a.status} /></span>
            </button></li>
          {/each}
        </ul>
      {/each}
    </div>
  </section>
{/if}

<style>
  h2 { font-size: 12px; font-weight: 500; color: var(--fg-muted); margin: 12px 8px 4px; }
  ul { list-style: none; margin: 0; padding: 0; }
  .conv { margin: 6px 8px 2px; font-size: 13px; color: var(--fg-2); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  /* a name and its status share a line when both fit; otherwise the status wraps under the name (the name is only cut when it is wider than the row) */
  .row { all: unset; box-sizing: border-box; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 2px 8px; width: 100%; min-height: 32px; padding: 5px 8px; border-radius: var(--radius-sm); cursor: pointer; }
  .row.kid { padding-left: 22px; }
  .row:hover { background: var(--hover); }
  /* the open row: the accent faintly mixed into the sidebar (8%, so every status colour keeps 4.5:1 on it) and a bolder name; hover keeps it */
  .row.on, .row.on:hover { background: color-mix(in srgb, var(--accent) 8%, var(--sidebar-bg)); }
  .row.on .who { font-weight: 600; }
  .row:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .who { font-size: 14px; color: var(--fg); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; max-width: 100%; }
  .state { flex: none; }
  @media (pointer: coarse) { .row { min-height: 44px; } }
</style>
