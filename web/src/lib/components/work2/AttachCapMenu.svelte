<script lang="ts">
  // Structured '+' capabilities menu for WorkComposer: file attachments + interactive PluginsPopover controls.
  import { tick } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import PluginsPopover from './PluginsPopover.svelte';
  import { app } from '$lib/session.svelte';
  import { w2 } from '$lib/work2/store.svelte';
  import type { ResearchPrefs } from '$lib/work2/types';

  let {
    knowledgeLabel = 'knowledge',
    researchDepth = null,
    academic = false,
    imageHint = false,
    onAttachFiles,
    onOpenLibrary,
    onToggleImage,
    onSetResearch,
    onSelectSkill,
    onClose
  }: {
    knowledgeLabel?: string;
    researchDepth?: 'quick' | 'standard' | 'deep' | null;
    academic?: boolean;
    imageHint?: boolean;
    onAttachFiles: (to: 'conversation' | 'knowledge') => void;
    onOpenLibrary: () => void;
    onToggleImage: () => void;
    onSetResearch: (depth: 'quick' | 'standard' | 'deep' | null, academic: boolean) => void;
    onSelectSkill: (skillName: string) => void;
    onClose: () => void;
  } = $props();

  const caps = $derived(w2.capabilities);
  const ui = $derived(app.me?.ui);

  const canAttach = $derived(caps ? caps.attachments : ui?.composer?.attachments !== false);
  const canKnowledge = $derived(caps ? caps.knowledge : true);
  const canLibrary = $derived(caps ? caps.media_library : false);
  const canImage = $derived(caps ? caps.image_generation : !!ui?.operations?.image?.enabled);

  let menuEl: HTMLDivElement | undefined = $state();

  function menuItems(): HTMLElement[] {
    return [...(menuEl?.querySelectorAll<HTMLElement>('[role="menuitem"]:not(:disabled)') ?? [])];
  }

  $effect(() => {
    void tick().then(() => menuItems()[0]?.focus());
  });

  function menuKey(e: KeyboardEvent) {
    const list = menuItems();
    const cur = document.activeElement as HTMLElement | null;
    const idx = cur ? list.indexOf(cur) : -1;
    if (e.key === 'ArrowDown' && list.length) {
      e.preventDefault();
      list[(idx + 1) % list.length]?.focus();
    } else if (e.key === 'ArrowUp' && list.length) {
      e.preventDefault();
      list[(idx - 1 + list.length) % list.length]?.focus();
    } else if (e.key === 'Home' && list.length) {
      e.preventDefault();
      list[0]?.focus();
    } else if (e.key === 'End' && list.length) {
      e.preventDefault();
      list[list.length - 1]?.focus();
    } else if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      onClose();
    }
  }

  const effectiveResearch = $derived<ResearchPrefs>({
    ...(researchDepth ? { depth: researchDepth } : {}),
    ...(academic ? { academic: true } : {})
  });

  function handleResearchChange(next: ResearchPrefs) {
    onSetResearch(next.depth ?? null, !!next.academic);
  }
</script>

<div bind:this={menuEl} class="acm" role="menu" tabindex="-1" aria-label="Capabilities and attachments" onkeydown={menuKey} data-testid="attach-cap-menu">
  {#if canAttach}
    <button type="button" class="item" role="menuitem" onclick={() => onAttachFiles('conversation')} data-testid="cap-attach-files">
      <span class="ico"><Icon name="attach" size={16} /></span>
      <span class="txt">
        <span class="ttl">Add photos &amp; files</span>
        <span class="sub">Upload to this conversation's workspace</span>
      </span>
    </button>
  {/if}

  {#if canAttach && canKnowledge}
    <button type="button" class="item" role="menuitem" onclick={() => onAttachFiles('knowledge')} data-testid="cap-attach-knowledge">
      <span class="ico"><Icon name="knowledge" size={16} /></span>
      <span class="txt">
        <span class="ttl">Add to {knowledgeLabel}</span>
        <span class="sub">Indexed and searchable across conversations</span>
      </span>
    </button>
  {/if}

  {#if canLibrary}
    <button type="button" class="item" role="menuitem" onclick={onOpenLibrary} data-testid="cap-library">
      <span class="ico"><Icon name="library" size={16} /></span>
      <span class="txt">
        <span class="ttl">Add from library</span>
        <span class="sub">Attach saved pictures, videos, or audio</span>
      </span>
    </button>
  {/if}

  {#if canImage}
    <button type="button" class="item" class:active={imageHint} role="menuitem" onclick={onToggleImage} data-testid="cap-create-image">
      <span class="ico"><Icon name="image" size={16} /></span>
      <span class="txt">
        <span class="ttl">Create image</span>
        <span class="sub">Generate or edit images during this run</span>
      </span>
      {#if imageHint}<span class="chk"><Icon name="check" size={14} /></span>{/if}
    </button>
  {/if}

  <div class="plug-wrap">
    <PluginsPopover
      capabilities={caps}
      researchPrefs={effectiveResearch}
      imageGen={imageHint}
      scope="composer"
      onResearchChange={handleResearchChange}
      onImageGenChange={(on) => { if (on !== imageHint) onToggleImage(); }}
      onInsertSkill={onSelectSkill}
      {onClose}
    />
  </div>
</div>

<style>
  .acm {
    display: grid;
    gap: 2px;
    min-width: 284px;
    max-width: min(350px, 88vw);
    padding: 4px;
  }
  .item {
    all: unset;
    box-sizing: border-box;
    display: flex;
    align-items: flex-start;
    gap: 10px;
    padding: 8px 10px;
    border-radius: var(--radius-sm);
    cursor: pointer;
    color: var(--fg);
  }
  .item:hover, .item:focus-visible { background: var(--hover); outline: none; }
  .item.active { background: var(--selected); }
  .ico { flex: none; display: grid; place-items: center; width: 20px; height: 20px; margin-top: 1px; color: var(--fg-2); }
  .txt { flex: 1; min-width: 0; display: grid; gap: 1px; }
  .ttl { font-size: 13.5px; font-weight: 500; line-height: 1.3; }
  .sub { font-size: 12px; color: var(--fg-muted); line-height: 1.3; }
  .chk { flex: none; color: var(--accent); margin-top: 2px; }
  .plug-wrap { padding: 6px 8px 4px; border-top: 1px solid var(--border); margin-top: 4px; }
</style>
