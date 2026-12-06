<script lang="ts">
  // A model's icon: the administrator's upload, else the developer's bundled logo (static/model-logos, only marks whose
  // owners allow this use; see NOTICE.md), else an inline license-free geometric/monogram 24x24 SVG mark.
  // One-colour bundled logos are drawn as a mask in the text colour so they read on light and dark; a colour logo with a
  // one-colour variant swaps to it on dark surfaces.
  type Ic = { asset?: string; logo?: string; mask?: boolean; dark?: string; mark?: string | null; tone?: string | null };
  let { icon, label = '', size = 20 }: { icon?: Ic | null; label?: string; size?: number } = $props();

  const mark = $derived(icon?.mark || (label.trim()[0] ?? '?').toUpperCase());

  // Original license-free 24x24 geometric SVG emblems for recognized provider families without bundled logos (per NOTICE.md).
  // Every path uses clean geometric primitives (never third-party trademarks).
  const PROVIDER_EMBLEM: Record<string, string> = {
    Yb: 'M12 4l7 4v8l-7 4-7-4V8zM12 4v8M12 12l7-4M12 12l-7-4',                  // Yaob: isometric node cube
    OA: 'M12 4.5a3.5 3.5 0 013.5 3.5c0 2-3.5 4-3.5 4s-3.5-2-3.5-4A3.5 3.5 0 0112 4.5zM19.5 12a3.5 3.5 0 01-3.5 3.5c-2 0-4-3.5-4-3.5s2-3.5 4-3.5a3.5 3.5 0 013.5 3.5zM12 19.5A3.5 3.5 0 018.5 16c0-2 3.5-4 3.5-4s3.5 2 3.5 4a3.5 3.5 0 01-3.5 3.5zM4.5 12A3.5 3.5 0 018 8.5c2 0 4 3.5 4 3.5s-2 3.5-4 3.5A3.5 3.5 0 014.5 12z', // Cloud/OpenAI-compat: 4-petal loop
    Cl: 'M12 4v16M5.5 7.5l13 9M18.5 7.5l-13 9',                                // Anthropic-style: crisp 6-ray radial bars
    Ll: 'M8 8a4 4 0 100 8c2.2 0 3.2-1.8 4-4 .8-2.2 1.8-4 4-4a4 4 0 110 8c-2.2 0-3.2-1.8-4-4-.8-2.2-1.8-4-4-4z', // Meta/Llama-style: continuous twin loop
    Gi: 'M12 3.5L14.5 9.5 20.5 12 14.5 14.5 12 20.5 9.5 14.5 3.5 12 9.5 9.5z', // Gemini-style: 4-point compass diamond
    Gm: 'M12 4a8 8 0 108 8h-8v-3h4.5',                                        // Google/Gemma-style: open geometric arc
    Ph: 'M4.5 4.5h6.5v6.5H4.5zM13 4.5h6.5v6.5H13zM4.5 13h6.5v6.5H4.5zM13 13h6.5v6.5H13z', // Microsoft/Phi-style: 4-pane grid
    Ki: 'M15.5 5A7.5 7.5 0 1019 16.5 6 6 0 0115.5 5z',                        // Moonshot/Kimi: geometric crescent
    GL: 'M12 3.5l7.5 4.5v8L12 20.5 4.5 16V8zM8.5 10.5h7M8.5 14h5',            // Zhipu/GLM: geometric prism
    Co: 'M7 9.5a3.5 3.5 0 013.5-3.5h4A3.5 3.5 0 0118 9.5v0A3.5 3.5 0 0114.5 13h-4A3.5 3.5 0 017 9.5zM6 16.5a2.5 2.5 0 012.5-2.5h3a2.5 2.5 0 012.5 2.5v0a2.5 2.5 0 01-2.5 2.5h-3A2.5 2.5 0 016 16.5z', // Cohere: paired capsules
    Gr: 'M5 7h14M5 12h14M5 17h10',                                             // IBM/Granite: stacked bars
    Nv: 'M4 12c2.5-4.5 6.5-6.5 11-5.5 2.8.6 4.8 2.8 5 5.5-.2 2.7-2.2 4.9-5 5.5-4.5 1-8.5-1-11-5.5zM12 9.5a2.5 2.5 0 100 5 2.5 2.5 0 000-5z', // NVIDIA-style: geometric lens
    Ol: 'M5 6.5c3 0 5.5 1 7 2.5 1.5-1.5 4-2.5 7-2.5v11c-3 0-5.5 1-7 2.5-1.5-1.5-4-2.5-7-2.5zM12 9v11', // Ai2/OLMo: open book
    Tn: 'M12 5a2 2 0 100 4 2 2 0 000-4zM6.5 15a2 2 0 100 4 2 2 0 000-4zM17.5 15a2 2 0 100 4 2 2 0 000-4zM10.8 8.6L7.7 15.4M13.2 8.6l3.1 6.8M8.5 17h7', // Trinodal: 3-node triad
    SD: 'M12 4a8 8 0 100 16 8 8 0 000-16zM12 8l3.5 6h-7z',                     // Stability: aperture prism
    Dp: 'M6 14c2-4 5-6 12-5-2 3-5 5-8 5H6zM9 17h6',                            // Dolphin: geometric fin arc
    Nh: 'M12 4l6 4v8l-6 4-6-4V8zM9 10l3-2 3 2v4l-3 2-3-2z',                   // Nous: nested hex
    Hh: 'M6 6h12v12H6zM10 10h4v4h-4z',                                         // huihui: nested square
    HC: 'M5 8l7-4 7 4v8l-7 4-7-4zM8 12h8'                                      // HauhauCS: framed bar
  };

  const emblem = $derived(icon?.mark ? PROVIDER_EMBLEM[icon.mark] ?? null : null);
  const bgTone = $derived(icon?.tone || null);
