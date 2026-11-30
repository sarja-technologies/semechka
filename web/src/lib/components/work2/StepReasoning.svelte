<script lang="ts">
  // What the model thought before one step, as ordinary text and in full, above what it then said or did: nothing to open,
  // no separate style. What streamed live is kept
  // when it is whole. Otherwise (its end was still on its way when the step was saved, or the page was reloaded) the saved
  // thought is read from the agent's transcript, and what is already here stays until it arrives. Nothing here is written by the app.
  import { untrack } from 'svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import { panel } from '$lib/work2/panel.svelte';
  import type { ConvView } from '$lib/work2/conv.svelte';
  let { view, rid, aid, n, text = '', partial = false }: { view: ConvView; rid: string; aid: string; n?: number; text?: string; partial?: boolean } = $props();
  let loaded = $state(''), phase = $state<'' | 'loading' | 'failed'>('');
  const shown = $derived(loaded || text);
  async function load() {
    phase = 'loading';
    try { loaded = await view.reasoning(rid, aid, n); phase = ''; } catch { phase = 'failed'; }
  }
  let tried = false;   // read once, and only when it is shown
  $effect(() => { if (panel.thinking && !tried && (!text || partial)) { tried = true; untrack(() => void load()); } });
</script>

{#if panel.thinking}
{#if shown}<div class="thought" data-testid="thinking"><Markdown text={shown} /></div>
{:else if phase === 'loading'}<p class="tiny muted" role="status">Loading the reasoning…</p>
{/if}
{#if phase === 'failed'}<p class="tiny muted">{text ? 'The rest of the reasoning' : 'The reasoning'} could not be loaded. <button type="button" class="linkish" onclick={load}>Try again</button></p>
{/if}
{/if}

<style>
  .thought { margin: 0 0 6px; min-width: 0; }
  p { margin: 0 0 4px; }
</style>
