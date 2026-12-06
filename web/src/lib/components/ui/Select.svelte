<script lang="ts">
  // Unified custom Select primitive replacing native OS <select> elements:
  // Keyboard-navigable (ArrowUp/Down/Home/End/Enter/Escape/Tab), optional search filter,
  // viewport-clamped via Popover, and styled purely with Semechka design tokens.
  import { tick } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import Popover from './Popover.svelte';

  export type SelectOption = {
    value: string;
    label: string;
    hint?: string;
    disabled?: boolean;
  };

  let {
    id,
    value = $bindable(''),
    options = [],
    placeholder = 'Select…',
    searchable = false,
    disabled = false,
    compact = false,
    quiet = false,
    ariaLabel,
    ariaLabelledby,
    testid,
    class: extraClass = '',
    onchange
  }: {
    id?: string;
    value?: string | null;
    options: SelectOption[];
    placeholder?: string;
    searchable?: boolean;
    disabled?: boolean;
    compact?: boolean;
    quiet?: boolean;
    ariaLabel?: string;
    ariaLabelledby?: string;
    testid?: string;
    class?: string;
    onchange?: (v: string) => void;
  } = $props();

  const uid = Math.random().toString(36).slice(2, 8);
  let open = $state(false);
  let query = $state('');
  let activeIdx = $state(0);
  let trigBtn: HTMLButtonElement | undefined = $state();
  let searchEl: HTMLInputElement | undefined = $state();
  let listEl: HTMLDivElement | undefined = $state();

  const showSearch = $derived(searchable || options.length > 10);
  const currentOpt = $derived(options.find((o) => o.value === (value ?? '')) ?? null);
  const filtered = $derived.by(() => {
    const q = query.trim().toLowerCase();
    if (!q) return options;
    return options.filter((o) => o.label.toLowerCase().includes(q) || (o.hint ?? '').toLowerCase().includes(q));
  });

  function scrollActive() {
    void tick().then(() => {
      const el = listEl?.querySelector<HTMLElement>(`[data-sel-idx="${activeIdx}"]`);
      el?.scrollIntoView({ block: 'nearest' });
    });
  }

  async function openSelect() {
    if (disabled || !options.length) return;
    query = '';
    open = true;
    const cur = options.findIndex((o) => o.value === (value ?? '') && !o.disabled);
    activeIdx = cur >= 0 ? cur : Math.max(0, options.findIndex((o) => !o.disabled));
    await tick();
    if (showSearch) {
      searchEl?.focus();
    } else {
      listEl?.focus();
    }
    scrollActive();
  }

  function closeSelect(restore = true) {
    if (!open) return;
    open = false;
    if (restore) void tick().then(() => trigBtn?.focus());
  }

  function choose(opt: SelectOption) {
    if (opt.disabled) return;
    value = opt.value;
    onchange?.(opt.value);
    closeSelect(true);
  }

  function move(step: 1 | -1) {
    if (!filtered.length) return;
    let next = activeIdx;
    for (let k = 0; k < filtered.length; k++) {
      next = (next + step + filtered.length) % filtered.length;
      if (!filtered[next]?.disabled) {
        activeIdx = next;
        scrollActive();
        return;
      }
    }
  }

  function handleTrigKey(e: KeyboardEvent) {
    if (disabled) return;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'Enter' || e.key === ' ') {
      if (!open) {
        e.preventDefault();
        void openSelect();
      }
    }
  }

  function handlePopKey(e: KeyboardEvent) {
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      move(1);
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      move(-1);
    } else if (e.key === 'Home') {
      e.preventDefault();
      const first = filtered.findIndex((o) => !o.disabled);
      if (first >= 0) { activeIdx = first; scrollActive(); }
    } else if (e.key === 'End') {
      e.preventDefault();
      for (let i = filtered.length - 1; i >= 0; i--) {
        if (!filtered[i]?.disabled) { activeIdx = i; scrollActive(); break; }
      }
    } else if (e.key === 'Enter') {
      e.preventDefault();
      const opt = filtered[activeIdx];
      if (opt && !opt.disabled) choose(opt);
    } else if (e.key === ' ' && !showSearch) {
      e.preventDefault();
      const opt = filtered[activeIdx];
      if (opt && !opt.disabled) choose(opt);
    } else if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      closeSelect(true);
    } else if (e.key === 'Tab') {
      closeSelect(false);
    }
  }
</script>

