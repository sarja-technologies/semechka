
<script lang="ts">
  // A Copy button for one message's text, and the model's real speed under a reply when there is one. The button is always
  // visible (no hover needed), copies exactly `text`, and says so only when the browser accepted it.
  import Icon from '$lib/components/Icon.svelte';
  import { copyText } from '$lib/clipboard';
  import { speedText, speedWords } from '$lib/speed';
  import { toast } from '$lib/toast.svelte';

  let { text, tps = null, label = 'Copy' }: { text: string; tps?: number | null; label?: string } = $props();
  const speed = $derived(speedText(tps));
  const speedSpoken = $derived(speedWords(tps));

  async function copy() {
    const r = await copyText(text);
    toast(r === 'copied' ? 'Copied' : 'Could not copy. Select the text and copy it by hand.', r === 'copied' ? undefined : 'bad');
  }
</script>

<span class="cs">
  <button type="button" class="btn ghost icon sm" title={label} aria-label={label} onclick={copy} disabled={!text}><Icon name="copy" size={15} /></button>
  {#if speed}<span class="tps" data-testid="tok-per-s"><span aria-hidden="true">{speed}</span><span class="sr-only">{speedSpoken}</span></span>{/if}
</span>

<style>
  .cs { display: inline-flex; align-items: center; gap: 2px; }
  /* the interface font, not monospace: monospace is for code and text people copy. Muted text on the surface keeps its contrast in both themes. */
  .tps { color: var(--fg-muted); font-size: 12px; padding: 0 6px; white-space: nowrap; font-variant-numeric: tabular-nums; }
</style>
