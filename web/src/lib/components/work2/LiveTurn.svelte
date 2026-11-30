<script lang="ts">
  // What one agent is doing at this moment: its thought and its words as the model streams them. A tool call it is writing
  // is one line; when nothing streams, one line says what it waits for. A call that already runs is in the actions above this.
  import StreamText from '$lib/components/StreamText.svelte';
  import StatusMark from './StatusMark.svelte';
  import { partialArgs } from '$lib/work2/doing';
  import { doingNow, runningCall, type AgentView, type RunFold } from '$lib/work2/fold';
  import { toolTitle } from '$lib/work2/format';
  import { panel } from '$lib/work2/panel.svelte';
  // `status`: also one line for what it does when it says nothing (not when a list beside it says that)
  let { f, a, status = true }: { f: RunFold; a: AgentView; status?: boolean } = $props();

  const draft = $derived(a.live.draft ? toolTitle(a.live.draft.tool, partialArgs(a.live.draft.args).args) : '');
  const thought = $derived(panel.thinking ? a.live.reasoning : '');
  const quiet = $derived(!thought && !a.live.text && !draft);
  // paused, stopping and waiting for approval are already said by the run's line and the approval itself
  const line = $derived(quiet && !runningCall(f, a) && !['paused', 'cancelling', 'waiting_approval'].includes(a.status) ? doingNow(f, a, false, panel.thinking) : '');
</script>

<!-- each model call of each agent gets its own text: a streamed block that is finished is never drawn again -->
{#key `${a.id}:${a.stepTs}:${a.live.call}`}
  {#if thought}<div class="words" aria-busy="true" data-testid="thinking"><StreamText text={thought} /></div>{/if}
  {#if a.live.text}<div class="words" aria-busy="true" data-testid="live-text"><StreamText text={a.live.text} /></div>{/if}
{/key}
{#if !status}<!-- said by the list -->
{:else if draft}<p class="line quiet" data-testid="live-draft"><StatusMark status="running" bare label="The model is writing this" /><span class="t">{draft}</span></p>
{:else if line}<p class="line quiet" data-testid="live-line"><StatusMark status={a.status} bare /><span class="t">{line}</span></p>{/if}

<style>
  .words { margin: 4px 0 8px 6px; font-size: 14px; min-width: 0; }
  .line { display: flex; align-items: center; gap: 8px; margin: 0; min-height: 28px; font-size: 13px; color: var(--fg-2); min-width: 0; }
  .quiet { color: var(--fg-muted); }
  .t { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
</style>