<div class="ui-sel {extraClass}" class:compact class:quiet>
  <button
    type="button"
    {id}
    bind:this={trigBtn}
    class="ui-sel-trig"
    class:open
    class:placeholder={!currentOpt}
    {disabled}
    aria-haspopup="listbox"
    aria-expanded={open}
    aria-controls={open ? `ui-sel-lb-${uid}` : undefined}
    aria-label={ariaLabel}
    aria-labelledby={ariaLabelledby}
    data-testid={testid}
    onclick={() => (open ? closeSelect(true) : openSelect())}
    onkeydown={handleTrigKey}
  >
    <span class="ui-sel-val">{currentOpt?.label ?? placeholder}</span>
    <span class="ui-sel-chev" aria-hidden="true"><Icon name="chevdown" size={13} /></span>
  </button>

  <Popover
    bind:open
    anchor={trigBtn}
    align="left"
    role="dialog"
    ariaLabel={ariaLabel || currentOpt?.label || placeholder}
    width={Math.max(trigBtn?.offsetWidth ?? 200, 200)}
    maxHeight={300}
    onkeydown={handlePopKey}
  >
    {#if showSearch}
      <div class="ui-sel-srch">
        <Icon name="search" size={14} />
        <input
          bind:this={searchEl}
          type="search"
          bind:value={query}
          oninput={() => { activeIdx = Math.max(0, filtered.findIndex((o) => !o.disabled)); }}
          placeholder="Filter…"
          aria-label="Filter options"
          aria-controls={`ui-sel-lb-${uid}`}
          aria-activedescendant={filtered[activeIdx] ? `ui-sel-opt-${uid}-${activeIdx}` : undefined}
        />
      </div>
    {/if}
    <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
    <div
      bind:this={listEl}
      id={`ui-sel-lb-${uid}`}
      class="ui-sel-list"
      role="listbox"
      tabindex={showSearch ? -1 : 0}
      aria-activedescendant={filtered[activeIdx] ? `ui-sel-opt-${uid}-${activeIdx}` : undefined}
    >
      {#each filtered as opt, i (opt.value)}
        {@const selected = opt.value === (value ?? '')}
        {@const focused = i === activeIdx}
        <!-- svelte-ignore a11y_click_events_have_key_events -->
        <div
          id={`ui-sel-opt-${uid}-${i}`}
          data-sel-idx={i}
          role="option"
          tabindex="-1"
          aria-selected={selected}
          aria-disabled={opt.disabled || undefined}
          class="ui-sel-opt"
          class:selected
          class:focused
          class:disabled={opt.disabled}
          onpointermove={() => { if (!opt.disabled) activeIdx = i; }}
          onclick={() => choose(opt)}
        >
          <span class="ui-sel-otx">
            <span class="ui-sel-olb">{opt.label}</span>
            {#if opt.hint}<span class="ui-sel-ohn">{opt.hint}</span>{/if}
          </span>
          <span class="ui-sel-ck" aria-hidden="true">
            {#if selected}<Icon name="check" size={14} />{/if}
          </span>
        </div>
      {:else}
        <p class="ui-sel-empty">No matching options.</p>
      {/each}
    </div>
  </Popover>
</div>

<style>
  .ui-sel {
    display: inline-flex;
    min-width: 0;
    max-width: 100%;
  }
  .ui-sel-trig {
    all: unset;
    box-sizing: border-box;
    display: inline-flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    width: 100%;
    min-width: 0;
    min-height: 32px;
    padding: 0 10px;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border-strong);
    background: var(--card-bg);
    color: var(--fg);
    font-size: 13px;
    cursor: pointer;
    transition: background-color var(--fast) var(--ease), border-color var(--fast) var(--ease);
  }
  .ui-sel.compact .ui-sel-trig {
    min-height: 28px;
    padding: 0 8px;
    font-size: 12.5px;
  }
  .ui-sel.quiet .ui-sel-trig {
    border-color: transparent;
    background: transparent;
    border-radius: 999px;
    color: var(--fg-2);
    padding: 0 10px;
  }
  .ui-sel.quiet .ui-sel-trig:hover:not(:disabled),
  .ui-sel.quiet .ui-sel-trig.open {
    background: var(--hover);
    color: var(--fg);
  }
  .ui-sel-trig:hover:not(:disabled) {
    background: var(--hover);
  }
  .ui-sel-trig:focus-visible {
    outline: 2px solid var(--accent);
    outline-offset: 1px;
  }
  .ui-sel-trig:disabled {
    opacity: 0.55;
    cursor: not-allowed;
  }
  .ui-sel-trig.placeholder .ui-sel-val {
    color: var(--fg-muted);
  }
  .ui-sel-val {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .ui-sel-chev {
    display: grid;
    place-items: center;
    flex: none;
    color: var(--fg-muted);
  }
  .ui-sel-srch {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 6px 8px;
    border-bottom: 1px solid var(--border);
    color: var(--fg-muted);
  }
  .ui-sel-srch input {
    all: unset;
    flex: 1;
    min-width: 0;
    font-size: 13px;
    color: var(--fg);
  }
  .ui-sel-srch input::placeholder {
    color: var(--fg-muted);
  }
  .ui-sel-list {
    display: grid;
    gap: 1px;
    padding: 4px;
    outline: none;
  }
  .ui-sel-opt {
    display: flex;
    align-items: center;
    gap: 8px;
    min-height: 32px;
    padding: 5px 8px;
    border-radius: var(--radius-sm);
    cursor: pointer;
    font-size: 13px;
    color: var(--fg);
  }
  .ui-sel-opt.focused {
    background: var(--hover);
  }
  .ui-sel-opt.selected {
    background: var(--selected);
  }
  .ui-sel-opt.disabled {
    opacity: 0.45;
    cursor: not-allowed;
  }
  .ui-sel-otx {
    flex: 1;
    min-width: 0;
    display: grid;
    gap: 1px;
  }
  .ui-sel-olb {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .ui-sel-ohn {
    font-size: 11.5px;
    color: var(--fg-muted);
  }
  .ui-sel-ck {
    display: grid;
    place-items: center;
    width: 14px;
    flex: none;
    color: var(--fg);
  }
  .ui-sel-empty {
    margin: 0;
    padding: 8px 10px;
    font-size: 12.5px;
    color: var(--fg-muted);
  }
  @media (pointer: coarse) {
    .ui-sel-trig {
      min-height: 40px;
    }
    .ui-sel-opt {
      min-height: 40px;
    }
  }
</style>
