<script lang="ts">
  // Model picker for the composer and the studios. One searchable list: a row per model family, a small context
  // selector for the family's variants (--long, --max, --fast...), a status dot for loaded and failed models, and
  // unavailable models dimmed at the end with their reason as a tooltip. Same props and saved choice as before.
  import { tick } from 'svelte';
  import { patch } from '$lib/api';
  import { refreshCatalogs, type Operation } from '$lib/chat/store.svelte';
  import { errText } from '$lib/chat/thread.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import Popover from '$lib/components/ui/Popover.svelte';
  import ModelIcon from './ModelIcon.svelte';
  import { plainLine, plainTitle } from '$lib/mdfix';

  let { catalog, op = 'text', value = $bindable(), disabled = false, label = 'Model', needVision = false, placement = 'up' }:
    { catalog: any; op?: Operation; value: string | undefined; disabled?: boolean; label?: string; needVision?: boolean; placement?: 'up' | 'down' } = $props();

  let open = $state(false), q = $state(''), sel = $state(0), arrange = $state(false), note = $state('');
  let btn: HTMLButtonElement | undefined = $state(), box: HTMLInputElement | undefined = $state(), listEl: HTMLDivElement | undefined = $state();
  const vAnchor = $derived(btn?.closest('.box') as HTMLElement | null);
  const uid = Math.random().toString(36).slice(2, 8);

  type Member = any;
  type Group = { key: string; sec: string; title: string; label: string; icon: any; members: Member[]; off: boolean; reason: string; ids: string[] };

  const byId = $derived(new Map<string, Member>([...(catalog?.models ?? []), ...(catalog?.unusable ?? [])].map((m: Member) => [m.id, m])));
  const current = $derived(byId.get(value ?? ''));
  const favs = $derived(new Set<string>(catalog?.favourites ?? []));
  const detailed = $derived(catalog?.display?.view === 'detailed');
  const count = $derived((catalog?.models ?? []).length);

  // A variant is the same family with a suffix on the id: qwen3.6-35b-a3b--long is a variant of qwen3.6-35b-a3b.
  // The router name is in `alias` (`id` is an internal id on a real server); the id is the fallback for plain fixtures.
  const nameKey = (m: Member) => String(m.alias ?? m.id).trim();
  const familyOf = (m: Member) => nameKey(m).split('--')[0].trim();
  const suffixOf = (m: Member) => { const s = nameKey(m); const i = s.indexOf('--'); return i < 0 ? '' : s.slice(i + 2).trim(); };
  const nameOf = (m: Member) => String(m.label ?? m.id).replace(/\s*--\w[\w-]*$/, '');
  const VARIANT: Record<string, string> = { long: 'Long context', max: 'Max context', fast: 'Fast', standard: 'Standard' };
  const ctx = (n: number) => (n >= 1_000_000 ? `${Math.round(n / 100_000) / 10}M` : n >= 1024 ? `${Math.round(n / 1024)}K` : String(n));
  const variantName = (m: Member) => { const s = suffixOf(m); const name = s ? (VARIANT[s] ?? s) : 'Standard'; const c = m.details?.context_length; return c ? `${name} · ${ctx(c)}` : name; };
  const hay = (m: Member) => [m.label, m.sub, m.alias, m.provider_label, m.based_on, m.real_id, m.engine, m.details?.parameters, m.details?.family]
    .filter(Boolean).join(' ').toLowerCase();
  const STATE: Record<string, string> = { loaded: 'Loaded', loading: 'Loading', error: 'Failed to load' };
  const sees = (m: Member) => (m.capabilities ?? []).includes('vision');

  // Every family in display order, unfiltered: the variant selector needs the whole family, not the search result.
  const groups = $derived.by<Group[]>(() => {
    if (!catalog) return [];
    const out: Group[] = [];
    const seen = new Set<string>();
    const secs = catalog.sections ?? [];
    for (const s of secs) {
      const fam = new Map<string, Member[]>();
      for (const id of s.models ?? []) {
        const m = byId.get(id);
        if (!m || seen.has(id)) continue;
        seen.add(id);
        const k = familyOf(m);
        fam.set(k, [...(fam.get(k) ?? []), m]);
      }
      for (const [k, list] of fam) {
        const members = [...list].sort((a, b) => (suffixOf(a) ? 1 : 0) - (suffixOf(b) ? 1 : 0) || (a.details?.context_length ?? 0) - (b.details?.context_length ?? 0));
        const off = members.every((m) => m.usable === false);
        out.push({ key: `${s.id}|${k}`, sec: s.id, title: secs.length > 1 || s.id === 'favourites' ? s.title : '', label: nameOf(members.find((m) => !suffixOf(m)) ?? members[0]),
          icon: members[0].icon, members, off, reason: off ? (members[0].reason ?? members[0].access_note ?? '') : '', ids: members.map((m) => m.id) });
      }
    }
    const unavailable = (catalog.unusable ?? []).filter((m: Member) => !seen.has(m.id));
    for (const m of unavailable) out.push({ key: `off|${m.id}`, sec: '_off', title: 'Unavailable', label: nameOf(m), icon: m.icon, members: [m], off: true,
      reason: m.reason ?? m.access_note ?? '', ids: [m.id] });
    return out;
  });

  const current_group = $derived(groups.find((g) => g.ids.includes(value ?? '')));

  // The search result: a family is listed when one of its members matches. Headers only where the server has several sections.
  const rows = $derived.by(() => {
    const t = q.trim().toLowerCase();
    const out: (Group & { i: number })[] = [];
    for (const g of groups) {
      if (t && !g.members.some((m) => hay(m).includes(t) || g.label.toLowerCase().includes(t))) continue;
      out.push({ ...g, i: out.length });
    }
    return out;
  });
  // Section headers appear once per section, the first time its rows show.
  const headerAt = $derived.by(() => {
    const seen = new Set<string>();
    const map = new Map<number, string>();
    for (const r of rows) if (r.title && !seen.has(r.sec)) { seen.add(r.sec); map.set(r.i, r.title); }
    return map;
  });

  // The privacy disclosure appears once above each run of consecutive external models, not on every row.
  const extStart = $derived.by(() => {
    const out = new Set<number>();
    let prev = false;
    for (const r of rows) {
      const ext = !r.off && r.members.some((m) => m.external);
      if (ext && !prev) out.add(r.i);
      prev = ext;
    }
    return out;
  });

  function status(g: Group): string {
    const st = g.members.map((m) => m.state);
    return st.includes('loaded') ? 'loaded' : st.includes('loading') ? 'loading' : st.includes('error') ? 'error' : '';
  }

  $effect(() => { if (!open) return; if (sel >= rows.length) sel = Math.max(0, rows.length - 1); });

  async function show() {
    if (disabled) return;
    open = true; q = ''; arrange = false; note = '';
    await tick();
    const i = groups.findIndex((g) => g.ids.includes(value ?? ''));
    sel = Math.max(0, rows.findIndex((r) => r.key === groups[i]?.key));
    box?.focus();
    scrollSel();
  }
  function hide(focusBtn = true) {
    open = false;
    if (focusBtn) void tick().then(() => btn?.focus());
  }
  function choose(g: Group) {
    if (g.off) return;
    if (g.ids.includes(value ?? '')) return hide(true);
    value = g.ids[0];
    hide(true);
  }
  function pickVariant(id: string) {
    const m = byId.get(id);
    if (!m || m.usable === false) return;
    value = id;
  }
  function key(e: KeyboardEvent) {
    const r = rows[sel];
    if (e.key === 'ArrowDown') { e.preventDefault(); sel = Math.min(rows.length - 1, sel + 1); scrollSel(); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); sel = Math.max(0, sel - 1); scrollSel(); }
    else if (e.key === 'Home' && !q) { e.preventDefault(); sel = 0; scrollSel(); }
    else if (e.key === 'End' && !q) { e.preventDefault(); sel = Math.max(0, rows.length - 1); scrollSel(); }
    else if (e.key === 'Enter' && e.shiftKey && r && !r.off) { e.preventDefault(); star(r.ids[0]); }
    else if (e.key === 'Enter' && r) { e.preventDefault(); choose(r); }
    else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); hide(true); }
    else if (e.key === 'Tab' && !arrange) hide(false);
  }
  function scrollSel() { void tick().then(() => document.getElementById(`mc-${uid}-${sel}`)?.scrollIntoView({ block: 'nearest' })); }

  async function save(body: Record<string, unknown>) {
    note = '';
    try { await patch('/api/me', body); await refreshCatalogs(op); }
    catch (e) { note = errText(e); }
  }
  function star(id: string) {
    const next = favs.has(id) ? [...favs].filter((x) => x !== id) : [...favs, id];
    save({ favourite_models: next });
  }
  const GROUPS: Record<string, string> = { groups: 'Default groups', family: 'Developer', capability: 'Capability', engine: 'Engine', size: 'Size', none: 'Flat list' };
  const SORTS: Record<string, string> = { custom: 'Default order', name: 'Name', size_desc: 'Largest first', size_asc: 'Smallest first', context: 'Longest context' };
  const who = (m: Member) => (m.provider_label ? (m.based_on ? `${m.provider_label}, based on ${m.based_on}` : m.provider_label) : '');
  const tip = (m: Member) => [nameOf(m), who(m), m.usable === false ? (m.reason ? plainTitle(m.reason) : 'Not available to you') : '', STATE[m.state] ?? ''].filter(Boolean).join(' · ');
