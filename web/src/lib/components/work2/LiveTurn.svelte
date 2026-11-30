<script lang="ts">
  // What one agent is doing at this moment: its thought and its words as the model streams them, and the tool call it is
  // writing (a file's content appears as it is written). When nothing streams, one line says what it waits for. A tool call
  // that already runs has its own row above this.
  import StreamText from '$lib/components/StreamText.svelte';
  import StatusMark from './StatusMark.svelte';
  import { partialArgs } from '$lib/work2/doing';
  import { doingNow, runningCall, type AgentView, type RunFold } from '$lib/work2/fold';
  import { MAIN_ARG, toolTitle } from '$lib/work2/format';
  let { f, a }: { f: RunFold; a: AgentView } = $props();

  const SHOWN = 6000;   // characters of a call being written that stay on screen
  const draft = $derived.by(() => {
    const d = a.live.draft;
    if (!d) return null;
    const { args, key } = partialArgs(d.args);
    const body = key && key !== MAIN_ARG[d.tool] ? args[key] : '';
    return { title: toolTitle(d.tool, args), body: body.length > SHOWN ? body.slice(-SHOWN) : body };
  });
  const quiet = $derived(!a.live.reasoning && !a.live.text && !draft);
  // paused, stopping and waiting for approval are already said by the run's line and the approval itself
  const line = $derived(quiet && !runningCall(f, a) && !['paused', 'cancelling', 'waiting_approval'].includes(a.status) ? doingNow(f, a) : '');
  let pre: HTMLPreElement | undefined = $state();
  $effect(() => { void draft?.body; if (pre) pre.scrollTop = pre.scrollHeight; });
</script>

<!-- each model call of each agent gets its own text: a streamed block that is finished is never drawn again -->
{#key `${a.id}:${a.stepTs}:${a.live.call}`}
  {#if a.live.reasoning}<div class="words" aria-busy="true" data-testid="thinking"><StreamText text={a.live.reasoning} /></div>{/if}
  {#if a.live.text}<div class="words" aria-busy="true" data-testid="live-text"><StreamText text={a.live.text} /></div>{/if}
{/key}
{#if draft}
  <div class="draft" data-testid="live-draft">
    <p class="line"><StatusMark status="running" bare label="The model is writing this" /><span class="t">{draft.title}</span></p>
    {#if draft.body}
      <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
      <pre bind:this={pre} role="region" tabindex="0" aria-label={`${draft.title}, as the model writes it`}>{draft.body}</pre>
    {/if}
  </div>
{:else if line}<p class="line quiet" data-testid="live-line"><StatusMark status={a.status} bare /><span class="t">{line}</span></p>{/if}

<style>
  .words { margin: 4px 0 8px 6px; font-size: 14px; min-width: 0; }
  .draft { display: grid; gap: 6px; margin: 4px 0 8px; min-width: 0; }
  .line { display: flex; align-items: center; gap: 8px; margin: 0; min-height: 28px; font-size: 13px; color: var(--fg-2); min-width: 0; }
  .quiet { color: var(--fg-muted); }
  .t { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
  pre { margin: 0; padding: 8px 10px; border: 1px solid var(--border); border-radius: var(--radius-sm); font: 12px/1.55 var(--mono); color: var(--fg-2);
    white-space: pre-wrap; overflow-wrap: anywhere; max-height: 240px; overflow: auto; overscroll-behavior: contain; }
  pre:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
</style>
