<script lang="ts">
  // Live streaming view for an active agent: streams user-facing Markdown text at full conversation width, collapsible
  // real provider reasoning ("Thinking…") ONLY when genuine reasoning deltas arrive, and concise operational status.
  import Icon from '$lib/components/Icon.svelte';
  import StreamText from '$lib/components/StreamText.svelte';
  import StatusMark from './StatusMark.svelte';
  import { overseeText, partialArgs } from '$lib/work2/doing';
  import { agentActivityLabel } from '$lib/work2/activity';
  import { agentActive, agentName, runningCall, type AgentView, type RunFold } from '$lib/work2/fold';
  import { site, toolTitle } from '$lib/work2/format';
  import type { Cite } from '$lib/markdown';

  let { f, a }: { f: RunFold; a: AgentView } = $props();

  let showThinking = $state(false);
  const liveReasoning = $derived(a.live.reasoning.trim());
  const draft = $derived(a.live.draft ? toolTitle(a.live.draft.tool, partialArgs(a.live.draft.args).args) : '');
  const cites = $derived<Cite[]>(f.sources.filter((s) => s.n && s.url).map((s) => ({ n: s.n!, url: s.url, title: s.title, site: site(s.url) })));
  const quiet = $derived(!a.live.text.trim() && !draft);
  const kids = $derived(f.order.map((id) => f.agents[id]).filter((x) => x && x.parent_agent_id === a.id && agentActive(x)));
  const oversee = $derived(!a.parent_agent_id && a.status === 'waiting_children');
  const line = $derived.by(() => {
    if (oversee) return overseeText(kids.map((x) => agentName(x)));
    if (!quiet || runningCall(f, a) || ['paused', 'cancelling', 'waiting_approval'].includes(a.status)) return '';
    if (liveReasoning && !a.live.status) return '';
    return agentActivityLabel(f, a);
  });
</script>

{#if liveReasoning}
  <div class="think" data-testid="live-thinking">
    <button type="button" class="think-btn" aria-expanded={showThinking} onclick={() => (showThinking = !showThinking)}>
      <span class="think-dot" aria-hidden="true"></span>
      <span>Thinking…</span>
      <span class="chev" class:shut={!showThinking} aria-hidden="true"><Icon name="chevdown" size={12} /></span>
    </button>
    {#if showThinking}
      <div class="think-body">{liveReasoning}</div>
    {/if}
  </div>
{/if}

{#key `${a.id}:${a.stepTs}:${a.live.call}`}
  {#if a.live.text.trim()}<div class="words" aria-busy="true" data-testid="live-text"><StreamText text={a.live.text} {cites} /></div>{/if}
{/key}
{#if draft}<p class="line quiet" data-testid="live-draft"><StatusMark status="running" bare label="Preparing action" /><span class="t">{draft}</span></p>
{:else if line}<p class="line quiet" data-testid="live-line"><StatusMark status={a.status} bare /><span class="t">{line}</span></p>{/if}

<style>
  .think { margin: 2px 0 6px; min-width: 0; }
  .think-btn {
    all: unset;
    box-sizing: border-box;
    display: inline-flex;
    align-items: center;
    gap: 7px;
    min-height: 26px;
    padding: 2px 6px 2px 0;
    border-radius: var(--radius-sm);
    cursor: pointer;
    font-size: 13px;
    color: var(--fg-muted);
    transition: color var(--fast) var(--ease);
  }
  .think-btn:hover { color: var(--fg); }
  .think-btn:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .think-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--info); flex: none; }
  @media (prefers-reduced-motion: no-preference) {
    .think-dot { animation: thinkpulse 1.1s ease-in-out infinite; }
    @keyframes thinkpulse { 50% { opacity: 0.3; } }
  }
  .chev { display: grid; color: var(--fg-muted); transition: transform var(--fast) var(--ease); }
  .chev.shut { transform: rotate(-90deg); }
  .think-body {
    margin: 2px 0 6px 3px;
    padding: 4px 0 4px 12px;
    border-left: 1.5px solid var(--border);
    font-size: 13px;
    line-height: 1.5;
    color: var(--fg-muted);
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    max-height: 240px;
    overflow-y: auto;
  }
  .words { margin: 4px 0 8px; font-size: 15px; line-height: 1.65; color: var(--fg); min-width: 0; }
  .line { display: flex; align-items: center; gap: 8px; margin: 2px 0; min-height: 26px; font-size: 13px; color: var(--fg-muted); min-width: 0; }
  .quiet { color: var(--fg-muted); }
  .t { min-width: 0; overflow-wrap: anywhere; }
</style>
