<script lang="ts">
  // Universal Ctrl+Space Spotlight Command Centre.
  // Supports grouped search across conversations, messages, projects, artifacts, files,
  // knowledge, models, plugins, and settings, plus inline actionable control sub-views.
  import { goto } from '$app/navigation';
  import { tick } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import ModelIcon from '$lib/components/chat/ModelIcon.svelte';
  import { ApiError, upload } from '$lib/api';
  import { app } from '$lib/session.svelte';
  import { toast } from '$lib/toast.svelte';
  import { catalog, loadCatalog } from '$lib/chat/store.svelte';
  import { gate } from '$lib/work2/gate.svelte';
  import { panel } from '$lib/work2/panel.svelte';
  import { loadCapabilities, loadModels, modelDisplay, w2 } from '$lib/work2/store.svelte';
  import { MODE_ORDER, type ModelRec } from '$lib/work2/types';
  import * as W from '$lib/work2/client';
  import { PRESETS, THEME_LABELS, parseColor, resolve as resolveTheme, toHex } from '$lib/theme/theme';
  import {
    BG_PRESETS,
    CURATED_ACCENTS,
    CURATED_BG_TONES,
    CURATED_BUBBLE_TONES,
    bgPresetStyle,
    clearPersonalisationPreview,
    contrastCheckUserOverrides,
    previewPersonalisation,
    type Variant
  } from '$lib/theme/personalise';
  import {
    DEFAULT_SHORTCUTS,
    NOTIFICATION_META,
    PERMISSION_MODE_META,
    PREF_HIT_TO_VIEW,
    REASONING_LEVEL_META,
    RESEARCH_DEPTH_META,
    SHORTCUT_ACTION_META,
    SHORTCUT_RX,
    SPOTLIGHT_SHORTCUTS,
    TOOL_OPTION_META,
    allCommands,
    configuredSpotlightShortcut,
    getCachedSearch,
    getRecentActions,
    hitBadgeOf,
    hitGroupOf,
    hitIconOf,
    matchesHitFilter,
    matchesSpotlightShortcut,
    palette,
    personalisationPolicies,
    personalisationResolved,
    recordRecentAction,
    resetUserPrefs,
    resolveSearchHref,
    scoreCommandMatch,
    searchers,
    setCachedSearch,
    syncPaletteUser,
    updateUserPrefs,
    type Command,
    type PaletteViewId,
    type SearchHit
  } from '$lib/palette.svelte';

  type FilterId =
    | 'all'
    | 'chats'
    | 'work'
    | 'messages'
    | 'projects'
    | 'artifacts'
    | 'files'
    | 'knowledge'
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
    { id: 'knowledge', label: 'Knowledge', apiTypes: ['knowledge'] },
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
    locked?: boolean;
    swatch?: string;
    view?: PaletteViewId;
    keepsOpen?: boolean;
    updatedAt?: number;
    score?: number;
    run: () => void | Promise<void>;
    recentKind?: 'command' | 'href' | 'view';
    recentHref?: string;
  };

  type CachedSearchBundle = {
    resp: W.UniversalSearchResponse;
    extras: Command[];
  };

  const VIEW_META: Record<PaletteViewId, { title: string; subtitle: string; icon: string }> = {
    theme: { title: 'Theme', subtitle: 'Choose surface theme or follow your device', icon: 'palette' },
    accent_color: { title: 'Accent colour', subtitle: 'WCAG-verified accent swatches & custom hex', icon: 'palette' },
    chat_bg: { title: 'Chat background', subtitle: 'Surface colour, pattern preset, or image', icon: 'image' },
    message_colors: { title: 'Message colours & alignment', subtitle: 'Bubble tint, alignment, and assistant style', icon: 'chat' },
    layout_typography: { title: 'Layout & typography', subtitle: 'Density, font size, width, motion & landing', icon: 'sliders' },
    default_model: { title: 'Default model', subtitle: 'Personal default model for Chat or Work', icon: 'cpu' },
    default_permission_mode: { title: 'Default permission mode', subtitle: 'Work autonomy level within org limits', icon: 'shield' },
    default_reasoning: { title: 'Reasoning effort', subtitle: 'Default thinking budget for Work runs', icon: 'bolt' },
    default_research_depth: { title: 'Research depth', subtitle: 'Default web synthesis depth for Work', icon: 'globe' },
    plugins: { title: 'Plugins & tools', subtitle: 'Capabilities, skills, MCP servers & tool defaults', icon: 'plugin' },
    notifications: { title: 'Notifications', subtitle: 'Alerts, sound and desktop notifications', icon: 'info' },
    shortcuts: { title: 'Keyboard shortcuts', subtitle: 'Spotlight and workspace hotkeys', icon: 'key' },
    reset_prefs: { title: 'Reset personalisation', subtitle: 'Restore organisation & system defaults', icon: 'refresh' }
  };

  const DEPTH_ORDER: Record<string, number> = { quick: 0, standard: 1, deep: 2 };

  let q = $state('');
  let filter = $state<FilterId>('all');
  let sel = $state(0);
  let searchHits = $state<SearchHit[]>([]);
  let extraRemote = $state<Command[]>([]);
  let elapsedMs = $state<number | null>(null);
  let pending = $state(false);
  let inputEl: HTMLInputElement | undefined = $state();
  let dlgEl: HTMLDivElement | undefined = $state();
  let backBtnEl: HTMLButtonElement | undefined = $state();
  let modelFilterEl: HTMLInputElement | undefined = $state();
  let opener: Element | null = null;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let reqSeq = 0;
  let ctl: AbortController | null = null;

  // Sub-view shared & per-view state
  let subSaving = $state(false);
  let subError = $state('');
  let subStatus = $state('');
  let recentVersion = $state(0);

  let accentDraft = $state('');
  let bgColorDraft = $state('');
  let bgScrimDraft = $state(0.78);
  let bgUploading = $state(false);
  let bubbleDraft = $state('');

  let modelTab = $state<'chat' | 'work'>('chat');
  let modelQuery = $state('');
  let modelSel = $state(0);
  let chatModelsLoading = $state(false);
  let workModelsLoading = $state(false);

  let recordingKey = $state<string | null>(null);

  const policies = $derived(personalisationPolicies());
  const resolved = $derived(personalisationResolved());
  const activeVariant = $derived<Variant>(app.themeVariant === 'dark' ? 'dark' : 'light');
  const base = $derived.by<Command[]>(() => {
    void app.me;
    void panel.open;
    void palette.open;
    void palette.view;
    return palette.open && app.me ? allCommands() : [];
  });

  // Clear caches whenever signed-in user changes or logs out
  $effect(() => {
    void app.me?.user?.id;
    syncPaletteUser();
  });

  function globalKey(e: KeyboardEvent) {
    if (!app.me) return;
    if (matchesSpotlightShortcut(e)) {
      e.preventDefault();
      if (palette.open) {
        palette.open = false;
      } else {
        palette.view = null;
        palette.open = true;
      }
    }
  }

  function syncSubViewDrafts(view: PaletteViewId | null) {
    subError = '';
    subStatus = '';
    recordingKey = null;
    if (!view) return;
    const p = app.me?.user?.prefs ?? {};
    const r = personalisationResolved();
    if (view === 'accent_color') {
      accentDraft = p.accent_color ?? r.accent_color ?? '';
    } else if (view === 'chat_bg') {
      bgColorDraft = p.chat_bg_color ?? r.chat_bg_color ?? '';
      bgScrimDraft = Number(p.chat_bg_scrim ?? r.chat_bg_scrim ?? 0.78);
    } else if (view === 'message_colors') {
      bubbleDraft = p.user_bubble_color ?? r.user_bubble_color ?? '';
    } else if (view === 'default_model') {
      modelQuery = '';
      modelSel = 0;
      if (!app.me?.ui?.modes?.chat?.enabled && gate.enabled) modelTab = 'work';
      else modelTab = 'chat';
      if (!catalog('text')?.models?.length) {
        chatModelsLoading = true;
        void loadCatalog('text').finally(() => { chatModelsLoading = false; });
      }
      if (gate.enabled && !w2.models.length) {
        workModelsLoading = true;
        void loadModels().finally(() => { workModelsLoading = false; });
      }
    } else if (view === 'plugins') {
      if (gate.enabled && !w2.capabilities) {
        void loadCapabilities(w2.profileId || undefined);
      }
    }
  }

  $effect(() => {
    if (palette.open) {
      if (!opener) opener = document.activeElement;
      q = '';
      filter = 'all';
      sel = 0;
      searchHits = [];
      extraRemote = [];
      elapsedMs = null;
      pending = false;
      syncSubViewDrafts(palette.view);
      void tick().then(() => {
        if (palette.view === 'default_model') modelFilterEl?.focus();
        else if (palette.view) backBtnEl?.focus();
        else inputEl?.focus();
      });
    } else {
      clearTimeout(timer);
      ctl?.abort();
      clearPersonalisationPreview();
      palette.view = null;
      recordingKey = null;
      subError = '';
      subStatus = '';
      if (opener instanceof HTMLElement && opener.isConnected) {
        opener.focus();
      }
      opener = null;
    }
  });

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

  const recentItems = $derived.by<SpotlightItem[]>(() => {
    void recentVersion;
    if (q.trim() || filter !== 'all' || !app.me) return [];
    const recs = getRecentActions();
    const out: SpotlightItem[] = [];
    for (const r of recs) {
      if (r.kind === 'href' && r.href) {
        if (r.href.startsWith('/admin') && !app.me.admin) continue;
        if (r.href.startsWith('/work') && !gate.enabled) continue;
        out.push({
          id: r.id,
          group: 'Recent',
          label: r.label,
          subtitle: r.subtitle,
          icon: r.icon || 'history',
          badge: r.group,
          recentKind: 'href',
          recentHref: r.href,
          run: () => goto(r.href!)
        });
      } else {
        const live = base.find((c) => c.id === r.id);
        if (!live) continue;
        out.push({
          id: live.id,
          group: 'Recent',
          label: live.label,
          subtitle: live.hint,
          badge: live.badge,
          icon: live.icon ?? 'history',
          locked: live.locked,
          swatch: live.swatch,
          view: live.view,
          keepsOpen: live.keepsOpen,
          run: live.run,
          recentKind: live.view ? 'view' : 'command'
        });
      }
    }
    return out;
  });

  const localCommands = $derived.by<SpotlightItem[]>(() => {
    if (filter !== 'all' && filter !== 'settings') return [];
    const t = q.trim();
    const pool =
      filter === 'settings'
        ? base.filter(
            (c) =>
              c.group === 'Quick settings' ||
              c.group === 'Admin settings' ||
              c.id === 'go:account'
          )
        : base;

    if (!t) {
      const emptyGroups = filter === 'settings'
        ? ['Quick settings', 'Admin settings', 'Go to']
        : ['Quick settings', 'Go to', 'Work', 'Actions'];
      return pool
        .filter((c) => emptyGroups.includes(c.group) && !c.id.startsWith('theme:') && !c.id.startsWith('dens:'))
        .map((c) => ({
          id: c.id,
          group: c.group,
          label: c.label,
          subtitle: c.hint,
          badge: c.badge,
          icon: c.icon ?? 'nav',
          locked: c.locked,
          swatch: c.swatch,
          view: c.view,
          keepsOpen: c.keepsOpen,
          score: 10,
          run: c.run,
          recentKind: c.view ? 'view' : 'command'
        }));
    }

    return pool
      .map((c, idx) => ({ c, idx, score: scoreCommandMatch(c, t) }))
      .filter((x) => x.score > 0)
      .sort((a, b) => b.score - a.score || a.idx - b.idx)
      .slice(0, 14)
      .map(({ c, score }) => ({
        id: c.id,
        group: c.group,
        label: c.label,
        subtitle: c.hint,
        badge: c.badge,
        icon: c.icon ?? 'nav',
        locked: c.locked,
        swatch: c.swatch,
        view: c.view,
        keepsOpen: c.keepsOpen,
        score,
        run: c.run,
        recentKind: c.view ? 'view' : 'command'
      }));
  });

  const remoteItems = $derived.by<SpotlightItem[]>(() => {
    const out: SpotlightItem[] = [];
    const t = q.trim();
    const localIds = new Set(localCommands.map((x) => x.id));

    for (let idx = 0; idx < searchHits.length; idx++) {
      const hit = searchHits[idx];
      if (!matchesHitFilter(hit, filter)) continue;

      const mappedView = PREF_HIT_TO_VIEW[hit.id];
      if (mappedView) {
        const qsCmd = localCommands.find((c) => c.view === mappedView);
        if (qsCmd) continue;
        const liveCmd = base.find((c) => c.view === mappedView);
        out.push({
          id: hit.id,
          group: 'Quick settings',
          label: liveCmd?.label ?? (hit.title || '(setting)'),
          subtitle: liveCmd?.hint ?? hit.subtitle,
          badge: liveCmd?.badge ?? 'Quick setting',
          icon: liveCmd?.icon ?? hitIconOf(hit),
          locked: liveCmd?.locked,
          swatch: liveCmd?.swatch,
          view: mappedView,
          keepsOpen: true,
          score: 260 - idx * 4,
          run: () => {
            palette.view = mappedView;
          },
          recentKind: 'view'
        });
        continue;
      }

      if (hit.id === 'pref:account' && localIds.has('go:account')) continue;

      const href = resolveSearchHref(hit);
      const label = hit.title || '(untitled)';
      const textScore = t
        ? scoreCommandMatch(
            {
              id: hit.id,
              group: hitGroupOf(hit),
              label,
              hint: hit.subtitle,
              keywords: hit.snippet,
              run: () => {}
            },
            t
          )
        : 0;
      out.push({
        id: `hit:${hit.kind}:${hit.id}`,
        group: hitGroupOf(hit),
        label,
        subtitle: hit.subtitle,
        snippet: hit.snippet,
        badge: hitBadgeOf(hit),
        icon: hitIconOf(hit),
        updatedAt: hit.updated_at,
        score: Math.max(40, 260 - idx * 6) + Math.min(textScore, 500),
        run: () => goto(href),
        recentKind: 'href',
        recentHref: href
      });
    }

    if (filter === 'all' || filter === 'settings') {
      for (let idx = 0; idx < extraRemote.length; idx++) {
        const c = extraRemote[idx];
        if (!out.some((x) => x.id === c.id)) {
          const score = t ? scoreCommandMatch(c, t) : 100;
          out.push({
            id: c.id,
            group: 'Admin settings',
            label: c.label,
            subtitle: c.hint,
            badge: c.hint || 'Setting',
            icon: c.icon ?? 'settings',
            score: Math.max(score, 220 - idx * 5),
            run: c.run,
            recentKind: 'command'
          });
        }
      }
    }
    return out;
  });

  const results = $derived.by<SpotlightItem[]>(() => {
    const t = q.trim();
    if (!t && filter === 'all') {
      const merged = [...recentItems, ...localCommands];
      const seen = new Set<string>();
      const deduped: SpotlightItem[] = [];
      for (const it of merged) {
        if (seen.has(it.id)) continue;
        seen.add(it.id);
        deduped.push(it);
      }
      const groupOrder = ['Recent', 'Quick settings', 'Go to', 'Work', 'Actions'];
      deduped.sort((a, b) => {
        const ga = groupOrder.indexOf(a.group);
        const gb = groupOrder.indexOf(b.group);
        return (ga < 0 ? 99 : ga) - (gb < 0 ? 99 : gb);
      });
      return deduped.slice(0, 32);
    }

    const combined = [...localCommands, ...remoteItems];
    const seen = new Set<string>();
    const unique: SpotlightItem[] = [];
    for (const it of combined) {
      if (seen.has(it.id)) continue;
      seen.add(it.id);
      unique.push(it);
    }

    // Group contiguously, ordering groups by their highest scoring match so the top hit is always index 0.
    const groups = new Map<string, { maxScore: number; items: SpotlightItem[] }>();
    for (const it of unique) {
      const g = groups.get(it.group) ?? { maxScore: -1, items: [] };
      const sc = it.score ?? 0;
      if (sc > g.maxScore) g.maxScore = sc;
      g.items.push(it);
      groups.set(it.group, g);
    }

    const orderedGroups = [...groups.entries()].sort((a, b) => b[1].maxScore - a[1].maxScore);
    const out: SpotlightItem[] = [];
    for (const [, g] of orderedGroups) {
      g.items.sort((a, b) => (b.score ?? 0) - (a.score ?? 0));
      for (const it of g.items) {
        out.push(it);
        if (out.length >= 36) return out;
      }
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
      elapsedMs = null;
      pending = false;
      return;
    }

    const allowExtras = (filter === 'all' || filter === 'settings') && t.length >= 1;
    const activeFilter = FILTERS.find((f) => f.id === filter);
    const apiTypes = activeFilter?.apiTypes;
    const cacheKey = `${t}|${apiTypes?.join(',') ?? 'all'}|${allowExtras ? '1' : '0'}`;
    const cached = getCachedSearch<CachedSearchBundle>(cacheKey);
    if (cached) {
      searchHits = (cached.resp.results ?? []) as SearchHit[];
      elapsedMs = cached.resp.elapsed_ms ?? null;
      extraRemote = allowExtras ? cached.extras : [];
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
          allowExtras
            ? Promise.all(searchers().map((s) => s.search!(t, mine.signal).catch(() => [] as Command[])))
            : Promise.resolve([] as Command[][])
        ]);
        if (mine.signal.aborted || ticket !== reqSeq) return;
        const flatExtras = allowExtras ? extras.flat() : [];
        setCachedSearch(cacheKey, { resp, extras: flatExtras } satisfies CachedSearchBundle);
        searchHits = (resp.results ?? []) as SearchHit[];
        elapsedMs = resp.elapsed_ms ?? null;
        extraRemote = flatExtras;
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
    else timer = setTimeout(exec, 150);
  }

  function setFilter(id: FilterId) {
    filter = id;
    sel = 0;
    if (id !== 'all' && id !== 'settings') {
      extraRemote = [];
    }
    triggerSearch(true);
    inputEl?.focus();
  }

  async function run(it: SpotlightItem) {
    recordRecentAction({
      id: it.id,
      label: it.label,
      group: it.group === 'Recent' ? (it.badge || 'Actions') : it.group,
      icon: it.icon,
      subtitle: it.subtitle,
      kind: it.recentKind ?? (it.view ? 'view' : 'command'),
      href: it.recentHref,
      view: it.view
    });
    recentVersion++;

    if (it.view || it.keepsOpen) {
      if (it.view) {
        palette.view = it.view;
        syncSubViewDrafts(it.view);
        await tick();
        if (it.view === 'default_model') modelFilterEl?.focus();
        else backBtnEl?.focus();
      }
      await it.run();
      return;
    }

    palette.open = false;
    await tick();
    await it.run();
  }

  function exitSubView() {
    clearPersonalisationPreview();
    palette.view = null;
    recordingKey = null;
    subError = '';
    subStatus = '';
    void tick().then(() => inputEl?.focus());
  }

  function trapTabInDialog(e: KeyboardEvent) {
    if (!dlgEl) return;
    const focusables = [...dlgEl.querySelectorAll<HTMLElement>(
      'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [href], [tabindex]:not([tabindex="-1"])'
    )].filter((el) => el.offsetParent !== null);
    if (!focusables.length) return;
    const idx = focusables.indexOf(document.activeElement as HTMLElement);
    e.preventDefault();
    const nextIdx = e.shiftKey
      ? (idx <= 0 ? focusables.length - 1 : idx - 1)
      : (idx < 0 || idx >= focusables.length - 1 ? 0 : idx + 1);
    focusables[nextIdx]?.focus();
  }

  function handleDialogKey(e: KeyboardEvent) {
    if (palette.view !== null) {
      if (recordingKey !== null) {
        handleShortcutRecordKey(e);
        return;
      }
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        exitSubView();
        return;
      }
      if (e.key === 'Backspace') {
        const act = document.activeElement as HTMLElement | null;
        const isEditable =
          act &&
          ((act.tagName === 'INPUT' &&
            !['button', 'checkbox', 'radio', 'range', 'color', 'file'].includes((act as HTMLInputElement).type)) ||
            act.tagName === 'TEXTAREA' ||
            act.tagName === 'SELECT');
        if (!isEditable) {
          e.preventDefault();
          exitSubView();
          return;
        }
        if (act === modelFilterEl && !modelQuery) {
          e.preventDefault();
          exitSubView();
          return;
        }
      }
      if (e.key === 'Tab') {
        trapTabInDialog(e);
        return;
      }
      return;
    }

    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      palette.open = false;
      return;
    }
    if (e.key === 'Tab') {
      e.preventDefault();
      const idx = FILTERS.findIndex((f) => f.id === filter);
      const next = e.shiftKey
        ? (idx <= 0 ? FILTERS.length - 1 : idx - 1)
        : (idx + 1) % FILTERS.length;
      setFilter(FILTERS[next].id);
      return;
    }
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (results.length) {
        sel = (sel + 1) % results.length;
        scrollSel();
      }
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      if (results.length) {
        sel = (sel - 1 + results.length) % results.length;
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

  // ---- Sub-view mutation helpers ----
  async function savePrefs(body: Record<string, unknown>, okMsg: string) {
    subError = '';
    subSaving = true;
    try {
      await updateUserPrefs(body, okMsg);
      subStatus = okMsg;
    } catch (e) {
      subError = e instanceof ApiError ? e.message : 'Could not save setting.';
      toast(subError, 'bad');
    } finally {
      subSaving = false;
    }
  }

  function checkColorField(field: 'accent_color' | 'chat_bg_color' | 'user_bubble_color', rawHex: string): string | null {
    const t = rawHex.trim();
    if (!t) return null;
    const bundle = app.me?.ui?.theme ?? {};
    const choice = resolved.theme || bundle.default || 'light';
    const info = resolveTheme(choice, bundle, !!app.me?.user?.prefs?.theme);
    const fallbackVals =
      choice === 'system' || (choice === 'custom' && bundle.follow_system)
        ? info.variant === 'light'
          ? PRESETS.dark.values
          : PRESETS.light.values
        : undefined;
    const chk = contrastCheckUserOverrides(
      { [field]: t },
      choice === 'system' ? 'system' : info.variant,
      info.values,
      fallbackVals
    );
    return chk.byField[field] ?? null;
  }

  const accentContrastErr = $derived(accentDraft.trim() ? checkColorField('accent_color', accentDraft) : null);
  const bgColorContrastErr = $derived(bgColorDraft.trim() ? checkColorField('chat_bg_color', bgColorDraft) : null);
  const bubbleContrastErr = $derived(bubbleDraft.trim() ? checkColorField('user_bubble_color', bubbleDraft) : null);

  function normalizeHex(raw: string): string | null {
    const rgba = parseColor(raw);
    if (!rgba || rgba[3] < 0.999) return null;
    return toHex(rgba);
  }

  function onAccentInput(val: string) {
    accentDraft = val;
    subError = '';
    const hex = normalizeHex(val);
    if (hex && !checkColorField('accent_color', hex)) {
      previewPersonalisation({ accent_color: hex });
    }
  }

  function onBgColorInput(val: string) {
    bgColorDraft = val;
    subError = '';
    const hex = normalizeHex(val);
    if (hex && !checkColorField('chat_bg_color', hex)) {
      previewPersonalisation({ chat_bg_color: hex });
    }
  }

  function onBubbleInput(val: string) {
    bubbleDraft = val;
    subError = '';
    const hex = normalizeHex(val);
    if (hex && !checkColorField('user_bubble_color', hex)) {
      previewPersonalisation({ user_bubble_color: hex });
    }
  }

  async function handleBgImageUpload(e: Event) {
    const input = e.currentTarget as HTMLInputElement;
    const file = input.files?.[0];
    input.value = '';
    if (!file) return;
    subError = '';
    if (file.size > 2 * 1024 * 1024) {
      subError = 'Background images are limited to 2 MB.';
      return;
    }
    bgUploading = true;
    try {
      const res = await upload<{ id: string; url: string }>('/api/me/backgrounds', file);
      await savePrefs({ chat_bg_image: res.url, chat_bg_scrim: bgScrimDraft }, 'Background image updated.');
    } catch (x) {
      subError = x instanceof ApiError ? x.message : 'Could not upload background image.';
    } finally {
      bgUploading = false;
    }
  }

  async function resetBackgroundAll() {
    const payload: Record<string, unknown> = {};
    if (policies.background !== false) payload.chat_bg_color = null;
    if (policies.background_image !== false) {
      payload.chat_bg_image = null;
      payload.chat_bg_scrim = null;
    }
    if (!Object.keys(payload).length) return;
    bgColorDraft = '';
    await savePrefs(payload, 'Chat background reset.');
  }

  async function toggleSidebarVisible(collapsed: boolean) {
    try {
      localStorage.setItem('sem.sidebar', collapsed ? '1' : '0');
    } catch {
      /* ignore */
    }
    if (app.me?.ui) {
      app.me.ui.sidebar_collapsed = collapsed;
      if (app.me.ui.personalisation?.resolved) {
        app.me.ui.personalisation.resolved.sidebar_collapsed = collapsed;
      }
    }
    await savePrefs({ sidebar_collapsed: collapsed }, collapsed ? 'Sidebar collapsed.' : 'Sidebar shown.');
  }

  // ---- Default Model sub-view data ----
  const filteredModels = $derived.by<{ id: string; label: string; hint: string; icon?: any }[]>(() => {
    const qLower = modelQuery.trim().toLowerCase();
    if (modelTab === 'work') {
      const list = w2.models
        .filter((m) => m.work_ready)
        .map((m: ModelRec) => ({
          id: m.id,
          label: modelDisplay(m),
          hint: [m.context ? `${Math.round(m.context / 1000)}k ctx` : '', m.tools !== 'none' ? 'Tools' : ''].filter(Boolean).join(' · '),
          icon: m.icon
        }));
      return qLower ? list.filter((m) => m.label.toLowerCase().includes(qLower) || m.id.toLowerCase().includes(qLower)) : list;
    }
    const raw: any[] = catalog('text')?.models ?? [];
    const list = raw.map((m) => ({
      id: m.id,
      label: m.alias || m.label || m.id,
      hint: [m.family, m.context ? `${Math.round(m.context / 1000)}k ctx` : ''].filter(Boolean).join(' · '),
      icon: m.icon ?? m.profile?.icon ?? null
    }));
    return qLower ? list.filter((m) => m.label.toLowerCase().includes(qLower) || m.id.toLowerCase().includes(qLower)) : list;
  });

  function handleModelFilterKey(e: KeyboardEvent) {
    if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (filteredModels.length) modelSel = (modelSel + 1) % (filteredModels.length + 1);
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      if (filteredModels.length) modelSel = (modelSel - 1 + filteredModels.length + 1) % (filteredModels.length + 1);
    } else if (e.key === 'Enter' && policies.model_defaults !== false) {
      e.preventDefault();
      if (modelSel === 0) {
        void savePrefs(
          modelTab === 'work' ? { default_model_work: null } : { default_model_chat: null },
          'Reset to organisation default model.'
        );
      } else {
        const picked = filteredModels[modelSel - 1];
        if (picked) {
          void savePrefs(
            modelTab === 'work' ? { default_model_work: picked.id } : { default_model_chat: picked.id },
            `Default ${modelTab === 'work' ? 'Work' : 'Chat'} model set to ${picked.label}.`
          );
        }
      }
    }
  }

  // ---- Notifications & Shortcuts helpers ----
  const effectiveNotifs = $derived<Record<string, boolean>>({
    work_complete: true,
    approvals: true,
    errors: true,
    sound: false,
    desktop: false,
    ...(resolved.notifications ?? {}),
    ...(app.me?.user?.prefs?.notifications ?? {})
  });

  async function toggleNotif(key: string) {
    const nextVal = !effectiveNotifs[key];
    if (key === 'desktop' && nextVal && typeof Notification !== 'undefined' && Notification.permission === 'default') {
      try {
        await Notification.requestPermission();
      } catch {
        /* ignore */
      }
    }
    const next = { ...effectiveNotifs, [key]: nextVal };
    await savePrefs({ notifications: next }, 'Notification preference saved.');
  }

  const effectiveShortcuts = $derived<Record<string, string>>({
    ...DEFAULT_SHORTCUTS,
    ...(resolved.shortcuts ?? {}),
    ...(app.me?.user?.prefs?.shortcuts ?? {}),
    spotlight: configuredSpotlightShortcut()
  });

  function findShortcutConflict(action: string, combo: string): string | null {
    const norm = combo.toLowerCase();
    for (const item of SHORTCUT_ACTION_META) {
      if (item.key === action) continue;
      if ((effectiveShortcuts[item.key] || '').toLowerCase() === norm) {
        return item.label;
      }
    }
    return null;
  }

  async function saveSpotlightShortcut(combo: string) {
    const conflict = findShortcutConflict('spotlight', combo);
    if (conflict) {
      subError = `Shortcut "${combo}" conflicts with ${conflict}.`;
      return;
    }
    await savePrefs(
      { spotlight_shortcut: combo, shortcuts: { ...effectiveShortcuts, spotlight: combo } },
      `Spotlight shortcut set to ${combo}.`
    );
  }

  function handleShortcutRecordKey(e: KeyboardEvent) {
    if (!recordingKey) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      recordingKey = null;
      return;
    }
    if (['Control', 'Shift', 'Alt', 'Meta', 'Tab'].includes(e.key)) return;
    if (!e.ctrlKey && !e.altKey && !e.metaKey) {
      e.preventDefault();
      subError = 'Include Ctrl, Alt, or Meta with a key.';
      return;
    }
    e.preventDefault();
    e.stopPropagation();
    const parts: string[] = [];
    if (e.ctrlKey) parts.push('Ctrl');
    else if (e.metaKey) parts.push('Meta');
    else if (e.altKey) parts.push('Alt');
    if (e.shiftKey) parts.push('Shift');
    if (e.altKey && (e.ctrlKey || e.metaKey)) parts.push('Alt');

    let keyName = '';
    if (e.code === 'Space' || e.key === ' ') keyName = 'Space';
    else if (e.key === 'Enter') keyName = 'Enter';
    else if (e.code === 'Slash' || e.key === '/') keyName = 'Slash';
    else if (e.code === 'Period' || e.key === '.') keyName = 'Period';
    else if (e.code === 'Comma' || e.key === ',') keyName = 'Comma';
    else if (e.code === 'Backslash' || e.key === '\\') keyName = 'Backslash';
    else if (/^F([1-9]|1[0-2])$/i.test(e.key)) keyName = e.key.toUpperCase();
    else if (/^[a-z0-9]$/i.test(e.key)) keyName = e.key.toUpperCase();
    if (!keyName) return;

    const combo = [...parts, keyName].join('+');
    if (!SHORTCUT_RX.test(combo)) {
      subError = `Unsupported shortcut combination: ${combo}`;
      recordingKey = null;
      return;
    }
    const targetAction = recordingKey;
    recordingKey = null;
    const conflict = findShortcutConflict(targetAction, combo);
    if (conflict) {
      subError = `Conflict: "${combo}" is already assigned to ${conflict}.`;
      return;
    }
    void savePrefs(
      { shortcuts: { ...effectiveShortcuts, [targetAction]: combo } },
      `Updated shortcut to ${combo}.`
    );
  }

  async function toggleDisabledTool(toolId: string) {
    if (policies.work_defaults === false) return;
    const cur: string[] = [...(resolved.default_disabled_tools ?? [])];
    const next = cur.includes(toolId) ? cur.filter((x) => x !== toolId) : [...cur, toolId];
    await savePrefs({ default_disabled_tools: next }, 'Default Work tools updated.');
  }

  async function confirmResetAll() {
    subSaving = true;
    subError = '';
    try {
      await resetUserPrefs(undefined, 'All personalisations reset to defaults.');
      exitSubView();
    } catch (e) {
      subError = e instanceof ApiError ? e.message : 'Could not reset personalisations.';
    } finally {
      subSaving = false;
    }
  }

  const subViewLocked = $derived.by(() => {
    switch (palette.view) {
      case 'theme': return policies.theme === false;
      case 'accent_color':
      case 'message_colors': return policies.accent === false;
      case 'chat_bg': return policies.background === false && policies.background_image === false;
      case 'layout_typography': return policies.typography === false && policies.landing_mode === false;
      case 'default_model': return policies.model_defaults === false;
      case 'default_permission_mode':
      case 'default_reasoning':
      case 'default_research_depth': return policies.work_defaults === false;
      default: return false;
    }
  });

  const shortcutLabel = $derived(configuredSpotlightShortcut().replace(/\+/g, ' + '));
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
    onkeydown={handleDialogKey}
    data-testid="spotlight-dialog"
  >
    {#if palette.view === null}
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
          aria-label="Search commands"
          placeholder="Search chats, work, files, knowledge, models, settings…"
          bind:value={q}
          oninput={() => triggerSearch(false)}
          data-testid="spotlight-input"
        />
        {#if q}
          <button
            type="button"
            class="clr-btn"
            aria-label="Clear search"
            onclick={() => {
              q = '';
              triggerSearch(true);
              inputEl?.focus();
            }}
          >
            <Icon name="x" size={14} />
          </button>
        {/if}
        {#if pending}
          <span class="tiny muted" role="status">Searching…</span>
        {:else if elapsedMs !== null && (q.trim().length >= 2 || filter !== 'all')}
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
        {#each results as r, i (`${r.group}:${r.id}`)}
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
              {#if r.swatch}<span class="swatch-dot" style:background={r.swatch} aria-hidden="true"></span>{/if}
              {#if r.updatedAt}<span class="tiny muted">{relativeTime(r.updatedAt)}</span>{/if}
              {#if r.locked}
                <span class="badge locked"><Icon name="lock" size={11} /> Controlled by org</span>
              {:else if r.badge}
                <span class="badge">{r.badge}</span>
              {/if}
              {#if r.view}
                <span class="opt-chev" aria-hidden="true"><Icon name="chevron" size={13} /></span>
              {/if}
            </span>
          </li>
        {:else}
          <li role="presentation" class="empty muted">
            {#if pending}
              Searching encrypted index…
            {:else if q.trim().length === 1 && filter === 'all'}
              Type at least 2 characters to search everything.
            {:else}
              No matching results.
            {/if}
          </li>
        {/each}
      </ul>

      <div class="foot">
        <span class="tiny muted">Up/Down to move · Tab to filter · Enter to open · Esc to close</span>
        <span class="tiny muted"><kbd>{shortcutLabel}</kbd></span>
      </div>

    {:else}
      {@const meta = VIEW_META[palette.view]}
      <div class="sub-head">
        <button
          type="button"
          class="back-btn"
          bind:this={backBtnEl}
          onclick={exitSubView}
          aria-label="Back to Spotlight"
          data-testid="spotlight-back"
        >
          <Icon name="chevleft" size={15} />
          <span>Back</span>
        </button>
        <div class="sub-ttl-wrap">
          <span class="sub-ico" aria-hidden="true"><Icon name={meta.icon} size={15} /></span>
          <div>
            <div class="sub-ttl">{meta.title}</div>
            <div class="sub-sub">{meta.subtitle}</div>
          </div>
        </div>
        <div class="sub-meta">
          {#if subViewLocked}
            <span class="badge locked"><Icon name="lock" size={11} /> Controlled by org</span>
          {:else if subSaving}
            <span class="tiny muted">Saving…</span>
          {:else if subStatus}
            <span class="ok-pill">{subStatus}</span>
          {/if}
        </div>
      </div>

      {#if subError}
        <div class="sub-err" role="alert">{subError}</div>
      {/if}

      <div class="sub-body" data-testid={`spotlight-view-${palette.view}`}>
        {#if palette.view === 'theme'}
          {@const bundle = app.me?.ui?.theme ?? {}}
          {@const currentTheme = app.me?.user?.prefs?.theme ?? ''}
          {@const themeOpts = [
            { id: 'light', label: 'Light', hint: 'Crisp warm paper surface' },
            { id: 'dark', label: 'Dark', hint: 'Low-glare dark workspace' },
            { id: 'graphite', label: 'Graphite', hint: 'Balanced neutral charcoal' },
            ...((bundle.choices?.includes('custom') || bundle.custom)
              ? [{ id: 'custom', label: 'Custom', hint: 'Organisation custom palette' }]
              : []),
            { id: 'system', label: 'System (Match device)', hint: 'Follows your OS light or dark setting' }
          ]}
          <div class="v-list" role="radiogroup" aria-label="Theme">
            {#each themeOpts as opt (opt.id)}
              {@const active = currentTheme ? currentTheme === opt.id : resolved.theme === opt.id}
              <button
                type="button"
                role="radio"
                aria-checked={active}
                class="v-row"
                class:on={active}
                disabled={policies.theme === false || subSaving}
                onmouseenter={() => { if (policies.theme !== false) previewPersonalisation({ theme: opt.id }); }}
                onfocus={() => { if (policies.theme !== false) previewPersonalisation({ theme: opt.id }); }}
                onmouseleave={() => clearPersonalisationPreview()}
                onclick={() => savePrefs({ theme: opt.id }, `Theme set to ${THEME_LABELS[opt.id] ?? opt.label}.`)}
              >
                <span class="v-row-main">
                  <span class="v-row-lbl">{opt.label}</span>
                  <span class="v-row-hint">{opt.hint}</span>
                </span>
                {#if active}<Icon name="check" size={16} />{/if}
              </button>
            {/each}
          </div>
          {#if policies.theme !== false && currentTheme}
            <div class="v-foot-row">
              <button type="button" class="btn-link" onclick={() => savePrefs({ theme: null }, 'Theme reset to organisation default.')}>
                Use organisation default
              </button>
            </div>
          {/if}

        {:else if palette.view === 'accent_color'}
          {@const curAccent = resolved.accent_color || ''}
          <div class="v-sec">
            <div class="v-lbl">Curated WCAG-safe swatches</div>
            <div class="swatch-grid">
              {#each CURATED_ACCENTS as sw (sw.id)}
                {@const hex = sw[activeVariant]}
                {@const active = curAccent.toUpperCase() === hex.toUpperCase()}
                <button
                  type="button"
                  class="swatch-btn"
                  class:on={active}
                  disabled={policies.accent === false || subSaving}
                  onmouseenter={() => { if (policies.accent !== false) previewPersonalisation({ accent_color: hex }); }}
                  onmouseleave={() => clearPersonalisationPreview()}
                  onclick={() => { accentDraft = hex; void savePrefs({ accent_color: hex }, `Accent set to ${sw.label}.`); }}
                >
                  <span class="swatch-dot lg" style:background={hex}></span>
                  <span>{sw.label}</span>
                  <span class="mono tiny muted">{hex}</span>
                </button>
              {/each}
            </div>
          </div>

          <div class="v-sec">
            <label class="v-lbl" for="sp-accent-hex">Custom colour (#RRGGBB)</label>
            <div class="hex-row">
              <input
                type="color"
                aria-label="Accent colour picker"
                value={normalizeHex(accentDraft) || '#0B6E69'}
                disabled={policies.accent === false || subSaving}
                oninput={(e) => onAccentInput(e.currentTarget.value.toUpperCase())}
              />
              <input
                id="sp-accent-hex"
                type="text"
                class="hex-in"
                placeholder="#0B6E69"
                value={accentDraft}
                disabled={policies.accent === false || subSaving}
                oninput={(e) => onAccentInput(e.currentTarget.value)}
                onkeydown={(e) => {
                  if (e.key === 'Enter' && !accentContrastErr && normalizeHex(accentDraft)) {
                    e.preventDefault();
                    void savePrefs({ accent_color: normalizeHex(accentDraft) }, 'Accent colour updated.');
                  }
                }}
              />
              <button
                type="button"
                class="btn-pri"
                disabled={policies.accent === false || subSaving || !!accentContrastErr || !normalizeHex(accentDraft)}
                onclick={() => savePrefs({ accent_color: normalizeHex(accentDraft) }, 'Accent colour updated.')}
              >
                Apply
              </button>
              <button
                type="button"
                class="btn-sec"
                disabled={policies.accent === false || subSaving}
                onclick={() => { accentDraft = ''; void savePrefs({ accent_color: null }, 'Accent reset to default.'); }}
              >
                Reset to default
              </button>
            </div>
            {#if accentContrastErr}
              <p class="v-err">{accentContrastErr}</p>
            {:else if normalizeHex(accentDraft)}
              <p class="v-ok">WCAG contrast verified on backgrounds and cards.</p>
            {/if}
          </div>

        {:else if palette.view === 'chat_bg'}
          {@const curImg = resolved.chat_bg_image || ''}
          {@const curBgCol = resolved.chat_bg_color || ''}
          <div class="v-sec">
            <div class="v-lbl-row">
              <span class="v-lbl">Background presets</span>
              {#if policies.background_image === false}<span class="tiny muted">Locked by org</span>{/if}
            </div>
            <div class="preset-grid">
              {#each BG_PRESETS as p (p.id)}
                {@const st = bgPresetStyle(p.id, activeVariant)}
                {@const active = curImg === `preset:${p.id}`}
                <button
                  type="button"
                  class="preset-btn"
                  class:on={active}
                  disabled={policies.background_image === false || subSaving}
                  onclick={() => savePrefs({ chat_bg_image: `preset:${p.id}` }, `Background set to ${p.label}.`)}
                >
                  <span
                    class="preset-prev"
                    style:background-color={st?.color}
                    style:background-image={st?.image}
                    style:background-size={st?.size}
                  ></span>
                  <span class="preset-name">{p.label}</span>
                  {#if active}<Icon name="check" size={14} />{/if}
                </button>
              {/each}
            </div>
          </div>

          <div class="v-sec">
            <div class="v-lbl-row">
              <span class="v-lbl">Surface colour</span>
              {#if policies.background === false}<span class="tiny muted">Locked by org</span>{/if}
            </div>
            <div class="swatch-strip">
              {#each CURATED_BG_TONES as sw (sw.id)}
                {@const hex = sw[activeVariant]}
                <button
                  type="button"
                  class="chip-btn"
                  class:on={curBgCol.toUpperCase() === hex.toUpperCase()}
                  disabled={policies.background === false || subSaving}
                  onclick={() => { bgColorDraft = hex; void savePrefs({ chat_bg_color: hex }, `Background colour set to ${sw.label}.`); }}
                >
                  <span class="swatch-dot" style:background={hex}></span>
                  <span>{sw.label}</span>
                </button>
              {/each}
            </div>
            <div class="hex-row">
              <input
                type="color"
                aria-label="Custom chat background colour"
                value={normalizeHex(bgColorDraft) || (activeVariant === 'dark' ? '#191919' : '#FAF9F5')}
                disabled={policies.background === false || subSaving}
                oninput={(e) => onBgColorInput(e.currentTarget.value.toUpperCase())}
              />
              <input
                type="text"
                class="hex-in"
                placeholder="#FAF9F5"
                aria-label="Custom chat background hex"
                value={bgColorDraft}
                disabled={policies.background === false || subSaving}
                oninput={(e) => onBgColorInput(e.currentTarget.value)}
              />
              <button
                type="button"
                class="btn-pri"
                disabled={policies.background === false || subSaving || !!bgColorContrastErr || !normalizeHex(bgColorDraft)}
                onclick={() => savePrefs({ chat_bg_color: normalizeHex(bgColorDraft) }, 'Background colour updated.')}
              >
                Apply
              </button>
            </div>
            {#if bgColorContrastErr}
              <p class="v-err">{bgColorContrastErr}</p>
            {/if}
          </div>

          <div class="v-sec">
            <div class="v-lbl-row">
              <span class="v-lbl">Custom background image</span>
              <div class="row-actions">
                <label class="btn-sec upload-lbl" class:disabled={policies.background_image === false || bgUploading}>
                  <Icon name="upload" size={14} />
                  <span>{bgUploading ? 'Uploading…' : 'Upload image'}</span>
                  <input
                    type="file"
                    accept="image/png,image/webp,image/jpeg"
                    class="sr-only"
                    disabled={policies.background_image === false || bgUploading}
                    onchange={handleBgImageUpload}
                  />
                </label>
                <button
                  type="button"
                  class="btn-sec"
                  disabled={(policies.background === false && policies.background_image === false) || subSaving}
                  onclick={resetBackgroundAll}
                >
                  Reset background
                </button>
              </div>
            </div>
            {#if curImg && !curImg.startsWith('preset:')}
              <div class="slider-row">
                <label class="tiny muted" for="sp-scrim">Readability scrim ({Math.round(bgScrimDraft * 100)}%)</label>
                <input
                  id="sp-scrim"
                  type="range"
                  min="0.55"
                  max="0.95"
                  step="0.01"
                  bind:value={bgScrimDraft}
                  disabled={policies.background_image === false || subSaving}
                  oninput={() => previewPersonalisation({ chat_bg_scrim: bgScrimDraft })}
                  onchange={() => savePrefs({ chat_bg_scrim: bgScrimDraft }, 'Background scrim updated.')}
                />
              </div>
            {/if}
          </div>

        {:else if palette.view === 'message_colors'}
          {@const curBubble = resolved.user_bubble_color || ''}
          {@const curAlign = resolved.user_align === 'left' ? 'left' : 'right'}
          {@const curAsst = resolved.assistant_appearance || 'flat'}
          <div class="v-sec">
            <div class="v-lbl">Your message bubble colour</div>
            <div class="swatch-strip">
              {#each CURATED_BUBBLE_TONES as sw (sw.id)}
                {@const hex = sw[activeVariant]}
                <button
                  type="button"
                  class="chip-btn"
                  class:on={curBubble.toUpperCase() === hex.toUpperCase()}
                  disabled={policies.accent === false || subSaving}
                  onclick={() => { bubbleDraft = hex; void savePrefs({ user_bubble_color: hex }, `Bubble colour set to ${sw.label}.`); }}
                >
                  <span class="swatch-dot" style:background={hex}></span>
                  <span>{sw.label}</span>
                </button>
              {/each}
            </div>
            <div class="hex-row">
              <input
                type="color"
                aria-label="Custom user bubble colour"
                value={normalizeHex(bubbleDraft) || (activeVariant === 'dark' ? '#2B2B2B' : '#EEEEEC')}
                disabled={policies.accent === false || subSaving}
                oninput={(e) => onBubbleInput(e.currentTarget.value.toUpperCase())}
              />
              <input
                type="text"
                class="hex-in"
                placeholder="#E4F0EE"
                aria-label="Custom user bubble hex"
                value={bubbleDraft}
                disabled={policies.accent === false || subSaving}
                oninput={(e) => onBubbleInput(e.currentTarget.value)}
              />
              <button
                type="button"
                class="btn-pri"
                disabled={policies.accent === false || subSaving || !!bubbleContrastErr || !normalizeHex(bubbleDraft)}
                onclick={() => savePrefs({ user_bubble_color: normalizeHex(bubbleDraft) }, 'Message bubble colour updated.')}
              >
                Apply
              </button>
            </div>
            {#if bubbleContrastErr}
              <p class="v-err">{bubbleContrastErr}</p>
            {/if}
          </div>

          <div class="v-sec grid-2">
            <div>
              <div class="v-lbl">Your message alignment</div>
              <div class="seg-row" role="radiogroup" aria-label="Message alignment">
                {#each [['right', 'Right'], ['left', 'Left']] as [id, lbl] (id)}
                  <button
                    type="button"
                    role="radio"
                    aria-checked={curAlign === id}
                    class="seg-btn"
                    class:on={curAlign === id}
                    disabled={policies.accent === false || subSaving}
                    onclick={() => savePrefs({ user_align: id }, `Messages aligned ${lbl.toLowerCase()}.`)}
                  >
                    {lbl}
                  </button>
                {/each}
              </div>
            </div>
            <div>
              <div class="v-lbl">Assistant style</div>
              <div class="seg-row" role="radiogroup" aria-label="Assistant message style">
                {#each [
                  ['flat', 'Flat prose'],
                  ['card', 'Subtle card'],
                  ['tinted', 'Tinted surface']
                ] as [id, lbl] (id)}
                  <button
                    type="button"
                    role="radio"
                    aria-checked={curAsst === id}
                    class="seg-btn"
                    class:on={curAsst === id}
                    disabled={policies.accent === false || subSaving}
                    onclick={() => savePrefs({ assistant_appearance: id }, `Assistant style set to ${lbl}.`)}
                  >
                    {lbl}
                  </button>
                {/each}
              </div>
            </div>
          </div>

          {#if policies.accent !== false}
            <div class="v-foot-row">
              <button
                type="button"
                class="btn-link"
                disabled={subSaving}
                onclick={() => {
                  bubbleDraft = '';
                  void savePrefs(
                    { user_bubble_color: null, user_align: null, assistant_appearance: null, assistant_bg_color: null },
                    'Message appearance reset.'
                  );
                }}
              >
                Reset message colours & alignment
              </button>
            </div>
          {/if}

        {:else if palette.view === 'layout_typography'}
          {@const curDens = resolved.density === 'compact' ? 'compact' : 'comfortable'}
          {@const curFs = resolved.font_size ?? 14}
          {@const curWidth = resolved.conversation_width || 'normal'}
          {@const curMotion = resolved.reduced_motion || 'system'}
          {@const curLanding = resolved.landing_mode === 'work' ? 'work' : 'chat'}
          {@const curCollapsed = !!resolved.sidebar_collapsed}

          <div class="v-sec grid-2">
            <div>
              <div class="v-lbl-row">
                <span class="v-lbl">Density</span>
                {#if policies.typography === false}<span class="tiny muted">Locked by org</span>{/if}
              </div>
              <div class="seg-row" role="radiogroup" aria-label="Density">
                {#each [['comfortable', 'Comfortable'], ['compact', 'Compact']] as [id, lbl] (id)}
                  <button
                    type="button"
                    role="radio"
                    aria-checked={curDens === id}
                    class="seg-btn"
                    class:on={curDens === id}
                    disabled={policies.typography === false || subSaving}
                    onclick={() => savePrefs({ density: id }, `Density set to ${lbl}.`)}
                  >
                    {lbl}
                  </button>
                {/each}
              </div>
            </div>

            <div>
              <div class="v-lbl-row">
                <span class="v-lbl">Conversation width</span>
                {#if policies.typography === false}<span class="tiny muted">Locked by org</span>{/if}
              </div>
              <div class="seg-row" role="radiogroup" aria-label="Conversation width">
                {#each [['narrow', 'Narrow'], ['normal', 'Normal'], ['wide', 'Wide']] as [id, lbl] (id)}
                  <button
                    type="button"
                    role="radio"
                    aria-checked={curWidth === id}
                    class="seg-btn"
                    class:on={curWidth === id}
                    disabled={policies.typography === false || subSaving}
                    onclick={() => savePrefs({ conversation_width: id }, `Width set to ${lbl}.`)}
                  >
                    {lbl}
                  </button>
                {/each}
              </div>
            </div>
          </div>

          <div class="v-sec">
            <div class="v-lbl-row">
              <span class="v-lbl">Font size</span>
              {#if policies.typography === false}<span class="tiny muted">Locked by org</span>{/if}
            </div>
            <div class="seg-row" role="radiogroup" aria-label="Font size">
              {#each [13, 14, 15, 16, 17, 18] as sz (sz)}
                <button
                  type="button"
                  role="radio"
                  aria-checked={curFs === sz}
                  class="seg-btn"
                  class:on={curFs === sz}
                  disabled={policies.typography === false || subSaving}
                  onclick={() => savePrefs({ font_size: sz }, `Font size set to ${sz}px.`)}
                >
                  {sz}px
                </button>
              {/each}
            </div>
          </div>

          <div class="v-sec grid-2">
            <div>
              <div class="v-lbl">Reduced motion</div>
              <div class="seg-row" role="radiogroup" aria-label="Reduced motion">
                {#each [['system', 'System'], ['on', 'On'], ['off', 'Off']] as [id, lbl] (id)}
                  <button
                    type="button"
                    role="radio"
                    aria-checked={curMotion === id}
                    class="seg-btn"
                    class:on={curMotion === id}
                    disabled={subSaving}
                    onclick={() => savePrefs({ reduced_motion: id }, `Reduced motion set to ${lbl}.`)}
                  >
                    {lbl}
                  </button>
                {/each}
              </div>
            </div>

            <div>
              <div class="v-lbl">Sidebar visibility</div>
              <div class="seg-row" role="radiogroup" aria-label="Sidebar visibility">
                <button
                  type="button"
                  role="radio"
                  aria-checked={!curCollapsed}
                  class="seg-btn"
                  class:on={!curCollapsed}
                  disabled={subSaving}
                  onclick={() => toggleSidebarVisible(false)}
                >
                  Shown
                </button>
                <button
                  type="button"
                  role="radio"
                  aria-checked={curCollapsed}
                  class="seg-btn"
                  class:on={curCollapsed}
                  disabled={subSaving}
                  onclick={() => toggleSidebarVisible(true)}
                >
                  Collapsed
                </button>
              </div>
            </div>
          </div>

          <div class="v-sec">
            <div class="v-lbl-row">
              <span class="v-lbl">Default landing mode</span>
              {#if policies.landing_mode === false}<span class="tiny muted">Locked by org</span>{/if}
            </div>
            <div class="seg-row" role="radiogroup" aria-label="Default landing mode">
              <button
                type="button"
                role="radio"
                aria-checked={curLanding === 'chat'}
                class="seg-btn"
                class:on={curLanding === 'chat'}
                disabled={policies.landing_mode === false || subSaving}
                onclick={() => savePrefs({ landing_mode: 'chat' }, 'Landing mode set to Chat.')}
              >
                Chat
              </button>
              {#if gate.enabled}
                <button
                  type="button"
                  role="radio"
                  aria-checked={curLanding === 'work'}
                  class="seg-btn"
                  class:on={curLanding === 'work'}
                  disabled={policies.landing_mode === false || subSaving}
                  onclick={() => savePrefs({ landing_mode: 'work' }, 'Landing mode set to Work.')}
                >
                  Work
                </button>
              {/if}
            </div>
          </div>

        {:else if palette.view === 'default_model'}
          {@const currentModelId = modelTab === 'work' ? app.me?.user?.prefs?.default_model_work : app.me?.user?.prefs?.default_model_chat}
          <div class="v-sec">
            <div class="model-top">
              <div class="seg-row" role="tablist" aria-label="Default model scope">
                <button
                  type="button"
                  role="tab"
                  aria-selected={modelTab === 'chat'}
                  class="seg-btn"
                  class:on={modelTab === 'chat'}
                  onclick={() => { modelTab = 'chat'; modelSel = 0; modelFilterEl?.focus(); }}
                >
                  Chat default
                </button>
                {#if gate.enabled}
                  <button
                    type="button"
                    role="tab"
                    aria-selected={modelTab === 'work'}
                    class="seg-btn"
                    class:on={modelTab === 'work'}
                    onclick={() => { modelTab = 'work'; modelSel = 0; modelFilterEl?.focus(); }}
                  >
                    Work default
                  </button>
                {/if}
              </div>
              <input
                bind:this={modelFilterEl}
                type="text"
                class="hex-in"
                placeholder="Filter models…"
                aria-label="Filter models"
                bind:value={modelQuery}
                oninput={() => (modelSel = 0)}
                onkeydown={handleModelFilterKey}
              />
            </div>

            <div class="v-list model-list" role="listbox" aria-label="Available models">
              <button
                type="button"
                role="option"
                aria-selected={modelSel === 0}
                class="v-row"
                class:on={modelSel === 0 || !currentModelId}
                disabled={policies.model_defaults === false || subSaving}
                onclick={() => savePrefs(modelTab === 'work' ? { default_model_work: null } : { default_model_chat: null }, 'Reset to organisation default model.')}
              >
                <span class="v-row-main">
                  <span class="v-row-lbl">Organisation default</span>
                  <span class="v-row-hint">Clear personal override</span>
                </span>
                {#if !currentModelId}<Icon name="check" size={16} />{/if}
              </button>

              {#if (modelTab === 'chat' && chatModelsLoading) || (modelTab === 'work' && workModelsLoading)}
                <div class="empty tiny muted">Loading accessible models…</div>
              {:else}
                {#each filteredModels as m, i (m.id)}
                  {@const active = currentModelId === m.id}
                  <button
                    type="button"
                    role="option"
                    aria-selected={modelSel === i + 1}
                    class="v-row"
                    class:on={modelSel === i + 1 || active}
                    disabled={policies.model_defaults === false || subSaving}
                    onmousemove={() => (modelSel = i + 1)}
                    onclick={() => savePrefs(
                      modelTab === 'work' ? { default_model_work: m.id } : { default_model_chat: m.id },
                      `Default ${modelTab === 'work' ? 'Work' : 'Chat'} model set to ${m.label}.`
                    )}
                  >
                    <ModelIcon icon={m.icon} label={m.label} size={18} />
                    <span class="v-row-main">
                      <span class="v-row-lbl">{m.label}</span>
                      {#if m.hint}<span class="v-row-hint">{m.hint}</span>{/if}
                    </span>
                    {#if active}<Icon name="check" size={16} />{/if}
                  </button>
                {:else}
                  <div class="empty tiny muted">No matching models available.</div>
                {/each}
              {/if}
            </div>
          </div>

        {:else if palette.view === 'default_permission_mode'}
          {@const maxMode = (policies.max_mode || 'ask') as 'ask' | 'auto' | 'full'}
          {@const curPerm = resolved.default_permission_mode || 'ask'}
          <div class="v-list" role="radiogroup" aria-label="Default Work permission mode">
            {#each PERMISSION_MODE_META as pm (pm.id)}
              {@const blocked = MODE_ORDER[pm.id] > MODE_ORDER[maxMode]}
              {@const active = curPerm === pm.id}
              <button
                type="button"
                role="radio"
                aria-checked={active}
                class="v-row"
                class:on={active}
                disabled={blocked || policies.work_defaults === false || subSaving}
                onclick={() => savePrefs({ default_permission_mode: pm.id }, `Permission mode set to ${pm.label}.`)}
              >
                <span class="v-row-main">
                  <span class="v-row-lbl">{pm.label}</span>
                  <span class="v-row-hint">{pm.hint}</span>
                </span>
                {#if blocked}
                  <span class="badge locked"><Icon name="lock" size={11} /> Blocked by org policy</span>
                {:else if active}
                  <Icon name="check" size={16} />
                {/if}
              </button>
            {/each}
          </div>

        {:else if palette.view === 'default_reasoning'}
          {@const curReas = resolved.default_reasoning ?? ''}
          <div class="v-list" role="radiogroup" aria-label="Default reasoning effort">
            <button
              type="button"
              role="radio"
              aria-checked={!curReas}
              class="v-row"
              class:on={!curReas}
              disabled={policies.work_defaults === false || subSaving}
              onclick={() => savePrefs({ default_reasoning: null }, 'Reasoning effort reset to org default.')}
            >
              <span class="v-row-main">
                <span class="v-row-lbl">Organisation / model default</span>
                <span class="v-row-hint">Let each model decide unless overridden</span>
              </span>
              {#if !curReas}<Icon name="check" size={16} />{/if}
            </button>
            {#each REASONING_LEVEL_META as lv (lv.id)}
              {@const active = curReas === lv.id}
              <button
                type="button"
                role="radio"
                aria-checked={active}
                class="v-row"
                class:on={active}
                disabled={policies.work_defaults === false || subSaving}
                onclick={() => savePrefs({ default_reasoning: lv.id }, `Reasoning effort set to ${lv.label}.`)}
              >
                <span class="v-row-main">
                  <span class="v-row-lbl">{lv.label}</span>
                  <span class="v-row-hint">{lv.hint}</span>
                </span>
                {#if active}<Icon name="check" size={16} />{/if}
              </button>
            {/each}
          </div>

        {:else if palette.view === 'default_research_depth'}
          {@const maxDepth = policies.max_research_depth || 'standard'}
          {@const curDepth = resolved.default_research_depth || 'standard'}
          <div class="v-list" role="radiogroup" aria-label="Default research depth">
            {#each RESEARCH_DEPTH_META as dp (dp.id)}
              {@const blocked = DEPTH_ORDER[dp.id] > (DEPTH_ORDER[maxDepth] ?? 1)}
              {@const active = curDepth === dp.id}
              <button
                type="button"
                role="radio"
                aria-checked={active}
                class="v-row"
                class:on={active}
                disabled={blocked || policies.work_defaults === false || subSaving}
                onclick={() => savePrefs({ default_research_depth: dp.id }, `Research depth set to ${dp.label}.`)}
              >
                <span class="v-row-main">
                  <span class="v-row-lbl">{dp.label}</span>
                  <span class="v-row-hint">{dp.hint}</span>
                </span>
                {#if blocked}
                  <span class="badge locked"><Icon name="lock" size={11} /> Blocked by org policy</span>
                {:else if active}
                  <Icon name="check" size={16} />
                {/if}
              </button>
            {/each}
          </div>

        {:else if palette.view === 'plugins'}
          {@const caps = w2.capabilities}
          {@const disabledTools = new Set<string>(resolved.default_disabled_tools ?? [])}
          <div class="v-sec">
            <div class="v-lbl-row">
              <span class="v-lbl">Default enabled Work tools</span>
              {#if policies.work_defaults === false}<span class="tiny muted">Locked by org</span>{/if}
            </div>
            <div class="tool-grid">
              {#each TOOL_OPTION_META as t (t.id)}
                {@const enabled = !disabledTools.has(t.id)}
                <label class="chk-row" class:disabled={policies.work_defaults === false}>
                  <input
                    type="checkbox"
                    checked={enabled}
                    disabled={policies.work_defaults === false || subSaving}
                    onchange={() => toggleDisabledTool(t.id)}
                  />
                  <span>{t.label}</span>
                </label>
              {/each}
            </div>
          </div>

          {#if caps}
            <div class="v-sec">
              <div class="v-lbl">Work runtime capabilities</div>
              <div class="cap-strip">
                <span class="badge">{caps.web_search ? 'Web search ready' : 'Web search off'}</span>
                <span class="badge">{caps.academic_search ? 'Academic search ready' : 'Academic off'}</span>
                <span class="badge">{caps.browser ? 'Browser ready' : 'Browser off'}</span>
                <span class="badge">{caps.sandbox_shell ? 'Terminal ready' : 'Terminal off'}</span>
                <span class="badge">{caps.image_generation ? 'Image gen ready' : 'Image gen off'}</span>
              </div>
            </div>

            {#if caps.skills?.length}
              <div class="v-sec">
                <div class="v-lbl">Skills ({caps.skills.length})</div>
                <div class="v-list">
                  {#each caps.skills as sk (sk.id)}
                    <button
                      type="button"
                      class="v-row"
                      onclick={() => {
                        palette.open = false;
                        void goto(`/work?skill=${encodeURIComponent(sk.id)}`);
                      }}
                    >
                      <Icon name="work" size={15} />
                      <span class="v-row-main">
                        <span class="v-row-lbl">{sk.name}</span>
                        {#if sk.description}<span class="v-row-hint">{sk.description}</span>{/if}
                      </span>
                      {#if sk.scope}<span class="badge">{sk.scope}</span>{/if}
                    </button>
                  {/each}
                </div>
              </div>
            {/if}

            {#if caps.mcp_servers?.length}
              <div class="v-sec">
                <div class="v-lbl">MCP servers ({caps.mcp_servers.length})</div>
                <div class="v-list">
                  {#each caps.mcp_servers as srv (srv.id)}
                    <div class="v-row static">
                      <Icon name="plugin" size={15} />
                      <span class="v-row-main">
                        <span class="v-row-lbl">{srv.label}</span>
                        {#if srv.description}<span class="v-row-hint">{srv.description}</span>{/if}
                      </span>
                      <span class="badge">Connected</span>
                    </div>
                  {/each}
                </div>
              </div>
            {/if}
          {:else}
            <p class="tiny muted">Loading Work capabilities…</p>
          {/if}

        {:else if palette.view === 'notifications'}
          <div class="v-list">
            {#each NOTIFICATION_META as item (item.key)}
              {@const on = !!effectiveNotifs[item.key]}
              <label class="v-row chk-card">
                <span class="v-row-main">
                  <span class="v-row-lbl">{item.label}</span>
                  <span class="v-row-hint">{item.hint}</span>
                </span>
                <input
                  type="checkbox"
                  checked={on}
                  disabled={subSaving}
                  onchange={() => toggleNotif(item.key)}
                />
              </label>
            {/each}
          </div>

        {:else if palette.view === 'shortcuts'}
          <div class="v-sec">
            <div class="v-lbl">Spotlight shortcut</div>
            <div class="seg-row wrap" role="radiogroup" aria-label="Spotlight shortcut">
              {#each SPOTLIGHT_SHORTCUTS as sc (sc.id)}
                {@const active = effectiveShortcuts.spotlight === sc.id}
                <button
                  type="button"
                  role="radio"
                  aria-checked={active}
                  class="seg-btn"
                  class:on={active}
                  disabled={subSaving}
                  onclick={() => saveSpotlightShortcut(sc.id)}
                >
                  {sc.label}
                </button>
              {/each}
            </div>
          </div>

          <div class="v-sec">
            <div class="v-lbl">Action shortcuts (click to record)</div>
            <div class="v-list">
              {#each SHORTCUT_ACTION_META.filter((a) => a.key !== 'spotlight') as item (item.key)}
                {@const recording = recordingKey === item.key}
                <div class="v-row static">
                  <span class="v-row-main">
                    <span class="v-row-lbl">{item.label}</span>
                    <span class="v-row-hint">{item.hint}</span>
                  </span>
                  <button
                    type="button"
                    class="rec-btn"
                    class:recording
                    disabled={subSaving}
                    onclick={() => {
                      subError = '';
                      recordingKey = recording ? null : item.key;
                    }}
                  >
                    {#if recording}
                      Press keys… (Esc)
                    {:else}
                      <kbd>{effectiveShortcuts[item.key] || DEFAULT_SHORTCUTS[item.key]}</kbd>
                    {/if}
                  </button>
                </div>
              {/each}
            </div>
          </div>

          <div class="v-foot-row">
            <button
              type="button"
              class="btn-link"
              disabled={subSaving}
              onclick={() => savePrefs({ shortcuts: null, spotlight_shortcut: null }, 'Keyboard shortcuts reset to defaults.')}
            >
              Reset shortcuts to defaults
            </button>
          </div>

        {:else if palette.view === 'reset_prefs'}
          <div class="reset-box">
            <p class="reset-p">
              Reset all personal theme, accent colour, background, message styling, typography, default model, Work default, notification, and keyboard shortcut overrides back to your organisation defaults.
            </p>
            <div class="reset-actions">
              <button type="button" class="btn-sec" disabled={subSaving} onclick={exitSubView}>
                Cancel
              </button>
              <button type="button" class="btn-danger" disabled={subSaving} onclick={confirmResetAll}>
                {subSaving ? 'Resetting…' : 'Confirm reset to defaults'}
              </button>
            </div>
          </div>
        {/if}
      </div>

      <div class="foot">
        <span class="tiny muted">Esc or Backspace to return · Changes save live</span>
        <span class="tiny muted"><kbd>Esc</kbd></span>
      </div>
    {/if}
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
    top: min(12vh, 96px);
    transform: translateX(-50%);
    width: min(700px, calc(100vw - 24px));
    max-height: min(78vh, 660px);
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
  .opt-chev { display: grid; color: var(--fg-muted); }
  .badge {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    font-size: 11px;
    padding: 1px 7px;
    border-radius: 999px;
    background: var(--bg-2);
    border: 1px solid var(--border);
    color: var(--fg-muted);
    white-space: nowrap;
  }
  .badge.locked {
    color: var(--fg-2);
    border-color: var(--border-strong);
  }
  .swatch-dot {
    width: 12px;
    height: 12px;
    border-radius: 50%;
    border: 1px solid var(--border-strong);
    flex: none;
  }
  .swatch-dot.lg {
    width: 14px;
    height: 14px;
  }
  .empty { padding: 20px 12px; text-align: center; font-size: 13.5px; }

  /* Inline Sub-views */
  .sub-head {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 10px 14px;
    border-bottom: 1px solid var(--border);
    background: var(--bg-2);
    flex: none;
  }
  .back-btn {
    all: unset;
    box-sizing: border-box;
    display: inline-flex;
    align-items: center;
    gap: 4px;
    padding: 4px 8px;
    border-radius: var(--radius-sm);
    font-size: 12.5px;
    font-weight: 500;
    color: var(--fg-2);
    background: var(--surface);
    border: 1px solid var(--border);
    cursor: pointer;
    flex: none;
  }
  .back-btn:hover { background: var(--hover); color: var(--fg); }
  .back-btn:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .sub-ttl-wrap {
    display: flex;
    align-items: center;
    gap: 8px;
    flex: 1;
    min-width: 0;
  }
  .sub-ico {
    width: 28px;
    height: 28px;
    border-radius: var(--radius-sm);
    display: grid;
    place-items: center;
    background: var(--surface);
    border: 1px solid var(--border);
    color: var(--accent);
    flex: none;
  }
  .sub-ttl { font-size: 14px; font-weight: 600; color: var(--fg); line-height: 1.2; }
  .sub-sub { font-size: 12px; color: var(--fg-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .sub-meta { flex: none; display: flex; align-items: center; gap: 6px; }
  .ok-pill {
    font-size: 11px;
    padding: 2px 8px;
    border-radius: 999px;
    background: var(--success-soft);
    color: var(--success);
    font-weight: 500;
    white-space: nowrap;
  }
  .sub-err {
    padding: 8px 14px;
    font-size: 12.5px;
    color: var(--danger);
    background: var(--danger-soft);
    border-bottom: 1px solid var(--border);
    flex: none;
  }
  .sub-body {
    padding: 12px 14px;
    overflow-y: auto;
    flex: 1;
    display: grid;
    gap: 14px;
    align-content: start;
    overscroll-behavior: contain;
  }

  .v-sec { display: grid; gap: 8px; }
  .v-lbl { font-size: 12px; font-weight: 600; color: var(--fg-2); }
  .v-lbl-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
  .grid-2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }
  @media (max-width: 560px) { .grid-2 { grid-template-columns: minmax(0, 1fr); } }

  .v-list { display: grid; gap: 4px; }
  .model-list { max-height: 280px; overflow-y: auto; padding-right: 2px; }
  .v-row {
    all: unset;
    box-sizing: border-box;
    display: flex;
    align-items: center;
    gap: 10px;
    width: 100%;
    padding: 8px 10px;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    background: var(--surface);
    color: var(--fg);
    cursor: pointer;
  }
  .v-row.static { cursor: default; }
  .v-row:not(.static):not([disabled]):hover { background: var(--hover); }
  .v-row.on { background: var(--accent-soft); border-color: var(--accent); }
  .v-row[disabled] { opacity: 0.6; cursor: not-allowed; }
  .v-row:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .v-row-main { flex: 1; min-width: 0; display: grid; gap: 1px; }
  .v-row-lbl { font-size: 13.5px; font-weight: 500; color: var(--fg); }
  .v-row-hint { font-size: 12px; color: var(--fg-muted); }

  .chk-card { justify-content: space-between; }
  .chk-card input[type='checkbox'] { width: 16px; height: 16px; accent-color: var(--accent); cursor: pointer; }

  .swatch-grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(170px, 1fr));
    gap: 6px;
  }
  .swatch-btn {
    all: unset;
    box-sizing: border-box;
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 7px 9px;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    background: var(--surface);
    font-size: 12.5px;
    color: var(--fg);
    cursor: pointer;
  }
  .swatch-btn:hover:not([disabled]) { background: var(--hover); }
  .swatch-btn.on { background: var(--accent-soft); border-color: var(--accent); font-weight: 600; }
  .swatch-btn[disabled] { opacity: 0.6; cursor: not-allowed; }
  .swatch-btn span:nth-child(2) { flex: 1; }

  .swatch-strip { display: flex; flex-wrap: wrap; gap: 6px; }
  .chip-btn {
    all: unset;
    box-sizing: border-box;
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 4px 9px;
    border-radius: 999px;
    border: 1px solid var(--border);
    background: var(--bg-2);
    font-size: 12px;
    color: var(--fg);
    cursor: pointer;
  }
  .chip-btn:hover:not([disabled]) { background: var(--hover); }
  .chip-btn.on { border-color: var(--accent); background: var(--accent-soft); font-weight: 600; }
  .chip-btn[disabled] { opacity: 0.6; cursor: not-allowed; }

  .hex-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .hex-row input[type='color'] {
    width: 34px;
    height: 32px;
    padding: 2px;
    border: 1px solid var(--border-strong);
    border-radius: var(--radius-sm);
    background: var(--surface);
    cursor: pointer;
  }
  .hex-in {
    flex: 1;
    min-width: 110px;
    height: 32px;
    padding: 0 10px;
    border: 1px solid var(--border-strong);
    border-radius: var(--radius-sm);
    background: var(--bg);
    color: var(--fg);
    font: inherit;
    font-size: 13px;
  }
  .hex-in:focus { outline: 2px solid var(--accent); outline-offset: -1px; }

  .preset-grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
    gap: 6px;
  }
  .preset-btn {
    all: unset;
    box-sizing: border-box;
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 6px 8px;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    background: var(--surface);
    font-size: 12.5px;
    color: var(--fg);
    cursor: pointer;
  }
  .preset-btn:hover:not([disabled]) { background: var(--hover); }
  .preset-btn.on { border-color: var(--accent); background: var(--accent-soft); font-weight: 600; }
  .preset-btn[disabled] { opacity: 0.6; cursor: not-allowed; }
  .preset-prev {
    width: 24px;
    height: 24px;
    border-radius: 6px;
    border: 1px solid var(--border-strong);
    flex: none;
  }
  .preset-name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

  .row-actions { display: flex; align-items: center; gap: 6px; }
  .upload-lbl { display: inline-flex; align-items: center; gap: 5px; }
  .upload-lbl.disabled { opacity: 0.6; cursor: not-allowed; }
  .slider-row { display: flex; align-items: center; justify-content: space-between; gap: 12px; }
  .slider-row input[type='range'] { flex: 1; accent-color: var(--accent); }

  .seg-row {
    display: inline-flex;
    flex-wrap: nowrap;
    gap: 2px;
    padding: 2px;
    border-radius: var(--radius-sm);
    background: var(--bg-2);
    border: 1px solid var(--border);
  }
  .seg-row.wrap { flex-wrap: wrap; display: flex; }
  .seg-btn {
    all: unset;
    box-sizing: border-box;
    padding: 4px 10px;
    border-radius: calc(var(--radius-sm) - 2px);
    font-size: 12.5px;
    font-weight: 500;
    color: var(--fg-2);
    cursor: pointer;
    white-space: nowrap;
  }
  .seg-btn:hover:not([disabled]) { color: var(--fg); }
  .seg-btn.on { background: var(--surface); color: var(--fg); box-shadow: var(--shadow-sm); font-weight: 600; }
  .seg-btn[disabled] { opacity: 0.55; cursor: not-allowed; }
  .seg-btn:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }

  .model-top { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
  .tool-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(170px, 1fr)); gap: 6px; }
  .chk-row {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 6px 8px;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border);
    font-size: 12.5px;
    cursor: pointer;
  }
  .chk-row.disabled { opacity: 0.6; cursor: not-allowed; }
  .chk-row input { accent-color: var(--accent); }
  .cap-strip { display: flex; flex-wrap: wrap; gap: 6px; }

  .rec-btn {
    all: unset;
    box-sizing: border-box;
    padding: 4px 9px;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border-strong);
    background: var(--bg-2);
    font-size: 12px;
    color: var(--fg);
    cursor: pointer;
  }
  .rec-btn:hover { background: var(--hover); }
  .rec-btn.recording { border-color: var(--accent); background: var(--accent-soft); color: var(--fg); font-weight: 600; }
  .rec-btn:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }

  .btn-pri, .btn-sec, .btn-danger {
    all: unset;
    box-sizing: border-box;
    padding: 6px 12px;
    border-radius: var(--radius-sm);
    font-size: 12.5px;
    font-weight: 500;
    cursor: pointer;
    white-space: nowrap;
  }
  .btn-pri { background: var(--btn-primary-bg); color: var(--btn-primary-fg); }
  .btn-sec { background: var(--bg-2); color: var(--fg); border: 1px solid var(--border-strong); }
  .btn-danger { background: var(--danger); color: #FFFFFF; }
  .btn-pri[disabled], .btn-sec[disabled], .btn-danger[disabled] { opacity: 0.55; cursor: not-allowed; }
  .btn-pri:focus-visible, .btn-sec:focus-visible, .btn-danger:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .btn-link {
    all: unset;
    font-size: 12.5px;
    color: var(--link);
    cursor: pointer;
  }
  .btn-link:hover { text-decoration: underline; }
  .v-foot-row { display: flex; justify-content: flex-end; }
  .v-err { margin: 0; font-size: 12px; color: var(--danger); }
  .v-ok { margin: 0; font-size: 12px; color: var(--success); }

  .reset-box { display: grid; gap: 12px; padding: 6px 2px; }
  .reset-p { margin: 0; font-size: 13.5px; color: var(--fg-2); line-height: 1.5; }
  .reset-actions { display: flex; justify-content: flex-end; gap: 8px; }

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
