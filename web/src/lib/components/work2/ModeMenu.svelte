<script lang="ts">
  // Ask / Automatic / Skip permissions for this conversation. Its choice wins over the project's and profile's; only the
  // administrator limits it, and the menu says so. Skip permissions is confirmed in a dialog that names the workspace.
  import Modal from '$lib/components/Modal.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import { MODES, type Mode } from '$lib/work2/types';
  import { MODE_HINT, MODE_LABEL, modeAllowed, type Effective } from '$lib/work2/store.svelte';
  import * as S from '$lib/work2/setting';
  import { moveRadio } from './radiokeys';
  // each mode's icon (the same as its chip's); its colour comes from setting.ts's permissionTone
  const ICON: Record<Mode, string> = { ask: 'shield', auto: 'play', full: 'warn' };
  let { eff, chosen, workspace, onchoose, close, inherit = null, inheritText = '' }:
    { eff: Effective; chosen: Mode | null; workspace: string; onchoose: (m: Mode | null) => Promise<boolean | void>; close: () => void; inherit?: Mode | null;
      /** the button that gives the choice back: names where the value comes from and what it is ("" = no such button) */ inheritText?: string } = $props();
  let confirm = $state(false), busy = $state(false);
  // a save in progress: no second choice; a failed save says so and the menu stays open with the choice that is really saved
  let err = $state('');
  async function go(m: Mode | null) {
    if (busy) return;
    if (m === 'full' && !confirm) { confirm = true; return; }
    busy = true; confirm = false; err = '';
    let ok = false;
    try { ok = (await onchoose(m)) !== false; } catch { ok = false; }
    finally { busy = false; }
    if (ok) close(); else err = 'Not saved.';
  }
</script>

<div class="mm">
  <div role="radiogroup" tabindex="-1" aria-label="Permissions" onkeydown={moveRadio}>
    {#each MODES as m (m)}
      {@const ok = modeAllowed(m)}
      {@const on = (chosen ?? inherit) === m}
      <button type="button" role="radio" aria-checked={on} aria-disabled={busy} class={`opt ${S.permissionTone(m)}`} class:on disabled={!ok} onclick={() => go(m)}
        title={ok ? '' : 'Your administrator does not allow this mode'}>
        <span class="ico" aria-hidden="true"><Icon name={ICON[m]} size={16} /></span>
        <span class="tx"><span class="nm">{MODE_LABEL[m]}</span><span class="hn">{ok ? MODE_HINT[m] : 'Not allowed by your administrator.'}</span></span>
        <span class="ck" aria-hidden="true">{#if on}<Icon name="check" size={16} />{/if}</span>
      </button>
    {/each}
  </div>
  {#if chosen && inheritText}<button type="button" class="linkish tiny" onclick={() => go(null)}>{inheritText}</button>{/if}
  {#if err}<p class="small err" role="alert">{err}</p>{/if}
  {#if eff.cappedBy}
    <p class="cap"><Icon name="lock" size={13} /> Runs here use <strong>{MODE_LABEL[eff.mode]}</strong>: your administrator allows no more.</p>
  {/if}
</div>

<Modal bind:open={confirm} title="Skip permissions?">
  <p>Agents in <strong>{workspace}</strong> will write and delete files, install packages and run commands with network access without asking you first.</p>
  <p class="small muted">They still run in their isolated container, away from this server and its passwords. You can switch back at any time: the change applies to the next action. An action already waiting for your answer still needs it.</p>
  {#snippet footer()}<button class="btn" onclick={() => (confirm = false)}>Cancel</button><button class="btn danger solid" onclick={() => go('full')}>Skip permissions</button>{/snippet}
</Modal>

<style>
  .mm { display: grid; gap: 6px; }
  /* each permission has its colour: its icon and name, and its soft background when it is the chosen one (with a tick) */
  .opt { all: unset; box-sizing: border-box; display: flex; gap: 10px; align-items: flex-start; width: 100%; padding: 7px 8px; border-radius: var(--radius-sm); cursor: pointer; }
  .opt.danger { --c: var(--danger); --c-soft: var(--danger-soft); }
  .opt.warn { --c: var(--warn); --c-soft: var(--warn-soft); }
  .opt.success { --c: var(--success); --c-soft: var(--success-soft); }
  .opt:hover:not(:disabled) { background: var(--hover); } .opt:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .opt.on, .opt.on:hover:not(:disabled) { background: var(--c-soft); box-shadow: inset 0 0 0 1px var(--c); }
  .opt:disabled { opacity: 0.55; cursor: not-allowed; }
  .opt[aria-disabled='true'] { cursor: progress; }
  .ico { flex: none; display: grid; margin-top: 1px; color: var(--c, var(--fg-muted)); }
  .ck { width: 16px; flex: none; display: grid; margin-top: 1px; color: var(--c, var(--fg)); }
  .tx { display: grid; gap: 1px; min-width: 0; }
  .nm { font-size: 14px; font-weight: 500; color: var(--c, var(--fg)); }
  .hn { font-size: 12px; color: var(--fg-muted); }
  .cap { margin: 4px 0 0; font-size: 12px; color: var(--fg-2); display: flex; gap: 6px; align-items: flex-start; }
  .cap :global(svg) { flex: none; margin-top: 2px; }
  .linkish { justify-self: start; margin: 0 8px; }
</style>
