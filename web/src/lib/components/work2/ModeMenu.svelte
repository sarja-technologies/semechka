<script lang="ts">
  // Ask / Automatic / Full Workspace Access for this conversation. Each level can only narrow (administrator, profile,
  // project), so the screen says which mode will really be used and what limits it. Full access is confirmed in a dialog
  // that names the workspace.
  import Modal from '$lib/components/Modal.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import { MODES, type Mode } from '$lib/work2/types';
  import { MODE_HINT, MODE_LABEL, modeAllowed, type Effective } from '$lib/work2/store.svelte';
  let { eff, chosen, workspace, onchoose, close, inherit = null }:
    { eff: Effective; chosen: Mode | null; workspace: string; onchoose: (m: Mode | null) => Promise<boolean | void>; close: () => void; inherit?: Mode | null } = $props();
  let confirm = $state(false), busy = $state(false);
  async function go(m: Mode | null) {
    if (m === 'full' && !confirm) { confirm = true; return; }
    busy = true; confirm = false;
    try { await onchoose(m); } finally { busy = false; }
    close();
  }
  const CAP: Record<string, string> = { administrator: 'your administrator', profile: 'the profile', project: 'the project' };
</script>

<div class="mm">
  <h3>Permission mode</h3>
  <div role="radiogroup" aria-label="Permission mode">
    {#each MODES as m (m)}
      {@const ok = modeAllowed(m)}
      <button type="button" role="radio" aria-checked={(chosen ?? inherit) === m} class="opt" disabled={!ok || busy} onclick={() => go(m)}
        title={ok ? '' : 'Your administrator does not allow this mode'}>
        <span class="rd" aria-hidden="true">{#if (chosen ?? inherit) === m}<span></span>{/if}</span>
        <span class="tx"><span class="nm">{MODE_LABEL[m]}</span><span class="hn">{ok ? MODE_HINT[m] : 'Not allowed by your administrator.'}</span></span>
      </button>
    {/each}
  </div>
  {#if chosen && inherit !== undefined}<button type="button" class="linkish tiny" onclick={() => go(null)}>Use the default{inherit ? ` (${MODE_LABEL[inherit]})` : ''}</button>{/if}
  {#if eff.cappedBy}
    <p class="cap"><Icon name="lock" size={13} /> Runs here use <strong>{MODE_LABEL[eff.mode]}</strong>: {CAP[eff.cappedBy]} allows no more.</p>
  {/if}
</div>

<Modal bind:open={confirm} title="Allow full workspace access?">
  <p>Agents in <strong>{workspace}</strong> will write and delete files, install packages and run commands with network access without asking you first.</p>
  <p class="small muted">They still ask before anything outside the workspace. You can switch back at any time; running work picks up the change at its next step.</p>
  {#snippet footer()}<button class="btn" onclick={() => (confirm = false)}>Cancel</button><button class="btn danger solid" onclick={() => go('full')}>Allow full access</button>{/snippet}
</Modal>

<style>
  .mm { display: grid; gap: 6px; }
  h3 { font-size: 14px; margin-bottom: 2px; }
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
