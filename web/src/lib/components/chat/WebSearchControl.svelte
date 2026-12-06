<script lang="ts">
  // Web search control for the Chat composer: uses shared Menu primitive with viewport-clamped positioning.
  import Icon from '$lib/components/Icon.svelte';
  import Menu from '$lib/components/ui/Menu.svelte';
  import { toast } from '$lib/toast.svelte';
  import { errText } from '$lib/chat/thread.svelte';
  import { WEB_MODES, webMode, setWebMode, type WebMode } from '$lib/chat/websearch.svelte';

  let { disabled = false }: { disabled?: boolean } = $props();
  let open = $state(false), btn: HTMLButtonElement | undefined = $state();
  const mode = $derived(webMode());
  const cur = $derived(WEB_MODES.find((m) => m.id === mode)!);

  function show() {
    if (disabled) return;
    open = true;
  }
  function hide(focus = true) {
    open = false;
    if (focus) btn?.focus();
  }
  async function choose(v: WebMode) {
    hide(true);
    if (v === mode) return;
    try { await setWebMode(v); } catch (e) { toast(errText(e), 'bad'); }
  }
</script>

<span class="ws">
  <button
    type="button"
    class="trig"
    class:off={mode === 'off'}
    bind:this={btn}
    {disabled}
    aria-haspopup="menu"
    aria-expanded={open}
    aria-label={`Web search: ${cur.label}`}
    title={`Web search: ${cur.label}. ${cur.note}.`}
    onclick={() => (open ? hide() : show())}
    onkeydown={(e) => { if (open && e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); hide(); } }}
    data-testid="web-search"
  >
    <Icon name="globe" size={15} /><span class="pre">Web search:</span><span class="val">{cur.label}</span>
  </button>

  <Menu
    bind:open
    anchor={btn}
    verticalAnchor={btn?.closest('.box') as HTMLElement | null}
    placement="up"
    align="left"
    width={300}
    ariaLabel="Web search"
  >
    {#each WEB_MODES as m (m.id)}
      <button type="button" class="ws-opt" role="menuitemradio" aria-checked={m.id === mode} class:cur={m.id === mode} onclick={() => choose(m.id)}>
        <span class="ck" aria-hidden="true">{#if m.id === mode}<Icon name="check" size={15} />{/if}</span>
        <span class="tx"><span class="lb">{m.label}</span><span class="nt">{m.note}</span></span>
      </button>
    {/each}
  </Menu>
</span>

<style>
  .ws { position: relative; display: inline-flex; flex: none; }
  .trig { all: unset; box-sizing: border-box; display: inline-flex; align-items: center; gap: 5px; height: 28px; padding: 0 10px; border-radius: 999px;
    border: 1px solid var(--border); font-size: 13px; color: var(--fg-muted); cursor: pointer; white-space: nowrap;
    transition: background var(--fast) var(--ease), color var(--fast) var(--ease); }
  .trig:hover:not(:disabled), .trig[aria-expanded='true'] { color: var(--fg); background: var(--hover); }
  .trig:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .trig:disabled { cursor: default; opacity: 0.6; }
  .trig:not(.off) { border-color: var(--info); }
  .trig:not(.off) .val { color: var(--info); font-weight: 600; }
  .val { color: var(--fg); font-weight: 500; } .off .val { color: var(--fg-muted); font-weight: 400; }
  .ws-opt { display: grid !important; grid-template-columns: 20px 1fr; gap: 6px; align-items: start !important; padding: 8px 10px 8px 6px !important; }
  .ck { display: grid; place-items: center; height: 20px; color: var(--fg); }
  .tx { display: grid; gap: 1px; min-width: 0; } .lb { font-size: 14px; font-weight: 500; } .nt { font-size: 12.5px; color: var(--fg-muted); line-height: 1.4; }
  @media (max-width: 719px) { .pre { display: none; } .trig { padding: 0 8px; } }
  @media (pointer: coarse) { .trig { height: 40px; } }
</style>
