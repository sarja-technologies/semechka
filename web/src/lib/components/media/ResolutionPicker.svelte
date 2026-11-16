<script lang="ts">
  // Quality and Aspect ratio, and the optional "Enhance to 2K": the same three controls on every picture and video screen.
  // Everything shown comes from the server's plan for the chosen model (/api/media/options -> models[].resolution); nothing is computed here.
  import { aspectBlock, planFor, readout, type ModelRes, type ResSpec, type ResState } from '$lib/media/resolution';
  let { spec, res = null, value = $bindable(), disabled = false, id = 'res', twok = true, onuser }: {
    spec: ResSpec; res?: ModelRes; value: ResState; disabled?: boolean; id?: string; twok?: boolean; onuser?: (what: 'quality' | 'aspect' | '2k') => void;
  } = $props();

  const plan = $derived(planFor(res, value));
  const blocked = (a: string) => aspectBlock(res, value.quality, a);
  // a model that cannot make the chosen shape at all: move to the first shape it can
  $effect(() => {
    if (!res) return;
    if (blocked(value.aspect)) { const ok = spec.aspects.find((a) => !blocked(a.id)); if (ok) value.aspect = ok.id; }
  });
  const text = $derived(readout(plan, spec, value));
</script>

<div class="rp" data-testid="resolution">
  <div class="two">
    <div class="field">
      <label for={`${id}-q`}>Quality</label>
      <select id={`${id}-q`} class="input" bind:value={value.quality} {disabled} onchange={() => onuser?.('quality')} data-testid="res-quality">
        {#each spec.qualities as q (q.id)}<option value={q.id}>{q.label}</option>{/each}
      </select>
    </div>
    <div class="field">
      <label for={`${id}-a`}>Aspect ratio</label>
      <select id={`${id}-a`} class="input" bind:value={value.aspect} {disabled} onchange={() => onuser?.('aspect')} data-testid="res-aspect">
        {#each spec.aspects as a (a.id)}<option value={a.id} disabled={!!blocked(a.id)} title={blocked(a.id)}>{a.label}</option>{/each}
      </select>
    </div>
  </div>
  {#if twok}
    <label class="chk"><input type="checkbox" bind:checked={value.enhance2k} {disabled} onchange={() => onuser?.('2k')} data-testid="res-2k" /> Enhance to 2K</label>
  {/if}
  {#if text}<p class="tiny note" class:warn={plan && !plan.supported} role="status" data-testid="res-note">{text}</p>{/if}
</div>

<style>
  .rp { display: grid; gap: 8px; }
  .two { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
  .two .field { margin: 0; min-width: 0; }
  .chk { display: flex; align-items: center; gap: 8px; font-size: 14px; cursor: pointer; width: fit-content; }
  .chk input { width: 16px; height: 16px; }
  .note { margin: 0; color: var(--fg-muted); }
  .note.warn { color: var(--danger); }
  @media (pointer: coarse), (max-width: 560px) { .rp select.input { min-height: 44px; } .chk { min-height: 44px; } }
  @media (max-width: 420px) { .two { grid-template-columns: 1fr; } }
</style>
