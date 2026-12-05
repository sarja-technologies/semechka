<script lang="ts">
  // macOS-Spotlight-style universal search & command palette.
  // Opens on configured Spotlight shortcut (Ctrl+Space default) or Ctrl/Cmd+K.
  // Queries /api/search via W.universalSearch and merges local navigation & appearance commands.
  import { goto } from '$app/navigation';
  import { tick } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import { app } from '$lib/session.svelte';
  import {
    palette,
    allCommands,
    searchers,
    configuredSpotlightShortcut,
    matchesSpotlightShortcut,
    syncPaletteUser,
    getCachedSearch,
    setCachedSearch,
    resolveSearchHref,
    type Command
  } from '$lib/palette.svelte';
  import * as W from '$lib/work2/client';
  import type { UniversalSearchHit } from '$lib/work2/client';

  type FilterId =
    | 'all'
    | 'chats'
    | 'work'
    | 'messages'
    | 'projects'
    | 'artifacts'
    | 'files'
    | 'models'
    | 'plugins'
    | 'settings';

  type FilterDef = { id: FilterId; label: string; apiTypes?: string[] };

  const FILTERS: FilterDef[] = [
    { id: 'all', label: 'All' },
    { id: 'chats', label: 'Chats', apiTypes: ['conversations'] },
    { id: 'work', label: 'Work', apiTypes: ['conversations'] },
    { id: 'messages', label: 'Messages', apiTypes: ['messages'] },
    { id: 'projects', label: 'Projects', apiTypes: ['projects'] },
    { id: 'artifacts', label: 'Artifacts', apiTypes: ['artifacts'] },
    { id: 'files', label: 'Files', apiTypes: ['files'] },
    { id: 'models', label: 'Models', apiTypes: ['models'] },
    { id: 'plugins', label: 'Plugins', apiTypes: ['plugins'] },
    { id: 'settings', label: 'Settings', apiTypes: ['settings'] }
  ];

  type SpotlightItem = {
    id: string;
    group: string;
    label: string;
    subtitle?: string;
    snippet?: string;
    badge?: string;
    icon: string;
    updatedAt?: number;
    run: () => void | Promise<void>;
  };

  let q = $state('');
  let filter = $state<FilterId>('all');
  let sel = $state(0);
  let base = $state<Command[]>([]);
  let searchHits = $state<UniversalSearchHit[]>([]);
  let extraRemote = $state<Command[]>([]);
  let counts = $state<Record<string, number>>({});
  let elapsedMs = $state<number | null>(null);
  let pending = $state(false);
  let inputEl: HTMLInputElement | undefined = $state();
  let dlgEl: HTMLDivElement | undefined = $state();
  let opener: Element | null = null;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let reqSeq = 0;
  let ctl: AbortController | null = null;

  // Clear caches whenever signed-in user changes or logs out
  $effect(() => {
    void app.me?.user?.id;
    syncPaletteUser();
  });

  function globalKey(e: KeyboardEvent) {
    if (!app.me) return;
    if (matchesSpotlightShortcut(e)) {
      e.preventDefault();
      palette.open = !palette.open;
    }
  }

  $effect(() => {
    if (palette.open) {
      opener = document.activeElement;
      q = '';
      filter = 'all';
      sel = 0;
      searchHits = [];
      extraRemote = [];
      counts = {};
      elapsedMs = null;
      pending = false;
      base = allCommands();
      void tick().then(() => inputEl?.focus());
    } else {
      clearTimeout(timer);
      ctl?.abort();
      if (opener instanceof HTMLElement && opener.isConnected) {
        opener.focus();
      }
      opener = null;
    }
  });

  function hitIcon(kind: string): string {
    switch (kind) {
      case 'chat':
      case 'chat_message':
        return 'chat';
      case 'work':
      case 'work_message':
        return 'work';
      case 'project':
        return 'folder';
      case 'artifact':
        return 'file';
      case 'file':
      case 'library':
        return 'attach';
      case 'knowledge':
        return 'knowledge';
      case 'model':
        return 'cpu';
      case 'plugin':
        return 'plugin';
      case 'setting':
        return 'settings';
      default:
        return 'search';
    }
  }

  function hitBadge(kind: string): string {
    switch (kind) {
      case 'chat': return 'Chat';
      case 'chat_message': return 'Chat message';
      case 'work': return 'Work';
      case 'work_message': return 'Work message';
      case 'project': return 'Project';
      case 'artifact': return 'Artifact';
      case 'file': return 'File';
      case 'library': return 'Library';
      case 'knowledge': return 'Knowledge';
      case 'model': return 'Model';
      case 'plugin': return 'Plugin';
      case 'setting': return 'Setting';
      default: return kind;
    }
  }

  function relativeTime(ts?: number): string {
    if (!ts) return '';
    const diff = Math.max(0, Math.floor(Date.now() / 1000 - ts));
    if (diff < 60) return 'now';
    if (diff < 3600) return `${Math.floor(diff / 60)}m`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}h`;
    if (diff < 86400 * 7) return `${Math.floor(diff / 86400)}d`;
    const d = new Date(ts * 1000);
    return Number.isNaN(d.getTime()) ? '' : d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
  }

  function matchesFilter(hit: UniversalSearchHit, f: FilterId): boolean {
    if (f === 'all') return true;
    if (f === 'chats') return hit.kind === 'chat';
    if (f === 'work') return hit.kind === 'work';
    if (f === 'messages') return hit.kind === 'chat_message' || hit.kind === 'work_message';
    if (f === 'projects') return hit.kind === 'project';
    if (f === 'artifacts') return hit.kind === 'artifact';
    if (f === 'files') return hit.kind === 'file' || hit.kind === 'library';
    if (f === 'models') return hit.kind === 'model';
    if (f === 'plugins') return hit.kind === 'plugin';
    if (f === 'settings') return hit.kind === 'setting';
    return true;
  }

  const localCommands = $derived.by<SpotlightItem[]>(() => {
    if (filter !== 'all' && filter !== 'settings') return [];
    const words = q.toLowerCase().split(/[\s:]+/).filter(Boolean);
    const pool = filter === 'settings'
      ? base.filter((c) => c.group === 'Appearance' || c.group === 'Administration' || c.id === 'go:account')
      : base;
    if (!words.length) {
      return pool
        .filter((c) => c.group === 'Go to' || c.group === 'Actions' || c.group === 'Appearance')
        .slice(0, 12)
        .map((c) => ({
          id: c.id,
          group: c.group,
          label: c.label,
          subtitle: c.hint,
          icon: c.icon ?? 'nav',
          run: c.run
        }));
    }
    return pool
      .filter((c) => {
        const hay = `${c.group} ${c.label} ${c.keywords ?? ''}`.toLowerCase();
        return words.every((w) => hay.includes(w));
      })
      .map((c, i) => ({
        c,
        i,
        s: words.filter((w) => c.label.toLowerCase().includes(w)).length
      }))
      .sort((a, b) => b.s - a.s || a.i - b.i)
      .slice(0, 10)
      .map(({ c }) => ({
        id: c.id,
        group: c.group,
        label: c.label,
        subtitle: c.hint,
        icon: c.icon ?? 'nav',
        run: c.run
      }));
  });

  const remoteItems = $derived.by<SpotlightItem[]>(() => {
    const out: SpotlightItem[] = [];
    for (const hit of searchHits) {
      if (!matchesFilter(hit, filter)) continue;
      const href = resolveSearchHref(hit);
      out.push({
        id: `hit:${hit.kind}:${hit.id}`,
        group: hitBadge(hit.kind),
        label: hit.title || '(untitled)',
        subtitle: hit.subtitle,
        snippet: hit.snippet,
        badge: hitBadge(hit.kind),
        icon: hitIcon(hit.kind),
        updatedAt: hit.updated_at,
        run: () => goto(href)
      });
    }
    if (filter === 'all' || filter === 'settings') {
      for (const c of extraRemote) {
        if (!out.some((x) => x.id === c.id)) {
          out.push({
            id: c.id,
            group: c.group,
            label: c.label,
            subtitle: c.hint,
            badge: c.group,
            icon: c.icon ?? 'settings',
            run: c.run
          });
        }
      }
    }
    return out;
  });

  const results = $derived.by<SpotlightItem[]>(() => {
    const merged = q.trim() ? [...remoteItems, ...localCommands] : [...localCommands, ...remoteItems];
    const seen = new Set<string>();
    const out: SpotlightItem[] = [];
    for (const it of merged) {
      if (seen.has(it.id)) continue;
      seen.add(it.id);
      out.push(it);
      if (out.length >= 32) break;
    }
    return out;
  });

  function triggerSearch(immediate = false) {
    sel = 0;
    clearTimeout(timer);
    ctl?.abort();
    const t = q.trim();
    if (t.length < 2 && filter === 'all') {
      searchHits = [];
      extraRemote = [];
      counts = {};
      elapsedMs = null;
      pending = false;
      return;
    }
    if (!t && filter !== 'all') {
      searchHits = [];
      extraRemote = [];
      pending = false;
      return;
    }

    const activeFilter = FILTERS.find((f) => f.id === filter);
    const apiTypes = activeFilter?.apiTypes;
    const cacheKey = `${t}|${apiTypes?.join(',') ?? 'all'}`;
    const cached = getCachedSearch<W.UniversalSearchResponse>(cacheKey);
    if (cached) {
      searchHits = cached.results ?? [];
      counts = cached.counts ?? {};
      elapsedMs = cached.elapsed_ms ?? null;
      pending = false;
      return;
    }

    pending = true;
    const ticket = ++reqSeq;
    const exec = async () => {
      ctl = new AbortController();
      const mine = ctl;
      try {
        const [resp, extras] = await Promise.all([
          W.universalSearch(t, apiTypes, 40),
          Promise.all(searchers().map((s) => s.search!(t, mine.signal).catch(() => [] as Command[])))
        ]);
        if (mine.signal.aborted || ticket !== reqSeq) return;
        setCachedSearch(cacheKey, resp);
        searchHits = resp.results ?? [];
        counts = resp.counts ?? {};
        elapsedMs = resp.elapsed_ms ?? null;
        extraRemote = extras.flat();
      } catch {
        if (!mine.signal.aborted && ticket === reqSeq) {
          searchHits = [];
          extraRemote = [];
        }
      } finally {
        if (ticket === reqSeq) pending = false;
      }
    };

    if (immediate) void exec();
    else timer = setTimeout(exec, 160);
  }

  function setFilter(id: FilterId) {
    filter = id;
    sel = 0;
    triggerSearch(true);
    inputEl?.focus();
  }

  async function run(it: SpotlightItem) {
    palette.open = false;
    await tick();
    await it.run();
  }

  function key(e: KeyboardEvent) {
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      palette.open = false;
      return;
    }
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (results.length) {
        sel = Math.min(results.length - 1, sel + 1);
        scrollSel();
      }
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      if (results.length) {
        sel = Math.max(0, sel - 1);
        scrollSel();
      }
    } else if (e.key === 'Enter' && results[sel]) {
      e.preventDefault();
      void run(results[sel]);
    }
  }

  function scrollSel() {
    void tick().then(() => document.getElementById(`pal-${sel}`)?.scrollIntoView({ block: 'nearest' }));
  }

  /** Split text into plain & matched segments safely without innerHTML. */
  function highlightParts(text: string, query: string): { text: string; hit: boolean }[] {
    if (!text) return [];
    const terms = query.trim().split(/\s+/).filter((w) => w.length >= 2);
    if (!terms.length) return [{ text, hit: false }];
    const escaped = terms.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
    const re = new RegExp(`(${escaped.join('|')})`, 'gi');
    const parts: { text: string; hit: boolean }[] = [];
    let last = 0;
    for (const m of text.matchAll(re)) {
      const idx = m.index ?? 0;
      if (idx > last) parts.push({ text: text.slice(last, idx), hit: false });
      parts.push({ text: m[0], hit: true });
      last = idx + m[0].length;
    }
    if (last < text.length) parts.push({ text: text.slice(last), hit: false });
    return parts.length ? parts : [{ text, hit: false }];
  }

  const shortcutLabel = $derived(
    configuredSpotlightShortcut().replace(/\+/g, ' + ')
  );
  const statusText = $derived(
    pending
      ? 'Searching…'
      : results.length
        ? `${results.length} result${results.length === 1 ? '' : 's'}`
        : 'No matches'
  );
</script>

<svelte:window onkeydown={globalKey} />

{#if palette.open}
  <div class="scrim" role="presentation" onclick={() => (palette.open = false)}></div>
  <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
  <div
    class="spot fade"
    role="dialog"
    aria-modal="true"
    aria-label="Spotlight search"
    tabindex="-1"
    bind:this={dlgEl}
    onkeydown={key}
    data-testid="spotlight-dialog"
  >
    <div class="top">
      <span class="s-ico" aria-hidden="true"><Icon name="search" size={18} /></span>
      <input
        bind:this={inputEl}
        class="s-in"
        role="combobox"
        aria-expanded="true"
        aria-controls="pal-list"
        aria-autocomplete="list"
        aria-activedescendant={results[sel] ? `pal-${sel}` : undefined}
        aria-label="Search chats, work, messages, projects, artifacts, files, models, plugins and settings"
        placeholder="Search chats, work, files, projects, artifacts, settings…"
        bind:value={q}
        oninput={() => triggerSearch(false)}
        data-testid="spotlight-input"
      />
      {#if q}
        <button type="button" class="clr-btn" aria-label="Clear search" onclick={() => { q = ''; triggerSearch(true); inputEl?.focus(); }}>
          <Icon name="x" size={14} />
        </button>
      {/if}
      {#if pending}
        <span class="tiny muted" role="status">Searching…</span>
      {:else if elapsedMs !== null && q.trim().length >= 2}
        <span class="tiny muted">{elapsedMs} ms</span>
      {/if}
    </div>

    <div class="pills" role="tablist" aria-label="Filter results by category">
      {#each FILTERS as f (f.id)}
        <button
          type="button"
          role="tab"
          aria-selected={filter === f.id}
          class="pill"
          class:on={filter === f.id}
          onclick={() => setFilter(f.id)}
          data-spotlight-filter={f.id}
        >
          {f.label}
        </button>
      {/each}
    </div>

    <p class="sr-only" role="status" aria-live="polite">{statusText}</p>

    <ul id="pal-list" role="listbox" aria-label="Spotlight results" class="list">
      {#each results as r, i (r.id)}
        {#if i === 0 || results[i - 1].group !== r.group}
          <li role="presentation" class="grp">{r.group}</li>
        {/if}
        <!-- svelte-ignore a11y_click_events_have_key_events -->
        <li
          id={`pal-${i}`}
          role="option"
          aria-selected={i === sel}
          class="opt"
          class:on={i === sel}
          onclick={() => run(r)}
          onmousemove={() => (sel = i)}
          data-testid="spotlight-result"
        >
          <span class="opt-ico" aria-hidden="true"><Icon name={r.icon} size={16} /></span>
          <span class="opt-main">
            <span class="opt-top">
              <span class="opt-lbl">
                {#each highlightParts(r.label, q) as seg, j (j)}
                  {#if seg.hit}<mark>{seg.text}</mark>{:else}{seg.text}{/if}
                {/each}
              </span>
              {#if r.subtitle}
                <span class="opt-sub">{r.subtitle}</span>
              {/if}
            </span>
            {#if r.snippet}
              <span class="opt-snip">
                {#each highlightParts(r.snippet, q) as seg, j (j)}
                  {#if seg.hit}<mark>{seg.text}</mark>{:else}{seg.text}{/if}
                {/each}
              </span>
            {/if}
          </span>
          <span class="opt-right">
            {#if r.updatedAt}<span class="tiny muted">{relativeTime(r.updatedAt)}</span>{/if}
            {#if r.badge}<span class="badge">{r.badge}</span>{/if}
          </span>
        </li>
      {:else}
        <li role="presentation" class="empty muted">
          {#if pending}
            Searching encrypted index…
          {:else if q.trim().length === 1}
            Type at least 2 characters to search everything.
          {:else}
            No matching results.
          {/if}
        </li>
      {/each}
    </ul>

    <div class="foot">
      <span class="tiny muted">Up/Down to move · Enter to open · Esc to close</span>
      <span class="tiny muted"><kbd>{shortcutLabel}</kbd></span>
    </div>
  </div>
{/if}

<style>
  .scrim {
    position: fixed;
    inset: 0;
    background: rgba(10, 12, 12, 0.52);
    z-index: 95;
  }
  .spot {
    position: fixed;
    z-index: 96;
    left: 50%;
    top: min(14vh, 110px);
    transform: translateX(-50%);
    width: min(680px, calc(100vw - 24px));
    max-height: min(76vh, 620px);
    display: flex;
    flex-direction: column;
    background: var(--surface);
    border: 1px solid var(--border-strong);
    border-radius: 14px;
    box-shadow: var(--shadow);
    overflow: hidden;
  }
  .top {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 12px 14px;
    border-bottom: 1px solid var(--border);
  }
  .s-ico { display: grid; place-items: center; color: var(--fg-muted); flex: none; }
  .s-in {
    all: unset;
    flex: 1;
    min-width: 0;
    font: inherit;
    font-size: 15.5px;
    color: var(--fg);
  }
  .s-in::placeholder { color: var(--fg-muted); }
  .clr-btn {
    all: unset;
    box-sizing: border-box;
    width: 24px;
    height: 24px;
    border-radius: 6px;
    display: grid;
    place-items: center;
    color: var(--fg-muted);
    cursor: pointer;
  }
  .clr-btn:hover { background: var(--hover); color: var(--fg); }

  .pills {
    display: flex;
    align-items: center;
    gap: 4px;
    padding: 8px 12px;
    border-bottom: 1px solid var(--border);
    overflow-x: auto;
    scrollbar-width: none;
    flex: none;
  }
  .pills::-webkit-scrollbar { display: none; }
  .pill {
    all: unset;
    box-sizing: border-box;
    padding: 3px 10px;
    border-radius: 999px;
    font-size: 12.5px;
    font-weight: 500;
    color: var(--fg-2);
    background: var(--bg-2);
    border: 1px solid transparent;
    cursor: pointer;
    white-space: nowrap;
  }
  .pill:hover { background: var(--hover); color: var(--fg); }
  .pill.on { background: var(--selected); border-color: var(--accent); color: var(--fg); font-weight: 600; }
  .pill:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }

  .list {
    list-style: none;
    margin: 0;
    padding: 6px;
    overflow-y: auto;
    flex: 1;
    min-height: 120px;
    overscroll-behavior: contain;
  }
  .grp {
    padding: 8px 10px 3px;
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.04em;
    color: var(--fg-muted);
  }
  .opt {
    display: flex;
    align-items: flex-start;
    gap: 10px;
    padding: 8px 10px;
    border-radius: var(--radius-sm);
    cursor: pointer;
  }
  .opt.on {
    background: var(--accent-soft);
    box-shadow: inset 3px 0 0 var(--accent);
  }
  .opt-ico { flex: none; margin-top: 2px; color: var(--fg-muted); display: grid; }
  .opt.on .opt-ico { color: var(--accent); }
  .opt-main { flex: 1; min-width: 0; display: grid; gap: 2px; }
  .opt-top { display: flex; align-items: baseline; gap: 8px; flex-wrap: wrap; }
  .opt-lbl { font-size: 14px; font-weight: 500; color: var(--fg); overflow-wrap: anywhere; }
  .opt-sub { font-size: 12px; color: var(--fg-muted); }
  .opt-snip {
    font-size: 12.5px;
    color: var(--fg-2);
    display: -webkit-box;
    -webkit-line-clamp: 2;
    line-clamp: 2;
    -webkit-box-orient: vertical;
    overflow: hidden;
  }
  .opt :global(mark) {
    background: color-mix(in srgb, var(--accent) 22%, transparent);
    color: var(--fg);
    border-radius: 3px;
    padding: 0 2px;
  }
  .opt-right { flex: none; display: flex; align-items: center; gap: 6px; margin-top: 1px; }
  .badge {
    font-size: 11px;
    padding: 1px 7px;
    border-radius: 999px;
    background: var(--bg-2);
    border: 1px solid var(--border);
    color: var(--fg-muted);
    white-space: nowrap;
  }
  .empty { padding: 20px 12px; text-align: center; font-size: 13.5px; }

  .foot {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 8px 14px;
    border-top: 1px solid var(--border);
    background: var(--bg-2);
    flex: none;
  }
</style>
