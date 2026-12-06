<script lang="ts">
  // Unified stroke icon set (24x24, 1.75 stroke). Product icons only; never decorative, never emoji.
  let { name, size = 18, label = '', filled = false }:
    { name: string; size?: number; label?: string; filled?: boolean } = $props();

  const P: Record<string, string> = {
    chat: 'M4 5h16v11H9l-5 4V5z', code: 'M8 7l-5 5 5 5M16 7l5 5-5 5M14 4l-4 16', image: 'M4 5h16v14H4zM4 15l5-5 4 4 3-3 4 4M9 9.5h.01',
    video: 'M3 6h12v12H3zM15 10l6-3v10l-6-3', cube: 'M12 3l8 4.5v9L12 21l-8-4.5v-9zM4 7.5l8 4.5 8-4.5M12 12v9', audio: 'M5 10v4M9 7v10M13 4v16M17 8v8M21 11v2', knowledge: 'M5 4h11a3 3 0 013 3v13H8a3 3 0 01-3-3zM5 17a3 3 0 013-3h11',
    agents: 'M14 7l3-3 3 3-3 3zM4 20l9-9M4 14l3 3', usage: 'M4 20V10M10 20V4M16 20v-7M22 20H2', help: 'M12 17v.01M9.5 9a2.5 2.5 0 115 0c0 2-2.5 2-2.5 4M3 12a9 9 0 1018 0 9 9 0 10-18 0',
    settings: 'M4 7h10M18 7h2M4 17h2M10 17h10M14 4v6M6 14v6', users: 'M9 11a3.5 3.5 0 100-7 3.5 3.5 0 000 7zM2 20c0-3.5 3-6 7-6s7 2.5 7 6M17 5a3 3 0 010 6M22 20c0-2.5-1.5-4.5-4-5.3',
    shield: 'M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z', cpu: 'M7 7h10v10H7zM10 3v4M14 3v4M10 17v4M14 17v4M3 10h4M3 14h4M17 10h4M17 14h4', list: 'M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01',
    grip: 'M9 6h.01M15 6h.01M9 12h.01M15 12h.01M9 18h.01M15 18h.01', up: 'M12 19V5M6 11l6-6 6 6', down: 'M12 5v14M6 13l6 6 6-6',
    eyeoff: 'M3 3l18 18M10.6 6.1A9.7 9.7 0 0112 6c6 0 10 6 10 6a17 17 0 01-3.2 3.8M6.6 6.6C3.9 8.3 2 12 2 12s4 7 10 7c1.8 0 3.3-.5 4.6-1.2M9.9 9.9a3 3 0 004.2 4.2',
    plus: 'M12 5v14M5 12h14', phone: 'M8 3h8a1 1 0 011 1v16a1 1 0 01-1 1H8a1 1 0 01-1-1V4a1 1 0 011-1zM10.5 18h3', trash: 'M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6', edit: 'M4 20h4L19 9l-4-4L4 16zM13 7l4 4', branch: 'M6 4v10a4 4 0 004 4h4M6 4a2 2 0 100 .01M18 18a2 2 0 100 .01M6 8a4 4 0 004 4h4',
    globe: 'M3 12a9 9 0 1018 0 9 9 0 10-18 0M3 12h18M12 3c2.4 2.5 3.6 5.5 3.6 9s-1.2 6.5-3.6 9M12 3c-2.4 2.5-3.6 5.5-3.6 9s1.2 6.5 3.6 9',
    stop: 'M6 6h12v12H6z', send: 'M4 12l16-8-6 16-3-7z', search: 'M11 4a7 7 0 100 14 7 7 0 000-14zM21 21l-5-5', check: 'M5 12l5 5 9-10', x: 'M6 6l12 12M18 6L6 18',
    chevron: 'M9 6l6 6-6 6', chevdown: 'M6 9l6 6 6-6', chevup: 'M6 15l6-6 6 6', menu: 'M4 7h16M4 12h16M4 17h16', lock: 'M6 11h12v9H6zM8 11V8a4 4 0 018 0v3', eye: 'M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12zM12 9a3 3 0 100 6 3 3 0 000-6z',
    copy: 'M9 9h11v11H9zM5 15V4h11', download: 'M12 4v11M7 11l5 5 5-5M5 20h14', refresh: 'M20 11a8 8 0 00-14-4M4 13a8 8 0 0014 4M4 4v4h4M20 20v-4h-4', sun: 'M12 8a4 4 0 100 8 4 4 0 000-8zM12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.5 1.5M17.5 17.5L19 19M5 19l1.5-1.5M17.5 6.5L19 5',
    moon: 'M20 14A8 8 0 019.5 4 8 8 0 1020 14z', server: 'M4 4h16v6H4zM4 14h16v6H4zM8 7h.01M8 17h.01', key: 'M14 10a4 4 0 11-8 0 4 4 0 018 0zM12.5 13l8 8M17 17.5l2-2', log: 'M6 3h9l4 4v14H6zM9 12h7M9 16h7M9 8h3',
    palette: 'M12 3a9 9 0 100 18c1.5 0 2-1 1.5-2s0-2 1.5-2h2a3 3 0 003-3c0-6-4-11-8-11zM7.5 11h.01M10 7.5h.01M14.5 7.5h.01', nav: 'M3 12l18-9-6 18-3-8z', mail: 'M3 6h18v12H3zM3 7l9 7 9-7',
    info: 'M12 8h.01M11 12h1v5M3 12a9 9 0 1018 0 9 9 0 10-18 0', warn: 'M12 4l10 17H2zM12 10v5M12 18h.01', user: 'M12 12a4 4 0 100-8 4 4 0 000 8zM4 21c0-4 3.5-6 8-6s8 2 8 6',
    history: 'M3 12a9 9 0 109-9 9 9 0 00-7 3.5M3 4v4h4M12 8v5l3 2', attach: 'M20 11l-8.5 8.5a5 5 0 01-7-7L13 4a3.5 3.5 0 015 5l-8.5 8.5a2 2 0 01-3-3L14 7',
    pin: 'M9 4h6l-1 6 4 3v2H6v-2l4-3zM12 15v6', folder: 'M3 6h6l2 2h10v11H3z', sidebar: 'M3 4h18v16H3zM9 4v16',
    more: 'M5 12h.01M12 12h.01M19 12h.01', library: 'M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z', sliders: 'M4 6h9M17 6h3M4 12h3M11 12h9M4 18h11M19 18h1M15 4v4M9 10v4M17 16v4',
    upload: 'M12 16V4M7 9l5-5 5 5M5 20h14', workspaces: 'M3 7h7l2 2h9v10H3zM3 11h18', context: 'M5 5h14v4H5zM5 11h14v4H5zM5 17h9v3H5z', approve: 'M5 12l5 5 9-10M3 21h18', filter: 'M3 5h18l-7 8v6l-4 2v-8z', external: 'M14 4h6v6M20 4l-9 9M18 14v6H4V6h6',
    star: 'M12 3.5l2.6 5.3 5.9.9-4.3 4.1 1 5.8-5.2-2.7-5.2 2.7 1-5.8-4.3-4.1 5.9-.9z', arrowup: 'M12 19V5M5.5 11.5L12 5l6.5 6.5', pause: 'M8 5v14M16 5v14', play: 'M7 4l13 8-13 8z', work: 'M3 8l9-5 9 5v8l-9 5-9-5zM3 8l9 5 9-5M12 13v8', file: 'M6 3h9l4 4v14H6zM14 3v5h5', terminal: 'M3 5h18v14H3zM7 10l3 2-3 2M12 15h5', robot: 'M5 8h14v10H5zM12 4v4M9 13h.01M15 13h.01M3 12v3M21 12v3', network: 'M12 3.5a2 2 0 100 4 2 2 0 000-4zM5 16.5a2 2 0 100 4 2 2 0 000-4zM19 16.5a2 2 0 100 4 2 2 0 000-4zM12 7.5v4.5M12 12l-6 4.5M12 12l6 4.5',
    crop: 'M6 2v14a2 2 0 002 2h14M2 6h14a2 2 0 012 2v14', rotate: 'M20 11a8 8 0 10-2.3 5.7M20 4v7h-7', scissors: 'M6 9a3 3 0 100-6 3 3 0 000 6zM6 21a3 3 0 100-6 3 3 0 000 6zM8.1 7.9L20 20M8.1 16.1L20 4',
    volume: 'M4 9h4l5-4v14l-5-4H4zM16.5 8.5a5 5 0 010 7M19 6a8.5 8.5 0 010 12', volumeoff: 'M4 9h4l5-4v14l-5-4H4zM17 9l5 6M22 9l-5 6',
    fullscreen: 'M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5', exitfs: 'M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5',
    zoomin: 'M11 4a7 7 0 100 14 7 7 0 000-14zM21 21l-5-5M8 11h6M11 8v6', zoomout: 'M11 4a7 7 0 100 14 7 7 0 000-14zM21 21l-5-5M8 11h6',
    replace: 'M4 8h13l-3-3M20 16H7l3 3', stepback: 'M6 5v14M18 6l-9 6 9 6z', stepfwd: 'M18 5v14M6 6l9 6-9 6z', expand: 'M14 4h6v6M10 20H4v-6M20 4l-7 7M4 20l7-7',
    film: 'M4 4h16v16H4zM8 4v16M16 4v16M4 9h4M4 15h4M16 9h4M16 15h4', flip: 'M12 3v18M8 7L3 12l5 5zM16 7l5 5-5 5z', undo: 'M9 14L4 9l5-5M4 9h10a6 6 0 010 12h-3',
    openjutsu: 'M4 6h11v12H4zM15 10l5-2.5v9L15 14M8 9.5l3 2.5-3 2.5',
    imajutsu: 'M4 5h16v14H4zM4 15l5-5 4 4 3-3 4 4M17.5 8.5h.01M9 9.5l1-2 1 2 2 1-2 1-1 2-1-2-2-1z',
    eraser: 'M8 20h12M5.5 15.5l9-9a2 2 0 012.8 0l1.7 1.7a2 2 0 010 2.8L11 19H8l-2.5-2.5a1.4 1.4 0 010-1z', boxsel: 'M4 8V5h3M17 5h3v3M20 16v3h-3M7 19H4v-3M10 5h4M10 19h4M4 10v4M20 10v4',
    move: 'M12 3v18M3 12h18M9 6l3-3 3 3M9 18l3 3 3-3M6 9l-3 3 3 3M18 9l3 3-3 3', redo: 'M15 14l5-5-5-5M20 9H10a6 6 0 000 12h3', compare: 'M12 3v18M4 6h5v12H4zM15 6h5v12h-5z', brush: 'M14 4l6 6-8 8H6v-6zM4 20h5',
    // ---- work2:web ---- Work (0.22.0 / 0.23.0) panel, source links and deliverable file icons
    link: 'M10 14a4 4 0 005.7 0l3-3a4 4 0 00-5.7-5.7l-1 1M14 10a4 4 0 00-5.7 0l-3 3a4 4 0 005.7 5.7l1-1', panel: 'M3 4h18v16H3zM15 4v16', chevleft: 'M15 6l-6 6 6 6',
    spreadsheet: 'M4 4h16v16H4zM4 9h16M4 14h16M10 4v16M15 4v16',
    presentation: 'M3 4h18v12H3zM8 20l4-4 4 4M12 16v4M7 9h10M7 12h6',
    archive: 'M4 4h16v4H4zM5 8h14v12H5zM10 12h4',
    pdf: 'M6 3h9l4 4v14H6zM14 3v5h5M9 14h6M9 17h4',
    // ---- work2:overhaul (0.24.0) ---- effort, mic, plugins, versions, execution inspector
    bolt: 'M13 2L4 14h7l-1 8 9-12h-7z',
    mic: 'M12 3a3 3 0 00-3 3v5a3 3 0 006 0V6a3 3 0 00-3-3zM5 11a7 7 0 0014 0M12 18v4M8 22h8',
    micoff: 'M3 3l18 18M9 9v2a3 3 0 005.1 2.1M15 9V6a3 3 0 00-5.4-1.8M5 11a7 7 0 0011.2 5.6M19 11a7 7 0 01-.7 3M12 18v4M8 22h8',
    plugin: 'M9 3v4M15 3v4M7 7h10v4a5 5 0 01-5 5 5 5 0 01-5-5zM12 16v5',
    versions: 'M12 2l9 4.5-9 4.5-9-4.5zM3 12l9 4.5 9-4.5M3 17l9 4.5 9-4.5',
    inspector: 'M4 5h16v14H4zM9 5v14M13 9h4M13 13h4',
    // ---- 0.25.0 modern iconography additions ----
    logout: 'M9 21H5a2 2 0 01-2-2V5a2 2 0 012-2h4M16 17l5-5-5-5M21 12H9',
    cog: 'M12 9a3 3 0 100 6 3 3 0 000-6zM19.4 15a1.65 1.65 0 00.33 1.82l.06.06a2 2 0 01-2.83 2.83l-.06-.06a1.65 1.65 0 00-1.82-.33 1.65 1.65 0 00-1 1.51V21a2 2 0 01-4 0v-.09a1.65 1.65 0 00-1-1.51 1.65 1.65 0 00-1.82.33l-.06.06a2 2 0 01-2.83-2.83l.06-.06a1.65 1.65 0 00.33-1.82 1.65 1.65 0 00-1.51-1H3a2 2 0 010-4h.09a1.65 1.65 0 001.51-1 1.65 1.65 0 00-.33-1.82l-.06-.06a2 2 0 012.83-2.83l.06.06a1.65 1.65 0 001.82.33H9a1.65 1.65 0 001-1.51V3a2 2 0 014 0v.09a1.65 1.65 0 001 1.51 1.65 1.65 0 001.82-.33l.06-.06a2 2 0 012.83 2.83l-.06.06a1.65 1.65 0 00-.33 1.82V9a1.65 1.65 0 001.51 1H21a2 2 0 010 4h-.09a1.65 1.65 0 00-1.51 1z',
    chart: 'M3 3v18h18M7 15l4-4 3 3 5-6',
    markdown: 'M3 6a2 2 0 012-2h14a2 2 0 012 2v12a2 2 0 01-2 2H5a2 2 0 01-2-2zM7 15V9l2.5 3L12 9v6M16.5 9v6M14.5 13l2 2 2-2',
    html: 'M4 5h16v14H4zM4 9h16M9 13l-2 2 2 2M15 13l2 2-2 2M12.5 12.5l-1 5',
    'globe-code': 'M12 21a9 9 0 118.4-12.3M3 12h11M12 3a14 14 0 010 18M12 3a14 14 0 000 18M16.5 14.5l-2 2 2 2M20.5 14.5l2 2-2 2',
    report: 'M6 3h9l4 4v14H6zM14 3v5h5M9 11h2v3H9zM13 10h2v4h-2zM9 17h6',
    filezip: 'M6 3h9l4 4v14H6zM14 3v5h5M10 7h2M10 10h2M10 13h2M10 16h2v2h-2z',
    hardstop: 'M8 3h8l5 5v8l-5 5H8l-5-5V8zM9 9l6 6M15 9l-6 6',
    regenerate: 'M4 12a8 8 0 0114.9-4M20 4v4h-4M20 12a8 8 0 01-14.9 4M4 20v-4h4',
    bot: 'M12 3v3M5 8h14a2 2 0 012 2v7a2 2 0 01-2 2H5a2 2 0 01-2-2v-7a2 2 0 012-2zM9 13h.01M15 13h.01M9 16.5h6',
    project: 'M3 7a2 2 0 012-2h4l2 2h8a2 2 0 012 2v9a2 2 0 01-2 2H5a2 2 0 01-2-2zM8 13h8M8 16h5'
  };

  type ExtraShape =
    | { tag: 'path'; d: string; fill?: string; stroke?: string }
    | { tag: 'circle'; cx: number; cy: number; r: number; fill?: string }
    | { tag: 'rect'; x: number; y: number; width: number; height: number; rx?: number };

  const MULTI: Record<string, ExtraShape[]> = {
    bot: [{ tag: 'circle', cx: 9, cy: 13, r: 1, fill: 'currentColor' }, { tag: 'circle', cx: 15, cy: 13, r: 1, fill: 'currentColor' }]
  };

  $effect(() => {
    const isDev = typeof import.meta !== 'undefined' && Boolean((import.meta as { env?: { DEV?: boolean } }).env?.DEV);
    if (isDev && name && !P[name]) {
      console.warn(`[Icon] Unknown icon name: "${name}"`);
    }
  });
</script>
<svg
  width={size}
  height={size}
  viewBox="0 0 24 24"
  fill={filled ? 'currentColor' : 'none'}
  stroke="currentColor"
  stroke-width="1.75"
  stroke-linecap="round"
  stroke-linejoin="round"
  aria-hidden={label ? undefined : 'true'}
  role={label ? 'img' : undefined}
  aria-label={label || undefined}
>
  <path d={P[name] ?? P.info} />
  {#if MULTI[name]}
    {#each MULTI[name] as sh, idx (idx)}
      {#if sh.tag === 'path'}
        <path d={sh.d} fill={sh.fill ?? 'none'} stroke={sh.stroke ?? 'currentColor'} />
      {:else if sh.tag === 'circle'}
        <circle cx={sh.cx} cy={sh.cy} r={sh.r} fill={sh.fill ?? 'none'} stroke="none" />
      {:else if sh.tag === 'rect'}
        <rect x={sh.x} y={sh.y} width={sh.width} height={sh.height} rx={sh.rx ?? 0} />
      {/if}
    {/each}
  {/if}
</svg>
