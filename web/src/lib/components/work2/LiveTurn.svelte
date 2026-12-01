<script lang="ts">
  // Live streaming view for an active agent: streams user-facing text and concise operational status without ever exposing
  // private chain-of-thought.
  import StreamText from '$lib/components/StreamText.svelte';
  import StatusMark from './StatusMark.svelte';
  import { overseeText, partialArgs } from '$lib/work2/doing';
  import { agentActivityLabel } from '$lib/work2/activity';
  import { agentActive, agentName, runningCall, type AgentView, type RunFold } from '$lib/work2/fold';
  import { site, toolTitle } from '$lib/work2/format';
  import type { Cite } from '$lib/markdown';

  let { f, a }: { f: RunFold; a: AgentView } = $props();

  const draft = $derived(a.live.draft ? toolTitle(a.live.draft.tool, partialArgs(a.live.draft.args).args) : '');
  const cites = $derived<Cite[]>(f.sources.filter((s) => s.n && s.url).map((s) => ({ n: s.n!, url: s.url, title: s.title, site: site(s.url) })));
  const quiet = $derived(!a.live.text.trim() && !draft);
  const kids = $derived(f.order.map((id) => f.agents[id]).filter((x) => x && x.parent_agent_id === a.id && agentActive(x)));
  const oversee = $derived(!a.parent_agent_id && a.status === 'waiting_children');
  const line = $derived(
    oversee
      ? overseeText(kids.map((x) => agentName(x)))
      : quiet && !runningCall(f, a) && !['paused', 'cancelling', 'waiting_approval'].includes(a.status)
        ? agentActivityLabel(f, a)
        : ''
  );
</script>

{#key `${a.id}:${a.stepTs}:${a.live.call}`}
  {#if a.live.text.trim()}<div class="words" aria-busy="true" data-testid="live-text"><StreamText text={a.live.text} {cites} /></div>{/if}
{/key}
{#if draft}<p class="line quiet" data-testid="live-draft"><StatusMark status="running" bare label="Preparing action" /><span class="t">{draft}</span></p>
{:else if line}<p class="line quiet" data-testid="live-line"><StatusMark status={a.status} bare /><span class="t">{line}</span></p>{/if}

<style>
  .words { margin: 4px 0 8px 6px; font-size: 14.5px; min-width: 0; }
  .line { display: flex; align-items: center; gap: 8px; margin: 0; min-height: 28px; font-size: 13px; color: var(--fg-2); min-width: 0; }
  .quiet { color: var(--fg-2); }
  .t { min-width: 0; overflow-wrap: anywhere; }
</style>
