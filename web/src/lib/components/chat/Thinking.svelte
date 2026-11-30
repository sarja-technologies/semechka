<script lang="ts">
  // The reasoning a model exposes, shown inline above its answer: italic, muted, newest lines in view while it streams. Compact by default (the latest few lines);
  // "Read more" opens everything that was exposed, "Show less" goes back. Nothing here is written by the app: `text` is exactly what the provider streamed, and
  // when it streamed nothing this renders nothing. Its Markdown is formatted, as in the answer (code stays exact).
  import { tick, untrack } from 'svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import StreamText from '$lib/components/StreamText.svelte';
  // `expanded` is where it starts; `ontoggle` lets the owner remember the choice (the reply keeps it when the live view hands over to the saved message).
  let { text, live = false, expanded = false, ontoggle, label = 'Reasoning shown by the model' }:
    { text: string; live?: boolean; expanded?: boolean; ontoggle?: (open: boolean) => void; label?: string } = $props();
  let open = $state(untrack(() => expanded));

  // A long trace arrives in many small pieces: the text on screen follows at most once per frame, so streaming costs one text update per frame, not per token.
  let shown = $state(untrack(() => text));
  let box: HTMLDivElement | undefined = $state();
  let inner: HTMLDivElement | undefined = $state();
  let clipped = $state(false);          // the compact preview hides earlier lines
  let stick = true;                      // follow the newest line, until the reader scrolls away from it
  let frame = 0;
  const lead = (t: string) => t.replace(/^\s+/, '');

  function settle() {
    frame = 0;
    shown = text;
    tick().then(fit);
  }
  function fit() {
    if (!box) return;
    if (stick) box.scrollTop = box.scrollHeight;
    if (!open) clipped = box.scrollHeight > box.clientHeight + 2;
  }
  // live text is drawn a frame after `shown` changes (StreamText), so the box is fitted again when its content changes size;
  // a finished trace that is open stays where the reader left it
  $effect(() => {
    if (!inner) return;
    const ro = new ResizeObserver(() => { if (live || !open) fit(); });
    ro.observe(inner);
    return () => ro.disconnect();
  });
  $effect(() => {
    void text;
    untrack(() => {
      if (!live) { settle(); return; }
      if (!frame) frame = requestAnimationFrame(settle);
    });
  });
  $effect(() => () => { if (frame) cancelAnimationFrame(frame); });

  function onScroll() { if (box && open) stick = box.scrollHeight - box.scrollTop - box.clientHeight < 24; }
  async function toggle() {
    open = !open;
    ontoggle?.(open);
    await tick();
    if (!box) return;
    if (open) { stick = live; box.scrollTop = live ? box.scrollHeight : 0; }   // a finished trace is read from its first line; a running one follows its newest
    else { stick = true; box.scrollTop = box.scrollHeight; clipped = box.scrollHeight > box.clientHeight + 2; }
  }
  const more = $derived(open || clipped);
</script>

{#if lead(shown)}
  <div class="think" class:live data-testid="thinking">
    <!-- a scrollable region must be reachable by keyboard (axe: scrollable-region-focusable), so it is focusable while it can scroll -->
    <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
    <div class="tx" class:open class:clipped={clipped && !open} bind:this={box} onscroll={onScroll} role="region" aria-label={label} tabindex={open ? 0 : -1}>
      <div bind:this={inner}>{#if live}<StreamText text={lead(shown)} />{:else}<Markdown text={lead(shown)} />{/if}</div>
    </div>
    {#if more}<button type="button" class="more" aria-expanded={open} onclick={toggle}>{open ? 'Show less' : 'Read more'}</button>{/if}
  </div>
{/if}

<style>
  .think { margin: 0 0 10px; }
  .tx { font-style: italic; font-size: 14px; line-height: 1.55; color: var(--fg-muted); overflow-wrap: anywhere; position: relative;
    max-height: calc(1.55em * 3); overflow: hidden; }
  .tx :global(.prose) { font-size: inherit; line-height: inherit; color: inherit; max-width: none; }
  .tx :global(.prose :is(h1, h2, h3, h4, h5, h6)) { font-size: inherit; line-height: inherit; margin: 6px 0 2px; }
  .tx :global(.prose :is(pre, code)) { font-style: normal; }
  .tx :global(.prose > :last-child) { margin-bottom: 0; }
  /* earlier lines fade out at the top of the preview */
  .tx.clipped { -webkit-mask-image: linear-gradient(to bottom, transparent 0, #000 1.6em); mask-image: linear-gradient(to bottom, transparent 0, #000 1.6em); }
  .tx.open { max-height: min(50vh, 28em); overflow-y: auto; overscroll-behavior: contain; padding-right: 4px; }
  .tx:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; border-radius: var(--radius-sm); }
  .more { all: unset; box-sizing: border-box; cursor: pointer; margin-top: 4px; font-size: 13px; color: var(--fg-muted); text-decoration: underline; text-underline-offset: 2px; border-radius: var(--radius-sm); }
  .more:hover { color: var(--fg); } .more:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  @media (pointer: coarse) { .more { min-height: 32px; display: inline-flex; align-items: center; } }
</style>
