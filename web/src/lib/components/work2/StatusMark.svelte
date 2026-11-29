<script lang="ts">
  // A state as a shape plus a word (DESIGN.md: never colour alone). `bare` keeps only the shape, with the word for screen readers.
  import Icon from '$lib/components/Icon.svelte';
  import { look } from '$lib/work2/format';
  let { status, bare = false, label = '' }: { status: string; bare?: boolean; label?: string } = $props();
  const l = $derived(look(status));
</script>
<span class="sm {l.tone}" data-status={status} title={bare ? label || l.label : undefined}>
  {#if l.icon === 'dot'}<span class="dot" aria-hidden="true"></span>
  {:else if l.icon === 'ring'}<span class="ring" aria-hidden="true"></span>
  {:else}<Icon name={l.icon} size={13} />{/if}
  {#if bare}<span class="sr-only">{label || l.label}</span>{:else}<span>{label || l.label}</span>{/if}
</span>
<style>
  .sm { display: inline-flex; align-items: center; gap: 5px; font-size: 12px; font-weight: 500; white-space: nowrap; color: var(--fg-muted); line-height: 1; }
  .sm.run { color: var(--info); } .sm.ok { color: var(--success); } .sm.warn { color: var(--warn); } .sm.bad { color: var(--danger); }
  .dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; flex: none; }
  .ring { width: 8px; height: 8px; border-radius: 50%; border: 1.5px solid currentColor; flex: none; box-sizing: border-box; }
  @media (prefers-reduced-motion: no-preference) { .run .dot { animation: pulse 1.1s ease-in-out infinite; } @keyframes pulse { 50% { opacity: 0.3; } } }
</style>
