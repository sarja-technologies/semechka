<script lang="ts">
  // The reference analysis as the vision model returned it: a table per photo (viewpoint, confidence, what is visible) and its overall recommendation.
  // If the model's answer is not the JSON that was asked for, the text is shown as written and no table is made. The model's reasoning, if it gave any, is kept collapsed.
  import type { Analysis } from '$lib/studio3d/types';
  import Markdown from '$lib/components/Markdown.svelte';
  let { analysis, names = [] }: { analysis: Analysis; names?: string[] } = $props();
  const d = $derived(analysis.data);
  const imgs = $derived<any[]>(Array.isArray(d?.images) ? d.images : []);
  const o = $derived<any>(d?.overall && typeof d.overall === 'object' ? d.overall : null);
  const list = (v: any) => (Array.isArray(v) ? v.map(String).join(', ') : v == null || v === '' ? '' : String(v));
  const yn = (v: any) => (v === true ? 'Yes' : v === false ? 'No' : '');
  const conf = (v: any) => (typeof v === 'number' ? `${Math.round(v <= 1 ? v * 100 : v)}%` : '');
  const METHOD: Record<string, string> = { photogrammetry: 'Photogrammetry from many photos', multiview_generation: 'Multi-view generation (Hunyuan3D-2mv)', single_image_generation: 'Single-image generation' };
</script>
<div class="an" data-testid="analysis">
  {#if imgs.length}
    <div class="tablewrap"><table>
      <thead><tr><th>Photo</th><th>Viewpoint</th><th>Confidence</th><th>Parts visible</th><th>Usable for photogrammetry</th><th>Notes</th></tr></thead>
      <tbody>
        {#each imgs as im, i (i)}
          {@const k = typeof im.index === 'number' ? im.index - 1 : i}
          <tr><td>{names[k] ?? `Photo ${im.index ?? i + 1}`}</td><td>{im.view ?? ''}</td><td>{conf(im.confidence)}</td><td>{list(im.visible_components)}</td><td>{yn(im.usable_for_photogrammetry)}</td><td>{[im.occlusion_or_clutter, im.notes].filter((x) => x && x !== 'none').map(String).join(' · ')}</td></tr>
        {/each}
      </tbody>
    </table></div>
  {/if}
  {#if o}
    <section class="rec">
      <h3>Recommendation</h3>
      {#if o.recommended_method}<p class="method"><strong>{METHOD[o.recommended_method] ?? o.recommended_method}</strong></p>{/if}
      {#if o.reasoning_summary}<Markdown text={String(o.reasoning_summary)} />{/if}
      <dl class="kv">
        {#if o.object}<dt>Object</dt><dd>{o.object}</dd>{/if}
        {#if list(o.components_seen)}<dt>Parts seen</dt><dd>{list(o.components_seen)}</dd>{/if}
        {#if list(o.components_not_seen)}<dt>Parts not seen</dt><dd>{list(o.components_not_seen)}</dd>{/if}
        {#if list(o.views_missing_for_full_coverage)}<dt>Views still missing</dt><dd>{list(o.views_missing_for_full_coverage)}</dd>{/if}
        {#if yn(o.background_is_clean)}<dt>Clean background</dt><dd>{yn(o.background_is_clean)}</dd>{/if}
        {#if yn(o.scale_reference_visible)}<dt>Scale reference visible</dt><dd>{yn(o.scale_reference_visible)}</dd>{/if}
      </dl>
    </section>
  {/if}
  {#if !imgs.length && !o}
    <div class="notice info"><div>The model did not answer in the table format that was asked for, so its answer is shown as written.</div></div>
    <pre class="raw">{analysis.text}</pre>
  {/if}
  {#if analysis.reasoning}
    <details><summary>Model's reasoning</summary><div class="why"><Markdown text={String(analysis.reasoning)} /></div></details>
  {/if}
  {#if analysis.seconds}<p class="small muted">The model took {Math.round(analysis.seconds)} s.</p>{/if}
</div>
<style>
  .an { display: grid; gap: 12px; min-width: 0; }
  table { border-collapse: collapse; width: 100%; font-size: 13px; }
  th, td { text-align: left; vertical-align: top; padding: 8px 10px; border-bottom: 1px solid var(--border); }
  th { font-weight: 600; color: var(--fg-muted); white-space: nowrap; } tr:last-child td { border-bottom: 0; }
  td:nth-child(4), td:nth-child(6) { min-width: 160px; }
  .rec { display: grid; gap: 6px; } .rec p { margin: 0; } .method { font-size: 15px; }
  .kv dd { font-family: var(--font); }
  details summary { cursor: pointer; color: var(--fg-muted); font-size: 13px; } details summary:focus-visible { outline: 2px solid var(--accent); }
  .why { position: relative; max-height: 360px; overflow: auto; overscroll-behavior: contain; margin: 6px 0 0; }
  .raw { white-space: pre-wrap; overflow-wrap: anywhere; font: 13px/1.5 var(--mono); background: var(--bg-2); border: 1px solid var(--border); border-radius: var(--radius-sm); padding: 10px 12px; margin: 6px 0 0; max-height: 360px; overflow: auto; }
</style>