</script>

{#if icon?.asset}
  <img class="mi" src={`/api/assets/${icon.asset}`} alt="" width={size} height={size} style:width="{size}px" style:height="{size}px" />
{:else if icon?.logo && icon.mask}
  <span class="mi mask" aria-hidden="true" style:width="{size}px" style:height="{size}px" style:--logo="url({icon.logo})"></span>
{:else if icon?.logo}
  <span class="mi" class:swap={!!icon.dark} aria-hidden="true" style:width="{size}px" style:height="{size}px">
    <img class="lg" src={icon.logo} alt="" width={size} height={size} />
    {#if icon.dark}<span class="dk mask" style:width="{size}px" style:height="{size}px" style:--logo="url({icon.dark})"></span>{/if}
  </span>
{:else}
  <span class="mi mark" class:plain={!bgTone} aria-hidden="true" style:width="{size}px" style:height="{size}px">
    {#if emblem}
      <svg viewBox="0 0 24 24" width={size} height={size} class="vec">
        <rect
          x="1"
          y="1"
          width="22"
          height="22"
          rx="6"
          fill={bgTone || 'var(--bg-2)'}
          stroke={bgTone ? 'none' : 'var(--border-strong)'}
          stroke-width="1.25"
        />
        <path
          d={emblem}
          fill="none"
          stroke={bgTone ? '#ffffff' : 'currentColor'}
          stroke-width="1.75"
          stroke-linecap="round"
          stroke-linejoin="round"
        />
      </svg>
      <span class="sr-only">{mark}</span>
    {:else}
      <svg viewBox="0 0 24 24" width={size} height={size} class="vec">
        <rect
          x="1"
          y="1"
          width="22"
          height="22"
          rx="6"
          fill={bgTone || 'var(--bg-2)'}
          stroke={bgTone ? 'none' : 'var(--border-strong)'}
          stroke-width="1.25"
        />
        <text
          x="12"
          y="12.5"
          text-anchor="middle"
          dominant-baseline="central"
          fill={bgTone ? '#ffffff' : 'currentColor'}
          font-family="var(--font)"
          font-weight="600"
          font-size={mark.length > 1 ? '10.5' : '12.5'}
          letter-spacing="-0.03em"
        >{mark}</text>
      </svg>
    {/if}
  </span>
{/if}

<style>
  .mi { flex: none; border-radius: calc(var(--radius-sm) * 0.75); object-fit: contain; display: inline-grid; place-items: center; }
  .lg { width: 100%; height: 100%; object-fit: contain; grid-area: 1 / 1; }
  .dk { display: none; grid-area: 1 / 1; }
  :global([data-variant='dark']) .swap .lg { display: none; }
  :global([data-variant='dark']) .swap .dk { display: block; }
  .mask { background: var(--fg); -webkit-mask: var(--logo) center / contain no-repeat; mask: var(--logo) center / contain no-repeat; border-radius: 0; }
  .mark { color: var(--fg-2); line-height: 1; }
  .mark.plain { color: var(--fg-muted); }
  .vec { display: block; width: 100%; height: 100%; }
</style>
