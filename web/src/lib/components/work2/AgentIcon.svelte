<script lang="ts">
  import { glyphFor } from '$lib/work2/agentIcons';

  let { agentId = '', iconKey = null, size = 14 }:
    { agentId?: string | null; iconKey?: number | null; size?: number } = $props();

  const glyph = $derived(glyphFor(agentId, iconKey));
  const fillMode = $derived(glyph.name === 'diamond' || glyph.name === 'spark' || glyph.name === 'hex');
</script>

<span class="agi" style:color={glyph.color} style:width={`${size}px`} style:height={`${size}px`} aria-hidden="true">
  <svg width={size} height={size} viewBox="0 0 16 16" fill={fillMode ? 'currentColor' : 'none'}
       stroke="currentColor" stroke-width={fillMode ? '1.1' : '1.75'} stroke-linecap="round" stroke-linejoin="round">
    <path d={glyph.path} />
  </svg>
</span>

<style>
  .agi { display: inline-grid; place-items: center; flex: none; vertical-align: middle; }
</style>
