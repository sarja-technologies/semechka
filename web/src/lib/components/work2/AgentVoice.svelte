<script lang="ts">
  // One helper in the conversation while it works: its name (opens it in full beside the conversation) and what it thinks
  // and says, as it streams. Its newest steps are here, without its tool calls. It follows the newest line until the reader
  // scrolls up in it.
  import { tick } from 'svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import LiveTurn from './LiveTurn.svelte';
  import StatusMark from './StatusMark.svelte';
  import StepReasoning from './StepReasoning.svelte';
  import { agentName, type AgentView, type RunFold } from '$lib/work2/fold';
  import { showTab } from '$lib/work2/panel.svelte';
  import type { ConvView } from '$lib/work2/conv.svelte';
  let { view, f, a }: { view: ConvView; f: RunFold; a: AgentView } = $props();

  const STEPS = 3;
  const steps = $derived(a.items.filter((it) => it.k === 'step').slice(-STEPS));
  let box: HTMLElement | undefined = $state();
  let pinned = true;
  function onScroll() { if (box) pinned = box.scrollHeight - box.scrollTop - box.clientHeight < 40; }
  // (streamed text is drawn on the next frame, so this scrolls after it)
  $effect(() => { void a; void steps; if (pinned) tick().then(() => requestAnimationFrame(() => { if (pinned) box?.scrollTo({ top: box.scrollHeight }); })); });
</script>

<section class="av" data-testid="helper" data-helper={a.id}>
  <button type="button" class="name" onclick={() => showTab('agents', { agent: a.id, run: f.run.id })} title="Open this agent">
    <StatusMark status={a.status} bare /><span class="t">{agentName(a)}</span>
  </button>
  <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
  <div class="box" bind:this={box} onscroll={onScroll} role="region" tabindex="0" aria-label={`What ${agentName(a)} thinks and says`}>
    {#each steps as it (it.key)}
      {#if it.k === 'step'}
        <div class="step">
          {#if it.has_reasoning || it.reasoning}<StepReasoning {view} rid={f.run.id} aid={it.agent_id} n={it.n} text={it.reasoning ?? ''} partial={!!it.partial} />{/if}
          {#if it.text.trim()}<Markdown text={it.text} />{/if}
        </div>
      {/if}
    {/each}
    <LiveTurn {f} {a} />
  </div>
</section>

<style>
  .av { margin: 12px 0 0; min-width: 0; }
  .name { all: unset; box-sizing: border-box; display: inline-flex; align-items: center; gap: 8px; max-width: 100%; min-height: 28px; padding: 0 6px; border-radius: var(--radius-sm); cursor: pointer; font-size: 14px; font-weight: 600; color: var(--fg); }
  .name:hover { background: var(--hover); }
  .name:focus-visible, .box:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; border-radius: var(--radius-sm); }
  .t { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
  .box { max-height: 260px; overflow: hidden auto; padding: 0 6px 4px 21px; font-size: 14px; min-width: 0; }
  .step { margin: 4px 0 8px; min-width: 0; }
  .box :global(.words) { margin-left: 0; }
  @media (pointer: coarse) { .name { min-height: 40px; } }
</style>
