<script lang="ts">
  // A state as a colour, a shape and a word (never colour alone). The colour and shape come from work2/status.ts, the word from
  // the same file; nothing here decides them. `bare` hides the word on screen but keeps it for screen readers and the tooltip.
  import Icon from '$lib/components/Icon.svelte';
  import { look } from '$lib/work2/format';
  import { stateWord } from '$lib/work2/status';
  let { status, bare = false, pill = false, label = '' }:
    { status: string; bare?: boolean; pill?: boolean; label?: string } = $props();
  const l = $derived(look(status));
  const word = $derived(label || stateWord(status));
</script>
<span class="sm {l.tone}" class:pill data-status={status} data-tone={l.tone} title={bare ? word : undefined}>
  {#if l.icon === 'dot'}<span class="dot" aria-hidden="true"></span>
  {:else if l.icon === 'ring'}<span class="ring" aria-hidden="true"></span>
  {:else if l.icon === 'half'}<span class="half" aria-hidden="true"></span>
  {:else}<Icon name={l.icon} size={pill ? 12 : 13} />{/if}
  {#if bare}<span class="sr-only">{word}</span>{:else}<span>{word}</span>{/if}
</span>
<style>
  /* middle: an inline-flex box takes its baseline from its first child (a 7px dot, or a 13px icon), which moved the word by a few px
     between shapes inside a line of text; the middle of the box is the same for every shape */
  .sm { display: inline-flex; align-items: center; gap: 5px; font-size: 12px; font-weight: 500; white-space: nowrap; color: var(--fg-muted); line-height: 1; vertical-align: middle; }
  .sm.pill { gap: 4px; padding: 2px 7px; border-radius: 999px; font-size: 11.5px; line-height: 1.2; flex: none; background: var(--bg-2); }
  .sm.run { color: var(--info); } .sm.ok { color: var(--success); } .sm.warn { color: var(--warn); } .sm.bad { color: var(--danger); }
  .sm.pill.run { background: var(--info-soft); } .sm.pill.ok { background: var(--success-soft); } .sm.pill.warn { background: var(--warn-soft); } .sm.pill.bad { background: var(--danger-soft); }
  .dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; flex: none; }
  .sm.pill .dot { width: 6px; height: 6px; }
  .ring { width: 8px; height: 8px; border-radius: 50%; border: 1.5px solid currentColor; flex: none; box-sizing: border-box; }
  /* partly done: a ring whose right half is filled (a shape, not a gradient) */
  .half { position: relative; width: 9px; height: 9px; border-radius: 50%; border: 1.5px solid currentColor; flex: none; box-sizing: border-box; }
  .half::after { content: ''; position: absolute; inset: -1.5px; border-radius: 50%; background: currentColor; clip-path: inset(0 50% 0 0); }
  @media (prefers-reduced-motion: no-preference) { .run .dot { animation: pulse 1.1s ease-in-out infinite; } @keyframes pulse { 50% { opacity: 0.3; } } }
  :global([data-reduced-motion='on']) .run .dot { animation: none; }
</style>