</script>

<div class="mc" data-mc={uid}>
  <button bind:this={btn} type="button" class="trigger" {disabled} onclick={() => (open ? hide(true) : show())} aria-haspopup="dialog" aria-expanded={open}
    title={current ? [current.label, who(current)].filter(Boolean).join(' · ') : 'Choose a model'}>
    {#if current}<ModelIcon icon={current.icon} label={current.label} size={16} />{/if}
    <span class="sr-only">{label}: </span><span class="name">{current ? current.label : (count ? 'Choose a model' : 'No model available')}</span>
    <Icon name="chevdown" size={14} />
  </button>

  <Popover
    bind:open
    anchor={btn}
    verticalAnchor={placement === 'up' ? vAnchor : null}
    {placement}
    align="right"
    width={320}
    maxHeight={440}
    ariaLabel={`Choose ${label.toLowerCase()}`}
    class="pop"
  >
    <div class="mc-inner">
      <div class="search">
        <Icon name="search" size={14} />
        <input
          bind:this={box}
          bind:value={q}
          oninput={() => (sel = 0)}
          onkeydown={key}
          placeholder="Search models"
          aria-label="Search models"
          role="combobox"
          aria-expanded="true"
          aria-autocomplete="list"
          aria-controls={`mc-${uid}-list`}
          aria-activedescendant={rows[sel] ? `mc-${uid}-${sel}` : undefined}
          autocomplete="off"
          spellcheck="false"
        />
        {#if catalog?.display}
          <button type="button" class="tool" class:on={arrange} aria-expanded={arrange} aria-controls={`mc-${uid}-arr`} title="Sort and group" aria-label="Sort and group"
            onclick={() => (arrange = !arrange)}><Icon name="sliders" size={14} /></button>
        {/if}
      </div>

      {#if arrange && catalog?.display}
        <div class="arr" id={`mc-${uid}-arr`}>
          <label><span>Group</span>
            <select value={catalog.display.group_by} onchange={(e) => save({ picker: { group_by: e.currentTarget.value } })}>
              {#each catalog.choices?.group_by ?? [] as g (g)}<option value={g}>{GROUPS[g] ?? g}</option>{/each}
            </select>
          </label>
          <label><span>Sort</span>
            <select value={catalog.display.sort} onchange={(e) => save({ picker: { sort: e.currentTarget.value } })}>
              {#each catalog.choices?.sort ?? [] as s (s)}<option value={s}>{SORTS[s] ?? s}</option>{/each}
            </select>
          </label>
          <label class="chk"><input type="checkbox" checked={detailed} onchange={(e) => save({ picker: { view: e.currentTarget.checked ? 'detailed' : 'compact' } })} /><span>Details</span></label>
          <button type="button" class="linkish" onclick={() => save({ picker: { view: null, group_by: null, sort: null } })}>Reset</button>
        </div>
      {/if}

      {#if note}<p class="note err" role="alert">{note}</p>{/if}

      <div bind:this={listEl} class="list" id={`mc-${uid}-list`} role="listbox" tabindex="-1" aria-label="Models">
        {#each rows as r (r.key)}
          {#if headerAt.has(r.i)}<div class="sec" role="presentation">{headerAt.get(r.i)}</div>{/if}
          {#if extStart.has(r.i)}<div class="ext" role="note">External: your messages leave this server</div>{/if}
          {@const on = r.ids.includes(value ?? '')}
          {@const st = status(r)}
          {@const fav = !r.off && favs.has(r.ids[0])}
          <div id={`mc-${uid}-${r.i}`} role="option" tabindex="-1" aria-selected={on} aria-disabled={r.off || undefined}
            title={r.off ? (r.reason ? plainTitle(r.reason) : 'Not available to you') : tip(r.members.find((m) => m.id === value) ?? r.members[0])}
            class="opt" class:on={r.i === sel} class:cur={on} class:off={r.off} class:det={detailed}
            onclick={() => choose(r)} onpointermove={() => (sel = r.i)}>
            <span class="lg"><ModelIcon icon={r.icon} label={r.label} size={18} /></span>
            <span class="txt">
              <span class="lb">{r.label}</span>
              {#if detailed && who(r.members[0])}<span class="ln">{who(r.members[0])}</span>{/if}
              {#if r.off && r.reason}<span class="sr-only">{plainLine(r.reason)}</span>{/if}
              {#if needVision && !r.off && !sees(r.members[0])}<span class="ln warn">No image input</span>{/if}
            </span>
            {#if st}<span class="st" data-state={st} aria-hidden="true"></span><span class="sr-only">{STATE[st]}</span>{/if}
            {#if !r.off}
              {@const fl = fav ? `Remove ${r.label} from favourites` : `Add ${r.label} to favourites`}
              <button type="button" class="fav" class:starred={fav} tabindex="-1" aria-label={fl} title={`${fl} (Shift+Enter)`}
                onclick={(e) => { e.stopPropagation(); star(r.ids[0]); }}><Icon name="star" size={13} filled={fav} /></button>
            {/if}
            <span class="ck">{#if on}<Icon name="check" size={14} />{/if}</span>
          </div>
        {:else}
          <p class="empty">{q ? 'No model matches.' : 'No model is available to you for this.'}</p>
        {/each}
      </div>

      {#if current_group && current_group.members.length > 1 && rows.length > 0}
        <label class="variant">
          <span>Context</span>
          <select value={value} onchange={(e) => pickVariant(e.currentTarget.value)} aria-label={`Context for ${current_group.label}`}>
            {#each current_group.members as m (m.id)}<option value={m.id} disabled={m.usable === false}>{variantName(m)}</option>{/each}
          </select>
        </label>
      {/if}
    </div>
  </Popover>
</div>

<style>
  .mc { position: relative; min-width: 0; }
  .trigger { all: unset; box-sizing: border-box; display: inline-flex; align-items: center; gap: 6px; height: 32px; padding: 0 8px 0 10px; border-radius: 999px;
    color: var(--fg-2); cursor: pointer; max-width: 260px; font-size: 13px; font-weight: 500; transition: background var(--fast) var(--ease); }
  .trigger:hover:not(:disabled) { background: var(--hover); color: var(--fg); }
  .trigger:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .trigger:disabled { color: var(--fg-muted); cursor: default; }
  .name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .mc-inner { display: flex; flex-direction: column; max-height: inherit; min-height: 0; }
  .search { display: flex; align-items: center; gap: 8px; margin: 6px; padding: 0 4px 0 10px; height: 34px; border-radius: var(--radius-sm); background: var(--bg-2); color: var(--fg-muted); flex: none; }
  .search input { all: unset; flex: 1; min-width: 0; color: var(--fg); font-size: 13px; }
  .search input::placeholder { color: var(--fg-muted); }
  .search input:focus-visible { outline: none; }
  .search:focus-within { box-shadow: inset 0 0 0 2px var(--accent); }
  .tool { all: unset; display: grid; place-items: center; width: 26px; height: 26px; border-radius: var(--radius-sm); cursor: pointer; color: var(--fg-muted); flex: none; }
  .tool:hover, .tool.on { background: var(--hover); color: var(--fg); } .tool:focus-visible { outline: 2px solid var(--accent); }
  .arr { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; margin: 0 6px 6px; padding: 8px; border-radius: var(--radius-sm); background: var(--bg-2); font-size: 12px; color: var(--fg-muted); flex: none; }
  .arr label { display: inline-flex; align-items: center; gap: 6px; }
  .arr select, .variant select { font: inherit; font-size: 12.5px; color: var(--fg); background: var(--card-bg); border: 1px solid var(--border); border-radius: var(--radius-sm); padding: 2px 4px; max-width: 150px; }
  .arr select:focus-visible, .variant select:focus-visible, .arr input:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .chk { display: inline-flex; align-items: center; gap: 5px; cursor: pointer; }
  .linkish { all: unset; cursor: pointer; text-decoration: underline; text-underline-offset: 2px; margin-left: auto; } .linkish:hover { color: var(--fg); }
  .linkish:focus-visible { outline: 2px solid var(--accent); }
  .note { margin: 0 8px 6px; font-size: 12px; }
  .list { overflow-y: auto; overscroll-behavior: contain; flex: 1 1 auto; min-height: 0; padding: 0 4px 4px; outline: none; }
  .sec { padding: 8px 8px 2px; font-size: 12px; color: var(--fg-muted); }
  .ext { padding: 8px 8px 2px; font-size: 12px; color: var(--warn); }
  .opt { display: flex; align-items: center; gap: 8px; padding: 0 8px; min-height: 32px; border-radius: var(--radius-sm); cursor: pointer; font-size: 13px; color: var(--fg); }
  .opt.det { min-height: 40px; }
  .opt.on { background: var(--hover); }
  .opt.off { color: var(--fg-muted); cursor: default; }
  .opt.off .lb { color: var(--fg-muted); }
  .lg { flex: none; display: grid; place-items: center; width: 18px; height: 18px; }
  .txt { display: grid; flex: 1; min-width: 0; }
  .lb { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .ln { font-size: 12px; color: var(--fg-muted); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; } .ln.warn { color: var(--warn); }
  .st { flex: none; width: 6px; height: 6px; border-radius: 999px; background: var(--success); margin-right: 2px; }
  .st[data-state='loading'] { background: var(--warn); } .st[data-state='error'] { background: var(--danger); }
  .fav { all: unset; display: grid; place-items: center; width: 24px; height: 24px; border-radius: 6px; color: var(--fg-muted); cursor: pointer; opacity: 0; flex: none; }
  .opt:hover .fav, .opt.on .fav, .fav.starred { opacity: 1; }
  .fav.starred { color: var(--fg); }
  .fav:hover { background: var(--selected); color: var(--fg); }
  .fav:focus-visible { outline: 2px solid var(--accent); }
  .ck { display: grid; color: var(--fg); flex: none; width: 14px; }
  .empty { padding: 12px 8px; color: var(--fg-muted); font-size: 13px; margin: 0; }
  .variant { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin: 0; padding: 8px 12px; border-top: 1px solid var(--border); font-size: 12.5px; color: var(--fg-muted); flex: none; }
  @media (max-width: 719px) {
    .trigger { max-width: min(220px, 52vw); }
  }
  @media (pointer: coarse) { .trigger { height: 40px; } .opt { min-height: 44px; } .fav { opacity: 1; width: 34px; height: 34px; } .search { height: 40px; } }
</style>
