<script lang="ts">
  // Unified Files menu shared across Work landing toolbar, RightPanel Sources, and composer:
  // Consistent entries regardless of whether a project is active.
  import { tick } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';

  let {
    hasProject = false,
    hasConversation = false,
    hasLibrary = false,
    onUpload,
    onBrowseWorkspace,
    onAddKnowledge,
    onPickLibrary,
    onClose
  }: {
    hasProject?: boolean;
    hasConversation?: boolean;
    hasLibrary?: boolean;
    onUpload: () => void;
    onBrowseWorkspace?: () => void;
    onAddKnowledge?: () => void;
    onPickLibrary?: () => void;
    onClose?: () => void;
  } = $props();

  let menuEl: HTMLDivElement | undefined = $state();

  function items(): HTMLElement[] {
    return [...(menuEl?.querySelectorAll<HTMLElement>('[role="menuitem"]:not(:disabled)') ?? [])];
  }

  $effect(() => {
    void tick().then(() => items()[0]?.focus());
  });

  function onKey(e: KeyboardEvent) {
    const list = items();
    const idx = list.indexOf(document.activeElement as HTMLElement);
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
      onClose?.();
    } else if (e.key === 'Tab') {
      onClose?.();
    }
  }
</script>

<!-- svelte-ignore a11y_interactive_supports_focus -->
<div bind:this={menuEl} class="fm" role="menu" aria-label="Files menu" tabindex="-1" onkeydown={onKey} data-testid="files-menu">
  <button
    type="button"
    class="fm-item"
    role="menuitem"
    onclick={() => { onUpload(); onClose?.(); }}
    data-testid="files-menu-upload"
  >
    <Icon name="upload" size={15} />
    <span>Upload from device</span>
  </button>

  {#if onBrowseWorkspace && (hasProject || hasConversation)}
    <button
      type="button"
      class="fm-item"
      role="menuitem"
      onclick={() => { onBrowseWorkspace(); onClose?.(); }}
      data-testid="files-menu-browse"
    >
      <Icon name="folder" size={15} />
      <span>Browse workspace files</span>
    </button>
  {/if}

  {#if hasProject && onAddKnowledge}
    <button
      type="button"
      class="fm-item"
      role="menuitem"
      onclick={() => { onAddKnowledge(); onClose?.(); }}
      data-testid="files-menu-knowledge"
    >
      <Icon name="knowledge" size={15} />
      <span>Add to project knowledge</span>
    </button>
  {/if}

  {#if hasLibrary && onPickLibrary}
    <button
      type="button"
      class="fm-item"
      role="menuitem"
      onclick={() => { onPickLibrary(); onClose?.(); }}
      data-testid="files-menu-library"
    >
      <Icon name="library" size={15} />
      <span>Choose from Library</span>
    </button>
  {/if}
</div>

<style>
  .fm { display: grid; gap: 1px; min-width: 212px; padding: 4px; }
  .fm-item {
    all: unset;
    box-sizing: border-box;
    display: flex;
    align-items: center;
    gap: 8px;
    width: 100%;
    min-height: 34px;
    padding: 0 10px;
    border-radius: var(--radius-sm);
    font-size: 13px;
    color: var(--fg);
    cursor: pointer;
  }
  .fm-item :global(svg) { color: var(--fg-muted); flex: none; }
  .fm-item:hover, .fm-item:focus-visible { background: var(--hover); outline: none; }
  @media (pointer: coarse) { .fm-item { min-height: 40px; } }
</style>
