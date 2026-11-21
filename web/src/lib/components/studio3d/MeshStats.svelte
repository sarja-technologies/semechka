<script lang="ts">
  // The statistics the server measured on the file it checked (vertex and face counts, size, closed surface, UV map, textures), and for a photo reconstruction what
  // the reconstruction reports about itself. A value the server did not give is left out, never filled in.
  import type { Mesh, Recon } from '$lib/studio3d/types';
  let { mesh, recon = null }: { mesh: Mesh | null; recon?: Recon | null } = $props();
  const n = (v: number | undefined | null) => (v == null ? null : Math.round(v).toLocaleString());
  const dim = (v: number) => (Math.abs(v) >= 100 ? v.toFixed(0) : Math.abs(v) >= 1 ? v.toFixed(2) : v.toPrecision(3));
  const mb = (b?: number) => (b == null ? null : b >= 1048576 ? `${(b / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(b / 1024))} KB`);
  const pct = (v: number | null | undefined) => (v == null ? null : `${(v * 100).toFixed(1)}%`);
  const CH: Record<string, string> = { baseColor: 'base colour picture', baseColorFactor: 'plain colour', normal: 'normal map', metallicRoughness: 'roughness and metal', occlusion: 'occlusion', emissive: 'emissive' };
  const rows = $derived.by(() => {
    const m = mesh, out: [string, string][] = [];
    if (!m) return out;
    if (n(m.faces)) out.push(['Triangles', n(m.faces)!]);
    if (n(m.vertices)) out.push(['Vertices', n(m.vertices)!]);
    if (m.size?.length === 3) out.push([recon ? 'Size (model units)' : 'Size (file units)', m.size.map(dim).join(' × ')]);
    if (m.watertight_objects != null && m.objects) out.push(['Closed surface', m.watertight_objects === m.objects ? (m.objects > 1 ? `Yes, all ${m.objects} parts` : 'Yes') : m.watertight_objects === 0 ? 'No, it has open edges' : `${m.watertight_objects} of ${m.objects} parts`]);
    if (m.has_uv != null) out.push(['UV map', m.has_uv ? 'Yes' : 'No']);
    if (m.textured_objects != null && m.objects) out.push(['Textured', m.textured_objects ? (m.textured_objects === m.objects ? 'Yes' : `${m.textured_objects} of ${m.objects} parts`) : 'No']);
    else if (m.textured_objects != null) out.push(['Textured', m.textured_objects ? 'Yes' : 'No']);
    if (m.channels?.length) out.push(['Material uses', m.channels.map((c) => CH[c] ?? c).join(', ')]);
    if (m.has_vertex_colors) out.push(['Vertex colours', 'Yes']);
    if (m.degenerate_faces) out.push(['Degenerate triangles', n(m.degenerate_faces)!]);
    if (mb(m.bytes)) out.push(['File size', mb(m.bytes)!]);
    return out;
  });
</script>
{#if mesh}
  <section class="stats" aria-label="Mesh statistics" data-testid="mesh-stats">
    <h3>Mesh statistics</h3>
    <p class="small muted">Measured on the file by the server.</p>
    <dl class="kv">{#each rows as [k, v] (k)}<dt>{k}</dt><dd>{v}</dd>{/each}</dl>
    {#if mesh.problems?.length}<div class="notice warn"><div><strong>The check found problems.</strong><ul>{#each mesh.problems as p}<li>{p}</li>{/each}</ul></div></div>{/if}
    {#if mesh.valid === false}<div class="notice bad"><div>The server could not accept this file as a valid mesh.</div></div>{/if}
  </section>
{/if}
{#if recon}
  <section class="stats" aria-label="Photo reconstruction" data-testid="recon-stats">
    <h3>Photo reconstruction</h3>
    <dl class="kv">
      {#if recon.photos_total != null}<dt>Photos placed</dt><dd>{recon.photos_registered ?? '?'} of {recon.photos_total}</dd>{/if}
      {#if recon.reprojection_error_px != null}<dt>Camera fit error</dt><dd>{recon.reprojection_error_px} px</dd>{/if}
      {#if recon.sparse_points != null}<dt>Sparse points</dt><dd>{n(recon.sparse_points)}</dd>{/if}
      {#if recon.dense_points != null}<dt>Dense points</dt><dd>{n(recon.dense_points)}</dd>{/if}
      {#if pct(recon.directly_reconstructed)}<dt>Seen directly</dt><dd>{pct(recon.directly_reconstructed)}</dd>{/if}
      {#if pct(recon.inferred)}<dt>Filled in by the surface solver</dt><dd>{pct(recon.inferred)}</dd>{/if}
      {#if recon.boundary_loops != null}<dt>Open holes</dt><dd>{recon.boundary_loops}</dd>{/if}
      {#if recon.texture_sizes?.length}<dt>Texture</dt><dd>{recon.texture_sizes.map((t) => t.join(' × ')).join(', ')}</dd>{/if}
    </dl>
    {#if recon.warnings?.length}
      <details><summary>{recon.warnings.length} note{recon.warnings.length > 1 ? 's' : ''} from the reconstruction</summary><ul class="warns">{#each recon.warnings as w}<li>{w}</li>{/each}</ul></details>
    {/if}
  </section>
{/if}
<style>
  .stats { display: grid; gap: 6px; } .stats h3 { font-size: 14px; } .stats p { margin: 0; }
  .kv { margin: 4px 0 0; } .kv dd { font-family: var(--font); }
  .notice { margin: 4px 0 0; } .notice ul, .warns { margin: 4px 0 0; padding-left: 18px; }
  details { font-size: 13px; } summary { cursor: pointer; color: var(--fg-muted); } summary:focus-visible { outline: 2px solid var(--accent); }
</style>
