<script lang="ts">
  // Ask / Automatic / Skip permissions for this conversation. Its choice wins over the project's and profile's; only the
  // administrator limits it, and the menu says so. Skip permissions is confirmed in a dialog that names the workspace.
  import Modal from '$lib/components/Modal.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import { MODES, type Mode } from '$lib/work2/types';
  import { MODE_HINT, MODE_LABEL, modeAllowed, type Effective } from '$lib/work2/store.svelte';
  let { eff, chosen, workspace, onchoose, close, inherit = null, inheritText = '' }:
    { eff: Effective; chosen: Mode | null; workspace: string; onchoose: (m: Mode | null) => Promise<boolean | void>; close: () => void; inherit?: Mode | null;
      /** the button that gives the choice back: names where the value comes from and what it is ("" = no such button) */ inheritText?: string } = $props();
  let confirm = $state(false), busy = $state(false);
  async function go(m: Mode | null) {
    if (m === 'full' && !confirm) { confirm = true; return; }
    busy = true; confirm = false;
    try { await onchoose(m); } finally { busy = false; }
    close();
  }
</script>

<div class="mm">
  <div role="radiogroup" aria-label="Permissions">
    {#each MODES as m (m)}
      {@const ok = modeAllowed(m)}
      <button type="button" role="radio" aria-checked={(chosen ?? inherit) === m} class="opt" disabled={!ok || busy} onclick={() => go(m)}
        title={ok ? '' : 'Your administrator does not allow this mode'}>
        <span class="rd" aria-hidden="true">{#if (chosen ?? inherit) === m}<span></span>{/if}</span>
        <span class="tx"><span class="nm">{MODE_LABEL[m]}</span><span class="hn">{ok ? MODE_HINT[m] : 'Not allowed by your administrator.'}</span></span>
      </button>
    {/each}
  </div>
  {#if chosen && inheritText}<button type="button" class="linkish tiny" onclick={() => go(null)}>{inheritText}</button>{/if}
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
  .opt { all: unset; box-sizing: border-box; display: flex; gap: 10px; align-items: flex-start; width: 100%; padding: 7px 8px; border-radius: var(--radius-sm); cursor: pointer; }
  .opt:hover:not(:disabled) { background: var(--hover); } .opt:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .opt:disabled { opacity: 0.55; cursor: not-allowed; }
  .rd { width: 16px; height: 16px; border-radius: 50%; border: 1.5px solid var(--border-strong); flex: none; display: grid; place-items: center; margin-top: 2px; box-sizing: border-box; }
  .rd span { width: 8px; height: 8px; border-radius: 50%; background: var(--accent); }
  .tx { display: grid; gap: 1px; }
  .nm { font-size: 14px; font-weight: 500; }
  .hn { font-size: 12px; color: var(--fg-muted); }
  .cap { margin: 4px 0 0; font-size: 12px; color: var(--fg-2); display: flex; gap: 6px; align-items: flex-start; }
  .cap :global(svg) { flex: none; margin-top: 2px; }
  .linkish { justify-self: start; margin: 0 8px; }
</style>
