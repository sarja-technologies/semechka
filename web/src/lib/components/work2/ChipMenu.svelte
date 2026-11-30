<script lang="ts">
  // A round chip that shows its current value and opens a small popover above it (composer controls). Escape or a click
  // outside closes it and gives focus back to the chip.
  import { tick, type Snippet } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  let { label, icon = '', title = '', testid = '', name, wide = false, align = 'left', disabled = false, children }:
    { label: string; icon?: string; title?: string; testid?: string; name: string; wide?: boolean; align?: 'left' | 'right'; disabled?: boolean; children: Snippet<[() => void]> } = $props();
  let open = $state(false), btn: HTMLButtonElement | undefined = $state(), pop: HTMLDivElement | undefined = $state();
  async function toggle() { open = !open; if (open) { await tick(); pop?.querySelector<HTMLElement>('input:not([disabled]), select:not([disabled]), button:not([disabled]), [tabindex="0"]')?.focus(); } }
  function close(focus = true) { open = false; if (focus) btn?.focus(); }
  function key(e: KeyboardEvent) { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); } }
  function outside(e: MouseEvent) { if (open && !pop?.contains(e.target as Node) && !btn?.contains(e.target as Node) && !(e.target as HTMLElement).closest?.('[role="dialog"]')) close(false); }
</script>
<svelte:window onclick={outside} />
<span class="cm">
  <button type="button" class="chipb" bind:this={btn} aria-haspopup="dialog" aria-expanded={open} onclick={toggle} {title} {disabled} data-testid={testid || undefined}>
    {#if icon}<Icon name={icon} size={14} />{/if}<span class="lb">{label}</span><Icon name="chevdown" size={13} />
  </button>
  {#if open}
    <div class="pop {align}" class:wide role="dialog" tabindex="-1" aria-label={name} bind:this={pop} onkeydown={key}>{@render children(() => close(true))}</div>
  {/if}
</span>
<style>
  .cm { position: relative; display: inline-flex; min-width: 0; }
  .chipb { all: unset; box-sizing: border-box; display: inline-flex; align-items: center; gap: 5px; height: 28px; max-width: 100%; padding: 0 10px; border-radius: 999px; font-size: 13px; color: var(--fg-2); cursor: pointer; background: var(--bg-2); min-width: 0; }
  .chipb:hover:not(:disabled) { color: var(--fg); background: var(--hover); } .chipb:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .chipb:disabled { opacity: 0.55; cursor: not-allowed; }
  .chipb :global(svg) { flex: none; color: var(--fg-muted); }
  .lb { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; max-width: 22ch; }
  .pop { position: absolute; z-index: 45; bottom: calc(100% + 8px); width: 300px; max-width: calc(100vw - 24px); max-height: min(70vh, 560px); overflow: auto; padding: 10px; background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-menu); box-shadow: var(--shadow); }
  .pop.left { left: 0; } .pop.right { right: 0; }
  .pop.wide { width: 380px; }
  @media (pointer: coarse) { .chipb { height: 36px; } }
  /* a narrow composer: as wide as the composer box (the positioned ancestor) and above it, so it never covers the chip that opened it */
  @container wc (max-width: 560px) { .cm { position: static; } .pop, .pop.wide { left: 0; right: 0; width: auto; max-width: none; } .lb { max-width: 18ch; } }
  /* a narrow composer: no chevron and a little less padding, so the chips still show their values */
  @container wc (max-width: 560px) { .chipb { padding: 0 9px; } .chipb > :global(svg:last-child) { display: none; } }
</style>
