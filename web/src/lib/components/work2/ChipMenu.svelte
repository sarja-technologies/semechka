<script lang="ts">
  // A round chip that shows its current value and opens a small popover above it (composer controls). Escape or a click
  // outside closes it and gives focus back to the chip.
  // A tone (danger, warn, success, info) colours the chip's text, icon, border and soft background with that token; `keep`
  // never shortens the label (Skip permissions); `short` is the word shown instead in a narrow box (the full label stays in the
  // accessible name and the tooltip); `logoOnly` shows only the logo (the lead) in the narrowest box; `lead` puts a logo before the
  // label, `iconColor` colours the icon (an empty value keeps the normal colour).
  import { tick, type Snippet } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  let { label, icon = '', lead, iconColor = '', tone = '', keep = false, short = '', logoOnly = false, title = '', testid = '', name, wide = false, align = 'left', disabled = false, children }:
    { label: string; icon?: string; lead?: Snippet; iconColor?: string; tone?: '' | 'danger' | 'warn' | 'success' | 'info'; keep?: boolean; short?: string; logoOnly?: boolean; title?: string; testid?: string; name: string; wide?: boolean; align?: 'left' | 'right'; disabled?: boolean; children: Snippet<[() => void]> } = $props();
  let open = $state(false), btn: HTMLButtonElement | undefined = $state(), pop: HTMLDivElement | undefined = $state();
  async function toggle() { open = !open; if (open) { await tick(); pop?.querySelector<HTMLElement>('input:not([disabled]), select:not([disabled]), button:not([disabled]), [tabindex="0"]')?.focus(); } }
  function close(focus = true) { open = false; if (focus) btn?.focus(); }
  function key(e: KeyboardEvent) { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); } }
  function outside(e: MouseEvent) {
    const t = e.target as HTMLElement | null;
    if (open && t && t.isConnected && !pop?.contains(t) && !btn?.contains(t) && !t.closest?.('[role="dialog"]')) close(false);
  }
</script>
<svelte:window onclick={outside} />
<span class="cm">
  <button type="button" class="chipb" class:tone={!!tone} class:keep class:has-lead={!!lead} class:logo-only={logoOnly} class:has-short={!!short} style:--c={tone ? `var(--${tone})` : undefined} style:--c-soft={tone ? `var(--${tone}-soft)` : undefined}
    bind:this={btn} aria-haspopup="dialog" aria-expanded={open} onclick={toggle} {title} {disabled} data-testid={testid || undefined}>
    {#if lead}{@render lead()}{:else if icon}<span class="ic" style:color={iconColor || undefined}><Icon name={icon} size={14} /></span>{/if}<span class="lb">{label}</span>{#if short}<span class="sh" aria-hidden="true">{short}</span>{/if}<Icon name="chevdown" size={13} />
  </button>
  {#if open}
    <div class="pop {align}" class:wide role="dialog" tabindex="-1" aria-label={name} bind:this={pop} onkeydown={key}>{@render children(() => close(true))}</div>
  {/if}
</span>
<style>
  .cm { position: relative; display: inline-flex; min-width: 0; }
  .chipb { all: unset; box-sizing: border-box; position: relative; display: inline-flex; align-items: center; gap: 5px; height: 28px; max-width: 100%; padding: 0 10px; border-radius: 999px; font-size: 13px; color: var(--fg-2); cursor: pointer; background: var(--bg-2); min-width: 0; }
  .chipb:hover:not(:disabled) { color: var(--fg); background: var(--hover); } .chipb:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .chipb:disabled { opacity: 0.55; cursor: not-allowed; }
  .chipb :global(svg) { flex: none; color: var(--fg-muted); }
  .ic { display: inline-flex; flex: none; color: var(--fg-muted); }
  .chipb.tone .ic { color: inherit; }
  .ic :global(svg) { color: inherit; }
  .lb { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; max-width: 30ch; }
  .sh { display: none; white-space: nowrap; }
  .chipb.keep { flex: none; }
  .chipb.keep .lb { overflow: visible; text-overflow: clip; max-width: none; }
  /* a tone: its colour for the text, icon and border, on its soft background (the colour pairs are checked for 4.5:1 in setting.ts's notes) */
  .chipb.tone, .chipb.tone:hover:not(:disabled) { color: var(--c); background: var(--c-soft); box-shadow: inset 0 0 0 1px var(--c); }
  .chipb.tone :global(svg) { color: inherit; }
  .chipb.tone:hover:not(:disabled) { box-shadow: inset 0 0 0 2px var(--c); }
  .pop { position: absolute; z-index: 45; bottom: calc(100% + 8px); width: 300px; max-width: calc(100vw - 24px); max-height: min(70vh, 560px); overflow: auto; overscroll-behavior: contain; padding: 10px; background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-menu); box-shadow: var(--shadow); }
  .pop.left { left: 0; } .pop.right { right: 0; }
  .pop.wide { width: 380px; }
  @media (pointer: coarse) { .chipb { height: 36px; } }
  /* a narrow composer: as wide as the composer box (the positioned ancestor) and above it, so it never covers the chip that opened it */
  @container wc (max-width: 560px) { .cm { position: static; } .pop, .pop.wide { left: 0; right: 0; width: auto; max-width: none; } .chipb.has-lead .lb { max-width: 12ch; } }
  /* the narrow box: "Auto" for "Auto, asks when risky" (its icon stays) */
  @container wc (max-width: 560px) { .chipb.has-short .lb { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); max-width: none; } .chipb.has-short .sh { display: inline; } }
  /* the narrowest box, with Skip permissions on (its words need the room): a model shows only its logo, its name stays in the
     tooltip and the accessible name. With Ask or Auto there is room, so the name shows */
  @container wc (max-width: 420px) { .chipb.logo-only { padding: 0 7px; } .chipb.logo-only .lb { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); max-width: none; } }
  /* a 320 px column (the right panel open in a narrow window): a model always shows only its logo, so the whole permission shows */
  @container wc (max-width: 300px) { .chipb.has-lead { padding: 0 7px; } .chipb.has-lead .lb { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); max-width: none; } }
  /* a narrow composer: no chevron and a little less padding, so the chips still show their values */
  @container wc (max-width: 560px) { .chipb { padding: 0 9px; } .chipb > :global(svg:last-child) { display: none; } }
</style>
