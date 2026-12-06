<script lang="ts">
  // Interactive Plugins & Capabilities popover shared by Work landing toolbar and active composer/conversation bars.
  // Exposes Web search depth (Off | Standard | Deep), Academic search, Image generation, honest Browser & Terminal
  // runtime readiness, Skill insertion (without overwriting existing text), and expandable MCP server details.
  import Icon from '$lib/components/Icon.svelte';
  import { can } from '$lib/session.svelte';
  import { w2 } from '$lib/work2/store.svelte';
  import type { CapabilitiesRec } from '$lib/work2/client';
  import type { ResearchPrefs } from '$lib/work2/types';

  let {
    capabilities = null,
    researchPrefs = null,
    imageGen = false,
    scope = 'landing',
    highlightId = null,
    onResearchChange,
    onImageGenChange,
    onInsertSkill,
    onClose
  }: {
    capabilities?: CapabilitiesRec | null;
    researchPrefs?: ResearchPrefs | null;
    imageGen?: boolean;
    scope?: 'landing' | 'composer' | 'conversation';
    highlightId?: string | null;
    onResearchChange?: (next: ResearchPrefs) => void;
    onImageGenChange?: (on: boolean) => void;
    onInsertSkill?: (skillName: string) => void;
    onClose?: () => void;
  } = $props();

  let expandedMcp = $state<Record<string, boolean>>({});

  const webReady = $derived(!!capabilities?.web_search);
  const acadReady = $derived(!!capabilities?.academic_search);
  const imgReady = $derived(!!capabilities?.image_generation);
  const browserReady = $derived(!!capabilities?.browser);
  const shellReady = $derived(!!capabilities?.sandbox_shell);
  const skills = $derived(capabilities?.skills ?? []);
  const mcpServers = $derived(capabilities?.mcp_servers ?? []);

  const currentDepth = $derived<'off' | 'standard' | 'deep'>(
    researchPrefs?.depth === 'deep' ? 'deep' : researchPrefs?.depth ? 'standard' : 'off'
  );
  const academicOn = $derived(!!researchPrefs?.academic);

  function setDepth(d: 'off' | 'standard' | 'deep') {
    if (!webReady) return;
    const next: ResearchPrefs = { ...(researchPrefs ?? {}) };
    if (d === 'off') {
      delete next.depth;
    } else {
      next.depth = d;
    }
    onResearchChange?.(next);
  }

  function toggleAcademic() {
    if (!acadReady) return;
    const next: ResearchPrefs = { ...(researchPrefs ?? {}) };
    if (academicOn) {
      delete next.academic;
    } else {
      next.academic = true;
      if (!next.depth && webReady) next.depth = 'standard';
    }
    onResearchChange?.(next);
  }

  function toggleImage() {
    if (!imgReady) return;
    onImageGenChange?.(!imageGen);
  }

  function pickSkill(name: string) {
    onInsertSkill?.(name);
    onClose?.();
  }

  function toggleMcp(id: string) {
    expandedMcp = { ...expandedMcp, [id]: !expandedMcp[id] };
  }

  function toolCountOf(srv: CapabilitiesRec['mcp_servers'][number]): number | null {
    const raw = srv as unknown as { tool_count?: number; tools?: unknown[] };
    if (typeof raw.tool_count === 'number') return raw.tool_count;
    if (Array.isArray(raw.tools)) return raw.tools.length;
    return null;
  }

  const configHref = $derived(
    can('admin.settings.view') ? '/admin/access' : w2.profileId ? `/work/profile/${encodeURIComponent(w2.profileId)}` : '/account'
  );
  const configLabel = $derived(can('admin.settings.view') ? 'Admin settings' : w2.profileId ? 'Profile tools' : 'Account');
</script>

<div
  class="pp"
  role={scope === 'landing' ? 'dialog' : 'region'}
  aria-label="Plugins & Tools"
  data-scope={scope}
  data-testid="plugins-popover"
