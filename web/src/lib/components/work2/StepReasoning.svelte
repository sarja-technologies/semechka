<script lang="ts">
  // The reasoning behind one model step, folded away until asked for. A step event only says the model reasoned
  // (has_reasoning); what streamed live is shown at once, and the full text is read from the agent's transcript on opening.
  // Nothing here is written by the app: the text is exactly what the model exposed.
  import Icon from '$lib/components/Icon.svelte';
  import Thinking from '$lib/components/chat/Thinking.svelte';
  import type { ConvView } from '$lib/work2/conv.svelte';
  let { view, rid, aid, n, text = '' }: { view: ConvView; rid: string; aid: string; n?: number; text?: string } = $props();
  let open = $state(false), loaded = $state(''), loading = $state(false), failed = $state(false);
  const shown = $derived(loaded || text);
  async function toggle() {
    open = !open;
    if (!open || loading || loaded) return;
    loading = true; failed = false;
    try { loaded = await view.reasoning(rid, aid, n); } catch { failed = true; } finally { loading = false; }
  }
</script>

<div class="rz">
  <button type="button" class="tg" aria-expanded={open} onclick={toggle} data-testid="reasoning-toggle">
    <span class="chev" class:shut={!open} aria-hidden="true"><Icon name="chevdown" size={12} /></span>Reasoning
  </button>
  {#if open}
    {#if shown}<Thinking text={shown} expanded />
    {:else if loading}<p class="tiny muted" role="status">Loading the reasoning…</p>
    {:else}<p class="tiny muted">{failed ? 'The reasoning could not be loaded. Try again later.' : 'The model exposed no reasoning for this step.'}</p>{/if}
  {/if}
</div>

<style>
  .rz { display: grid; gap: 4px; margin: 2px 0; }
  .tg { all: unset; box-sizing: border-box; justify-self: start; display: inline-flex; align-items: center; gap: 4px; min-height: 24px; padding: 0 6px 0 2px;
    border-radius: var(--radius-sm); cursor: pointer; font-size: 12.5px; color: var(--fg-muted); }
  .tg:hover { color: var(--fg); background: var(--hover); } .tg:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .chev { display: grid; transition: transform var(--fast) var(--ease); } .chev.shut { transform: rotate(-90deg); }
  .rz :global(.think) { margin: 0 0 4px; }
  @media (pointer: coarse) { .tg { min-height: 36px; } }
</style>
