<script lang="ts">
  // Structured '+' capabilities menu for WorkComposer, gated honestly by w2.capabilities and app.me.ui.
  import Icon from '$lib/components/Icon.svelte';
  import { app } from '$lib/session.svelte';
  import { w2 } from '$lib/work2/store.svelte';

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
  const canWeb = $derived(caps ? caps.web_search : !!ui?.composer?.web_search);
  const canAcademic = $derived(caps ? caps.academic_search : false);
  const mcpServers = $derived(caps?.mcp_servers ?? []);
  const skills = $derived(caps?.skills ?? []);

  const DEPTHS: { id: 'quick' | 'standard' | 'deep'; label: string }[] = [
    { id: 'quick', label: 'Quick' },
    { id: 'standard', label: 'Standard' },
    { id: 'deep', label: 'Deep' }
  ];

  function focusFirst(node: HTMLElement) {
    node.querySelector<HTMLElement>('[role="menuitem"], button')?.focus();
  }

  function menuKey(e: KeyboardEvent) {
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      onClose();
    }
  }
</script>

<div class="acm" role="menu" tabindex="-1" aria-label="Capabilities and attachments" use:focusFirst onkeydown={menuKey} data-testid="attach-cap-menu">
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

  {#if canWeb}
    <div class="sec" role="group" aria-label="Web search depth">
      <div class="sec-hd">
        <Icon name="globe" size={14} />
        <span class="sec-ttl">Web search</span>
        {#if researchDepth || academic}
          <button type="button" class="clr" onclick={() => onSetResearch(null, false)}>Reset</button>
        {/if}
      </div>
      <div class="pills">
        {#each DEPTHS as d (d.id)}
          <button
            type="button"
            class="pill"
            class:on={researchDepth === d.id}
            aria-pressed={researchDepth === d.id}
            onclick={() => onSetResearch(researchDepth === d.id ? null : d.id, academic)}
            data-research-depth={d.id}
          >
            {d.label}
          </button>
        {/each}
        {#if canAcademic}
          <button
            type="button"
            class="pill"
            class:on={academic}
            aria-pressed={academic}
            onclick={() => onSetResearch(researchDepth ?? 'standard', !academic)}
            data-research-academic
          >
            Academic
          </button>
        {/if}
      </div>
    </div>
  {/if}

  {#if mcpServers.length || skills.length}
    <div class="sec" role="group" aria-label="Skills and plugins">
      <div class="sec-hd">
        <Icon name="plugin" size={14} />
        <span class="sec-ttl">Skills &amp; Plugins</span>
      </div>
      <div class="cap-list">
        {#each skills as sk (sk.id)}
          <button
            type="button"
            class="mini-row"
            role="menuitem"
            onclick={() => onSelectSkill(sk.name)}
            title={sk.description || sk.name}
          >
            <span class="mini-name">{sk.name}</span>
            {#if sk.scope}<span class="mini-tag">{sk.scope}</span>{/if}
          </button>
        {/each}
        {#each mcpServers as m (m.id)}
          <div class="mini-row static" title={m.description || m.label}>
            <span class="dot" aria-hidden="true"></span>
            <span class="mini-name">{m.label}</span>
            <span class="mini-tag">MCP</span>
          </div>
        {/each}
      </div>
    </div>
  {/if}
</div>

<style>
  .acm {
    display: grid;
    gap: 2px;
    min-width: 280px;
    max-width: min(340px, 88vw);
    max-height: min(360px, calc(100dvh - 140px));
    overflow-y: auto;
    overscroll-behavior: contain;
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

  .sec {
    margin-top: 4px;
    padding: 8px 10px 6px;
    border-top: 1px solid var(--border);
    display: grid;
    gap: 6px;
  }
  .sec-hd {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 12px;
    font-weight: 600;
    color: var(--fg-2);
  }
  .sec-ttl { flex: 1; }
  .clr {
    all: unset;
    font-size: 11.5px;
    font-weight: 500;
    color: var(--link);
    cursor: pointer;
  }
  .clr:hover { text-decoration: underline; }
  .pills { display: flex; flex-wrap: wrap; gap: 4px; }
  .pill {
    all: unset;
    box-sizing: border-box;
    padding: 3px 9px;
    border-radius: 999px;
    font-size: 12px;
    font-weight: 500;
    background: var(--bg-2);
    border: 1px solid var(--border);
    color: var(--fg-2);
    cursor: pointer;
  }
  .pill:hover { background: var(--hover); color: var(--fg); }
  .pill.on { background: var(--selected); border-color: var(--accent); color: var(--fg); }
  .pill:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }

  .cap-list { display: grid; gap: 2px; max-height: 140px; overflow-y: auto; }
  .mini-row {
    all: unset;
    box-sizing: border-box;
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 5px 6px;
    border-radius: var(--radius-sm);
    font-size: 12.5px;
    color: var(--fg);
    cursor: pointer;
  }
  .mini-row:not(.static):hover, .mini-row:not(.static):focus-visible { background: var(--hover); outline: none; }
  .mini-row.static { cursor: default; color: var(--fg-2); }
  .mini-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .mini-tag { font-size: 11px; color: var(--fg-muted); background: var(--bg-2); padding: 0 5px; border-radius: 999px; }
  .dot { width: 6px; height: 6px; border-radius: 50%; background: var(--success); flex: none; }
</style>