>
  <div class="pp-hd">
    <span class="pp-ttl">Plugins &amp; Tools</span>
    {#if currentDepth !== 'off' || academicOn || imageGen}
      <button
        type="button"
        class="pp-clr"
        onclick={() => {
          onResearchChange?.({});
          if (imageGen) onImageGenChange?.(false);
        }}
      >
        Reset
      </button>
    {/if}
  </div>

  <div class="pp-sec">
    <div class="pp-row">
      <div class="pp-lbl">
        <Icon name="globe" size={14} />
        <span>Web search</span>
      </div>
      {#if webReady}
        <div class="seg" role="radiogroup" aria-label="Web search depth">
          {#each [
            ['off', 'Off'],
            ['standard', 'Standard'],
            ['deep', 'Deep']
          ] as [id, label] (id)}
            <button
              type="button"
              role="radio"
              aria-checked={currentDepth === id}
              class="seg-btn"
              class:on={currentDepth === id}
              data-research-depth={id}
              onclick={() => setDepth(id as 'off' | 'standard' | 'deep')}
            >
              {label}
            </button>
          {/each}
        </div>
      {:else}
        <span class="st-pill off">Unavailable</span>
      {/if}
    </div>

    <div class="pp-row">
      <div class="pp-lbl">
        <Icon name="knowledge" size={14} />
        <span>Academic search</span>
      </div>
      {#if acadReady}
        <button
          type="button"
          role="switch"
          aria-checked={academicOn}
          class="sw"
          class:on={academicOn}
          data-research-academic
          onclick={toggleAcademic}
        >
          <span class="sw-knob"></span>
          <span class="sr-only">{academicOn ? 'On' : 'Off'}</span>
        </button>
      {:else}
        <span class="st-pill off">Unavailable</span>
      {/if}
    </div>

    <div class="pp-row">
      <div class="pp-lbl">
        <Icon name="image" size={14} />
        <span>Image generation</span>
      </div>
      {#if imgReady}
        <button
          type="button"
          role="switch"
          aria-checked={imageGen}
          class="sw"
          class:on={imageGen}
          data-plugin-image
          onclick={toggleImage}
        >
          <span class="sw-knob"></span>
          <span class="sr-only">{imageGen ? 'On' : 'Off'}</span>
        </button>
      {:else}
        <span class="st-pill off">Unavailable</span>
      {/if}
    </div>

    <div class="pp-row">
      <div class="pp-lbl">
        <Icon name="terminal" size={14} />
        <span>Browser &amp; Terminal</span>
      </div>
      <span class="st-pill" class:ok={browserReady && shellReady} class:partial={browserReady !== shellReady} class:off={!browserReady && !shellReady}>
        {browserReady && shellReady ? 'Ready' : browserReady ? 'Browser only' : shellReady ? 'Terminal only' : 'Unavailable'}
      </span>
    </div>
  </div>

  {#if skills.length}
    <div class="pp-sec">
      <div class="pp-sub">Skills ({skills.length})</div>
      <ul class="pp-list">
        {#each skills as sk (sk.id)}
          <li>
            <button
              type="button"
              class="sk-btn"
              class:hl={highlightId === sk.id}
              onclick={() => pickSkill(sk.name)}
              title={sk.description || `Insert skill "${sk.name}"`}
            >
              <Icon name="work" size={13} />
              <span class="sk-nm">{sk.name}</span>
              {#if sk.scope}<span class="tag">{sk.scope}</span>{/if}
            </button>
          </li>
        {/each}
      </ul>
    </div>
  {/if}

  {#if mcpServers.length}
    <div class="pp-sec">
      <div class="pp-sub-row">
        <span class="pp-sub">MCP Servers ({mcpServers.length})</span>
        <a class="pp-link" href={configHref}>{configLabel}</a>
      </div>
      <ul class="pp-list">
        {#each mcpServers as srv (srv.id)}
          {@const open = !!expandedMcp[srv.id]}
          {@const count = toolCountOf(srv)}
          <li class="mcp-item" class:hl={highlightId === srv.id}>
            <button
              type="button"
              class="mcp-btn"
              aria-expanded={open}
              onclick={() => toggleMcp(srv.id)}
            >
              <span class="dot ok" aria-hidden="true"></span>
              <span class="sk-nm">{srv.label}</span>
              {#if count != null}<span class="tag">{count} {count === 1 ? 'tool' : 'tools'}</span>{:else}<span class="tag">Connected</span>{/if}
              <Icon name={open ? 'chevup' : 'chevdown'} size={12} />
            </button>
            {#if open}
              <div class="mcp-det">
                <p>{srv.description || 'Connected MCP server available to Work runs.'}</p>
              </div>
            {/if}
          </li>
        {/each}
      </ul>
    </div>
  {:else if !skills.length}
    <p class="pp-empty">No external MCP plugins or custom skills configured.</p>
  {/if}
</div>

<style>
  .pp { display: grid; gap: 10px; min-width: 276px; max-width: min(360px, 90vw); }
  .pp-hd { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .pp-ttl { font-size: 13px; font-weight: 600; color: var(--fg); }
  .pp-clr { all: unset; font-size: 12px; color: var(--link); cursor: pointer; }
  .pp-clr:hover { text-decoration: underline; }
  .pp-clr:focus-visible { outline: 2px solid var(--accent); border-radius: 2px; }

  .pp-sec { display: grid; gap: 6px; padding-top: 8px; border-top: 1px solid var(--border); }
  .pp-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; min-height: 28px; }
  .pp-lbl { display: inline-flex; align-items: center; gap: 7px; font-size: 13px; color: var(--fg); min-width: 0; }
  .pp-lbl :global(svg) { color: var(--fg-muted); flex: none; }

  .seg { display: inline-flex; padding: 2px; border-radius: 999px; background: var(--bg-2); border: 1px solid var(--border); }
  .seg-btn { all: unset; box-sizing: border-box; padding: 2px 8px; border-radius: 999px; font-size: 11.5px; font-weight: 500; color: var(--fg-muted); cursor: pointer; }
  .seg-btn:hover { color: var(--fg); }
  .seg-btn.on { background: var(--card-bg); color: var(--fg); box-shadow: var(--shadow-sm); }
  .seg-btn:focus-visible { outline: 2px solid var(--accent); }

  .sw {
    all: unset;
    box-sizing: border-box;
    position: relative;
    width: 34px;
    height: 20px;
    border-radius: 999px;
    background: var(--bg-2);
    border: 1px solid var(--border-strong);
    cursor: pointer;
    flex: none;
    transition: background-color var(--fast) var(--ease), border-color var(--fast) var(--ease);
  }
  .sw.on { background: var(--accent); border-color: var(--accent); }
  .sw:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .sw-knob {
    position: absolute;
    top: 2px;
    left: 2px;
    width: 14px;
    height: 14px;
    border-radius: 50%;
    background: var(--card-bg);
    box-shadow: var(--shadow-sm);
    transition: transform var(--fast) var(--ease);
  }
  .sw.on .sw-knob { transform: translateX(14px); background: var(--btn-primary-fg); }

  .st-pill { font-size: 11.5px; font-weight: 500; padding: 1px 7px; border-radius: 999px; background: var(--bg-2); color: var(--fg-muted); white-space: nowrap; }
  .st-pill.ok { background: var(--success-soft); color: var(--success); }
  .st-pill.partial { background: var(--info-soft); color: var(--info); }

  .pp-sub-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .pp-sub { font-size: 11.5px; font-weight: 600; color: var(--fg-muted); text-transform: uppercase; letter-spacing: 0.03em; }
  .pp-link { font-size: 12px; color: var(--link); text-decoration: none; }
  .pp-link:hover { text-decoration: underline; }

  .pp-list { list-style: none; margin: 0; padding: 0; display: grid; gap: 2px; max-height: 160px; overflow-y: auto; }
  .sk-btn, .mcp-btn {
    all: unset;
    box-sizing: border-box;
    display: flex;
    align-items: center;
    gap: 7px;
    width: 100%;
    min-height: 30px;
    padding: 4px 8px;
    border-radius: var(--radius-sm);
    font-size: 12.5px;
    color: var(--fg);
    cursor: pointer;
  }
  .sk-btn:hover, .sk-btn:focus-visible, .mcp-btn:hover, .mcp-btn:focus-visible { background: var(--hover); outline: none; }
  .sk-btn.hl, .mcp-item.hl { background: var(--selected); border-radius: var(--radius-sm); }
  .sk-nm { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .tag { font-size: 11px; color: var(--fg-muted); background: var(--bg-2); padding: 0 6px; border-radius: 999px; line-height: 17px; flex: none; }
  .dot { width: 6px; height: 6px; border-radius: 50%; background: var(--success); flex: none; }
  .mcp-det { padding: 2px 8px 6px 20px; font-size: 12px; color: var(--fg-muted); line-height: 1.4; }
  .mcp-det p { margin: 0; }
  .pp-empty { margin: 0; padding-top: 6px; border-top: 1px solid var(--border); font-size: 12px; color: var(--fg-muted); }
</style>
