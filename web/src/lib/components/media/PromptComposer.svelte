<script lang="ts">
  // The prompt field of the generation screens. A long, structured description (paragraphs, camera notes, scene directions) must stay readable and
  // editable: the field grows with the text up to a sensible height and then scrolls inside itself, can be dragged taller, keeps every line break and
  // never trims what was typed, and opens in a large editor on request. The negative prompt is a separate, plainly labelled field shown only
  // for a model that has one. Drafts are saved by the screen that owns this field (see lib/media/drafts.ts); this component only edits text.
  import Icon from '$lib/components/Icon.svelte';
  import Modal from '$lib/components/Modal.svelte';

  let { value = $bindable(''), negative = $bindable(''), showNegative = false, max = 4000, label, placeholder = '', id = 'pc', hint = '', onsubmit, el = $bindable(), disabled = false }:
    { value: string; negative?: string; showNegative?: boolean; max?: number; label: string; placeholder?: string; id?: string; hint?: string; onsubmit?: () => void; el?: HTMLTextAreaElement | undefined; disabled?: boolean } = $props();

  let big = $state(false), negOpen = $state(false), manual = false, copied = $state(false);
  const MAX_PX = () => Math.max(240, Math.min(560, Math.round((typeof innerHeight === 'number' ? innerHeight : 800) * 0.5)));
  const words = $derived(value.trim() ? value.trim().split(/\s+/).length : 0);
  const over = $derived(value.length > max);
  const near = $derived(value.length > max * 0.8);

  function fit() {
    const t = el; if (!t || manual) return;
    t.style.height = 'auto';
    t.style.height = `${Math.min(t.scrollHeight + 2, MAX_PX())}px`;
  }
  $effect(() => { void value; void el; fit(); });
  // dragging the corner takes over the height; clearing the text gives it back to the field
  function released() { if (!el) return; const auto = Math.min(el.scrollHeight + 2, MAX_PX()); manual = Math.abs(el.offsetHeight - auto) > 6; }
  $effect(() => { if (!value) { manual = false; fit(); } });
  $effect(() => { if (negOpen === false && negative.trim()) negOpen = true; });

  function key(e: KeyboardEvent) { if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); onsubmit?.(); } }
  async function copy() { try { await navigator.clipboard.writeText(value); copied = true; setTimeout(() => (copied = false), 1500); } catch { /* clipboard not allowed here */ } }
</script>

<div class="pc">
  <div class="lh">
    <label for={`${id}-text`}>{label}</label>
    <span class="tools">
      <button type="button" class="tb" onclick={copy} disabled={!value} title="Copy the prompt" aria-label="Copy the prompt"><Icon name={copied ? 'check' : 'copy'} size={14} /></button>
      <button type="button" class="tb" onclick={() => (big = true)} title="Edit in a larger window" aria-label="Edit the prompt in a larger window"><Icon name="expand" size={14} /></button>
    </span>
  </div>
  <textarea id={`${id}-text`} class="input txt" class:over bind:this={el} bind:value {placeholder} {disabled} spellcheck="true" rows="6" onkeydown={key} onpointerup={released}
    aria-describedby={`${id}-info`} aria-invalid={over || undefined} data-testid="prompt"></textarea>
  <div class="info" id={`${id}-info`}>
    <span class="tiny muted">{hint || 'Ctrl+Enter generates.'}</span>
    <span class="tiny count" class:warn={near && !over} class:bad={over} role={over ? 'alert' : undefined}>{words} {words === 1 ? 'word' : 'words'} · {value.length.toLocaleString()} / {max.toLocaleString()}{over ? ' (too long)' : ''}</span>
  </div>

  {#if showNegative}
    <div class="neg">
      {#if !negOpen}
        <button type="button" class="link" onclick={() => (negOpen = true)} aria-expanded="false" data-testid="neg-open"><Icon name="plus" size={13} /> Leave out</button>
      {:else}
        <label for={`${id}-neg`}>Leave out <span class="muted">what the result should not contain</span></label>
        <textarea id={`${id}-neg`} class="input ntxt" rows="2" bind:value={negative} {disabled} spellcheck="true" placeholder="Blurry, extra fingers, text, watermark"></textarea>
      {/if}
    </div>
  {/if}
</div>

<Modal bind:open={big} title={label} wide>
  <div class="bigwrap">
    <textarea class="input bigt" bind:value placeholder={placeholder} spellcheck="true" onkeydown={key} aria-label={label}></textarea>
    {#if showNegative}
      <label class="nl" for={`${id}-bneg`}>Leave out <span class="muted">what the result should not contain</span></label>
      <textarea id={`${id}-bneg`} class="input bigneg" rows="3" bind:value={negative} spellcheck="true"></textarea>
    {/if}
  </div>
  {#snippet footer()}
    <span class="tiny count" class:bad={over} style="margin-right:auto">{words} {words === 1 ? 'word' : 'words'} · {value.length.toLocaleString()} / {max.toLocaleString()}</span>
    <button type="button" class="btn primary" onclick={() => (big = false)}>Done</button>
  {/snippet}
</Modal>

<style>
  .pc { display: grid; gap: 6px; min-width: 0; }
  .lh { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .lh label { font-weight: 600; font-size: 14px; }
  .tools { display: inline-flex; gap: 2px; }
  .tb { all: unset; box-sizing: border-box; display: grid; place-items: center; width: 28px; height: 28px; border-radius: var(--radius-sm); cursor: pointer; color: var(--fg-muted); }
  .tb:hover:not(:disabled) { background: var(--hover); color: var(--fg); } .tb:disabled { opacity: 0.4; cursor: default; } .tb:focus-visible { outline: 2px solid var(--accent); }
  .txt { display: block; width: 100%; box-sizing: border-box; min-height: 150px; max-height: 70vh; resize: vertical; overflow-y: auto; font-size: 15px; line-height: 1.6; padding: 12px 14px; white-space: pre-wrap; overflow-wrap: anywhere; tab-size: 2; }
  .txt.over { border-color: var(--danger); }
  .info { display: flex; justify-content: space-between; gap: 12px; flex-wrap: wrap; }
  .count { font-variant-numeric: tabular-nums; color: var(--fg-muted); } .count.warn { color: var(--warn); } .count.bad { color: var(--danger); font-weight: 600; }
  .neg { display: grid; gap: 4px; margin-top: 4px; } .neg label { font-size: 13px; font-weight: 600; } .neg label .muted { font-weight: 400; }
  .ntxt { resize: vertical; font-size: 14px; line-height: 1.5; min-height: 64px; max-height: 240px; }
  .link { all: unset; cursor: pointer; display: inline-flex; align-items: center; gap: 4px; font-size: 13px; color: var(--fg-2); width: fit-content; padding: 2px 4px; border-radius: var(--radius-sm); }
  .link:hover { color: var(--fg); background: var(--hover); } .link:focus-visible { outline: 2px solid var(--accent); }
  .bigwrap { display: grid; gap: 8px; }
  .bigt { height: min(52vh, 520px); resize: vertical; font-size: 15px; line-height: 1.65; padding: 14px 16px; white-space: pre-wrap; overflow-wrap: anywhere; }
  .nl { font-size: 13px; font-weight: 600; } .nl .muted { font-weight: 400; } .bigneg { resize: vertical; font-size: 14px; line-height: 1.5; }
</style>
