<script lang="ts">
  // Unified accessible Menu primitive built on Popover:
  // Supports declarative items or slotted [role="menuitem"] / [role="menuitemradio"] children,
  // ArrowUp/ArrowDown/Home/End/Escape/Tab keyboard navigation, and crisp 34px (28px compact) rows.
  import { tick, type Snippet } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import Popover from './Popover.svelte';

  export type MenuItem = {
    id: string;
    label?: string;
    hint?: string;
    icon?: string;
    checked?: boolean;
    role?: 'menuitem' | 'menuitemradio';
    danger?: boolean;
    disabled?: boolean;
    separator?: boolean;
    href?: string;
    download?: string | boolean;
    testid?: string;
    onclick?: () => void;
  };

  let {
    items,
    open = $bindable(false),
    anchor = null,
    verticalAnchor = null,
    align = 'left',
    placement = 'auto',
    compact = false,
    width,
    ariaLabel,
    testid,
    onclose,
    children
  }: {
    items?: MenuItem[];
    open?: boolean;
    anchor?: HTMLElement | null;
    verticalAnchor?: HTMLElement | null;
    align?: 'left' | 'right';
    placement?: 'auto' | 'up' | 'down';
    compact?: boolean;
    width?: number | string;
    ariaLabel?: string;
    testid?: string;
    onclose?: () => void;
    children?: Snippet;
  } = $props();

  let wrapEl: HTMLDivElement | undefined = $state();

  function focusableItems(): HTMLElement[] {
    if (!wrapEl) return [];
    return [...wrapEl.querySelectorAll<HTMLElement>('[role="menuitem"]:not(:disabled):not([aria-disabled="true"]), [role="menuitemradio"]:not(:disabled):not([aria-disabled="true"])')];
  }

  $effect(() => {
    if (!open) return;
    void tick().then(() => {
      const list = focusableItems();
      const target = list.find((el) => el.getAttribute('aria-checked') === 'true') ?? list[0];
      target?.focus();
    });
  });

  function close(restore = true) {
    if (!open) return;
    open = false;
    onclose?.();
    if (restore && anchor?.isConnected) {
      void tick().then(() => anchor?.focus());
    }
  }

  function handleKeyDown(e: KeyboardEvent) {
    const list = focusableItems();
    const cur = document.activeElement as HTMLElement | null;
    const idx = cur ? list.indexOf(cur) : -1;

    if (e.key === 'ArrowDown') {
      if (!list.length) return;
      e.preventDefault();
      list[(idx + 1) % list.length]?.focus();
    } else if (e.key === 'ArrowUp') {
      if (!list.length) return;
      e.preventDefault();
      list[(idx - 1 + list.length) % list.length]?.focus();
    } else if (e.key === 'Home') {
      if (!list.length) return;
      e.preventDefault();
      list[0]?.focus();
    } else if (e.key === 'End') {
      if (!list.length) return;
      e.preventDefault();
      list[list.length - 1]?.focus();
    } else if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      close(true);
    } else if (e.key === 'Tab') {
      close(false);
    }
  }

  function triggerItem(item: MenuItem) {
    if (item.disabled) return;
    item.onclick?.();
    close(true);
  }
</script>

<Popover
  bind:open
  {anchor}
  {verticalAnchor}
  {align}
  {placement}
  {ariaLabel}
  role="menu"
  width={width ?? 'max-content'}
  maxHeight={380}
  {testid}
  {onclose}
  onkeydown={handleKeyDown}
>
  <div bind:this={wrapEl} class="ui-menu" class:compact>
    {#if items?.length}
      {#each items as item (item.id)}
        {#if item.separator}
          <hr class="ui-msep" />
        {:else if item.href}
          <a
            class="ui-mitem"
            class:danger={item.danger}
            role={item.role ?? 'menuitem'}
            href={item.href}
            download={item.download}
            data-testid={item.testid}
            onclick={() => close(true)}
          >
            {#if item.icon}
              <span class="ui-mico" aria-hidden="true"><Icon name={item.icon} size={15} /></span>
            {/if}
            <span class="ui-mtx">
              <span class="ui-mlb">{item.label}</span>
              {#if item.hint}<span class="ui-mhn">{item.hint}</span>{/if}
            </span>
          </a>
        {:else}
          <button
            type="button"
            class="ui-mitem"
            class:danger={item.danger}
            class:checked={item.checked}
            role={item.role ?? 'menuitem'}
            aria-checked={item.role === 'menuitemradio' ? !!item.checked : undefined}
            disabled={item.disabled}
            data-testid={item.testid}
            onclick={() => triggerItem(item)}
          >
            {#if item.role === 'menuitemradio'}
              <span class="ui-mck" aria-hidden="true">
                {#if item.checked}<Icon name="check" size={14} />{/if}
              </span>
            {/if}
            {#if item.icon}
              <span class="ui-mico" aria-hidden="true"><Icon name={item.icon} size={15} /></span>
            {/if}
            <span class="ui-mtx">
              <span class="ui-mlb">{item.label}</span>
              {#if item.hint}<span class="ui-mhn">{item.hint}</span>{/if}
            </span>
          </button>
        {/if}
      {/each}
    {:else}
      {@render children?.()}
    {/if}
  </div>
</Popover>

<style>
  .ui-menu {
    display: grid;
    gap: 1px;
    padding: 4px;
    min-width: 184px;
  }
  .ui-msep {
    border: 0;
    border-top: 1px solid var(--border);
    margin: 3px 0;
  }
  .ui-mitem,
  .ui-menu :global([role='menuitem']),
  .ui-menu :global([role='menuitemradio']) {
    all: unset;
    box-sizing: border-box;
    display: flex;
    align-items: center;
    gap: 8px;
    width: 100%;
    min-height: 34px;
    padding: 5px 10px;
    border-radius: var(--radius-sm);
    font-size: 13px;
    line-height: 1.35;
    color: var(--fg);
    cursor: pointer;
    text-decoration: none;
  }
  .ui-menu.compact .ui-mitem,
  .ui-menu.compact :global([role='menuitem']),
  .ui-menu.compact :global([role='menuitemradio']) {
    min-height: 28px;
    padding: 4px 8px;
  }
  .ui-mitem:hover:not(:disabled),
  .ui-mitem:focus-visible,
  .ui-menu :global([role='menuitem']:hover:not(:disabled)),
  .ui-menu :global([role='menuitem']:focus-visible),
  .ui-menu :global([role='menuitemradio']:hover:not(:disabled)),
  .ui-menu :global([role='menuitemradio']:focus-visible) {
    background: var(--hover);
    outline: none;
  }
  .ui-mitem:disabled {
    opacity: 0.5;
    cursor: not-allowed;
  }
  .ui-mitem.danger,
  .ui-menu :global(.danger) {
    color: var(--danger);
  }
  .ui-mico {
    display: grid;
    place-items: center;
    flex: none;
    color: var(--fg-muted);
  }
  .ui-mitem.danger .ui-mico {
    color: var(--danger);
  }
  .ui-mck {
    display: grid;
    place-items: center;
    width: 14px;
    flex: none;
    color: var(--fg);
  }
  .ui-mtx {
    display: grid;
    gap: 1px;
    min-width: 0;
    flex: 1;
  }
  .ui-mlb {
    font-weight: 500;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .ui-mhn {
    font-size: 11.5px;
    color: var(--fg-muted);
    line-height: 1.3;
  }
  @media (pointer: coarse) {
    .ui-mitem,
    .ui-menu :global([role='menuitem']),
    .ui-menu :global([role='menuitemradio']) {
      min-height: 40px;
    }
  }
</style>
