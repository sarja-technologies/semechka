// Client-side personalisation engine: curated WCAG-compliant palettes, safe SVG surface textures,
// live WCAG contrast checking mirroring backend theme_svc, token/CSS application, and instant live preview/revert.
import { PRESETS, contrast, mix, parseColor, toHex, type ThemeBundle, type TokenValues } from './theme';

export type Variant = 'light' | 'dark';

export type CuratedSwatch = {
  id: string;
  label: string;
  light: string;
  dark: string;
};

export type BgPreset = {
  id: string;
  label: string;
  kind: 'texture' | 'pattern' | 'grid' | 'dots';
  light: string;
  dark: string;
  size: string;
  svg: (variant: Variant) => string;
};

export type UserColorOverrides = {
  chat_bg_color?: string | null;
  sidebar_bg_color?: string | null;
  accent_color?: string | null;
  user_bubble_color?: string | null;
  assistant_bg_color?: string | null;
};

export type ResolvedPersonalisation = {
  theme?: string | null;
  accent_color?: string | null;
  user_bubble_color?: string | null;
  user_align?: 'right' | 'left' | null;
  assistant_appearance?: 'flat' | 'card' | 'tinted' | null;
  assistant_bg_color?: string | null;
  chat_bg_color?: string | null;
  chat_bg_image?: string | null;
  chat_bg_scrim?: number | null;
  sidebar_bg_color?: string | null;
  sidebar_collapsed?: boolean | null;
  sidebar_width?: number | null;
  density?: 'comfortable' | 'compact' | null;
  font_size?: number | null;
  conversation_width?: 'narrow' | 'normal' | 'wide' | null;
  reduced_motion?: 'system' | 'on' | 'off' | null;
  landing_mode?: 'chat' | 'work' | null;
};

export type ContrastIssue = {
  field: keyof UserColorOverrides;
  label: string;
  message: string;
  ratio: number;
  min: number;
};

export type ContrastCheckResult = {
  ok: boolean;
  errors: ContrastIssue[];
  byField: Partial<Record<keyof UserColorOverrides, string>>;
};

/** Curated accent swatches matching backend theme_svc.ACCENT_SWATCHES. */
export const CURATED_ACCENTS: CuratedSwatch[] = [
  { id: 'teal', label: 'Teal', light: '#0B6E69', dark: '#6CC3B9' },
  { id: 'ocean', label: 'Ocean Blue', light: '#1D568C', dark: '#78B7F0' },
  { id: 'forest', label: 'Forest Green', light: '#1F6B48', dark: '#6ED0A1' },
  { id: 'amber', label: 'Amber', light: '#875308', dark: '#E6AC4E' },
  { id: 'crimson', label: 'Crimson', light: '#B02A2A', dark: '#F28B86' },
  { id: 'slate', label: 'Slate', light: '#3C4E62', dark: '#9AB4CE' },
];

/** WCAG-safe surface tones for chat & sidebar backgrounds. */
export const CURATED_BG_TONES: CuratedSwatch[] = [
  { id: 'paper', label: 'Warm Paper', light: '#FAF9F5', dark: '#191919' },
  { id: 'stone', label: 'Stone', light: '#F4F4F2', dark: '#1D1E1E' },
  { id: 'sage', label: 'Sage Tint', light: '#F2F5F2', dark: '#171C18' },
  { id: 'mist', label: 'Slate Mist', light: '#F3F5F7', dark: '#181C20' },
  { id: 'sand', label: 'Warm Sand', light: '#F7F4EC', dark: '#1E1B16' },
  { id: 'crisp', label: 'Crisp', light: '#FFFFFF', dark: '#141516' },
];

/** WCAG-safe message bubble tints for user & assistant surfaces. */
export const CURATED_BUBBLE_TONES: CuratedSwatch[] = [
  { id: 'neutral', label: 'Neutral', light: '#EEEEEC', dark: '#2B2B2B' },
  { id: 'teal', label: 'Teal Wash', light: '#E4F0EE', dark: '#203634' },
  { id: 'ocean', label: 'Ocean Wash', light: '#E6EEF6', dark: '#1E2E3E' },
  { id: 'sage', label: 'Sage Wash', light: '#E6F1EA', dark: '#1E3328' },
  { id: 'sand', label: 'Sand Wash', light: '#F5EDE0', dark: '#352D20' },
];

function svgDataUri(markup: string): string {
  return `url("data:image/svg+xml,${encodeURIComponent(markup.replace(/\s+/g, ' ').trim())}")`;
}

/** Built-in background textures & geometric patterns matching theme_svc.BG_PRESETS (zero gradients). */
export const BG_PRESETS: BgPreset[] = [
  {
    id: 'paper-warm',
    label: 'Warm Paper',
    kind: 'texture',
    light: '#F7F5F0',
    dark: '#1C1B19',
    size: '48px 48px',
    svg: (v) => {
      const ink = v === 'dark' ? '#FFFFFF' : '#2C261E';
      return `<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48" viewBox="0 0 48 48"><path d="M0 12h48M0 36h48M12 0v48M36 0v48" stroke="${ink}" stroke-opacity="0.03" stroke-width="1"/><circle cx="18" cy="18" r="0.8" fill="${ink}" fill-opacity="0.05"/><circle cx="40" cy="30" r="0.8" fill="${ink}" fill-opacity="0.05"/></svg>`;
    },
  },
  {
    id: 'slate-mist',
    label: 'Slate Mist',
    kind: 'pattern',
    light: '#F3F5F7',
    dark: '#181C20',
    size: '40px 40px',
    svg: (v) => {
      const ink = v === 'dark' ? '#DCE6F0' : '#263544';
      return `<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40" viewBox="0 0 40 40"><path d="M0 40L40 0M-10 10L10 -10M30 50L50 30" stroke="${ink}" stroke-opacity="0.04" stroke-width="1"/></svg>`;
    },
  },
  {
    id: 'sage-linen',
    label: 'Sage Linen',
    kind: 'texture',
    light: '#F2F5F2',
    dark: '#171C18',
    size: '24px 24px',
    svg: (v) => {
      const ink = v === 'dark' ? '#D6E5D8' : '#223626';
      return `<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24"><path d="M0 6h24M0 18h24M6 0v24M18 0v24" stroke="${ink}" stroke-opacity="0.038" stroke-width="1"/></svg>`;
    },
  },
  {
    id: 'sand-grain',
    label: 'Sand Grain',
    kind: 'pattern',
    light: '#F6F3EC',
    dark: '#1E1B16',
    size: '44px 44px',
    svg: (v) => {
      const ink = v === 'dark' ? '#EDE5D5' : '#3E3322';
      return `<svg xmlns="http://www.w3.org/2000/svg" width="44" height="44" viewBox="0 0 44 44"><circle cx="7" cy="9" r="0.9" fill="${ink}" fill-opacity="0.06"/><circle cx="24" cy="5" r="0.8" fill="${ink}" fill-opacity="0.05"/><circle cx="37" cy="18" r="1" fill="${ink}" fill-opacity="0.055"/><circle cx="14" cy="29" r="0.9" fill="${ink}" fill-opacity="0.06"/><circle cx="32" cy="36" r="0.8" fill="${ink}" fill-opacity="0.05"/></svg>`;
    },
  },
  {
    id: 'technical-grid',
    label: 'Technical Grid',
    kind: 'grid',
    light: '#F4F6F6',
    dark: '#1A1E20',
    size: '28px 28px',
    svg: (v) => {
      const ink = v === 'dark' ? '#D8E3E5' : '#1E3135';
      return `<svg xmlns="http://www.w3.org/2000/svg" width="28" height="28" viewBox="0 0 28 28"><path d="M28 0H0v28" fill="none" stroke="${ink}" stroke-opacity="0.06" stroke-width="1"/></svg>`;
    },
  },
  {
    id: 'dot-matrix',
    label: 'Dot Matrix',
    kind: 'dots',
    light: '#F5F6F5',
    dark: '#191B1A',
    size: '20px 20px',
    svg: (v) => {
      const ink = v === 'dark' ? '#DFE4E1' : '#262C28';
      return `<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20" viewBox="0 0 20 20"><circle cx="10" cy="10" r="1.05" fill="${ink}" fill-opacity="0.085"/></svg>`;
    },
  },
];

const COLOR_LABELS: Record<keyof UserColorOverrides, string> = {
  chat_bg_color: 'Chat background',
  sidebar_bg_color: 'Sidebar background',
  accent_color: 'Accent colour',
  user_bubble_color: 'Your message colour',
  assistant_bg_color: 'Assistant message colour',
};

const COLOR_FIELDS: (keyof UserColorOverrides)[] = [
  'chat_bg_color',
  'sidebar_bg_color',
  'accent_color',
  'user_bubble_color',
  'assistant_bg_color',
];

export function bgPresetStyle(id: string, variant: Variant): { color: string; image: string; size: string } | null {
  const preset = BG_PRESETS.find((p) => p.id === id);
  if (!preset) return null;
  return {
    color: preset[variant],
    image: svgDataUri(preset.svg(variant)),
    size: preset.size,
  };
}

/** Pick `#171717` or `#FFFFFF` (or keep theme `fg`) so text inside custom user bubbles always meets 4.5:1. */
export function safeForegroundFor(bgHex: string, preferredFg = '#171717'): string {
  if (contrast(preferredFg, bgHex, bgHex) >= 4.5) return preferredFg;
  const darkInk = '#171717';
  const lightInk = '#FFFFFF';
  return contrast(darkInk, bgHex, bgHex) >= contrast(lightInk, bgHex, bgHex) ? darkInk : lightInk;
}

/**
 * Mirrors server `theme_svc.validate_user_personalisation_colors` so the settings UI
 * warns immediately before hitting a 422 response on save.
 */
export function contrastCheckUserOverrides(
  values: UserColorOverrides,
  variant: Variant | 'system' = 'light',
  baseValues?: TokenValues,
  fallbackValues?: TokenValues,
): ContrastCheckResult {
  const norm: Partial<Record<keyof UserColorOverrides, string>> = {};
  const errors: ContrastIssue[] = [];
  const byField: Partial<Record<keyof UserColorOverrides, string>> = {};

  const record = (field: keyof UserColorOverrides, message: string, ratio = 0, min = 4.5) => {
    errors.push({ field, label: COLOR_LABELS[field], message, ratio, min });
    if (!byField[field]) byField[field] = message;
  };

  for (const key of COLOR_FIELDS) {
    const raw = values?.[key];
    if (raw === null || raw === undefined || raw === '') continue;
    if (typeof raw !== 'string' || /[;{}<>\\]/.test(raw)) {
      record(key, `${COLOR_LABELS[key]}: invalid colour value.`);
      continue;
    }
    const rgba = parseColor(raw);
    if (!rgba) {
      record(key, `${COLOR_LABELS[key]}: enter a valid HEX colour (e.g. #0B6E69).`);
      continue;
    }
    if (rgba[3] < 0.999) {
      record(key, `${COLOR_LABELS[key]}: transparent colours are not supported.`);
      continue;
    }
    norm[key] = toHex(rgba);
  }

  const variants: TokenValues[] = [];
  if (baseValues) {
    variants.push(baseValues);
    if (fallbackValues) variants.push(fallbackValues);
  } else if (variant === 'system') {
    variants.push(PRESETS.light.values, PRESETS.dark.values);
  } else {
    variants.push(PRESETS[variant].values);
  }

  const chk = (field: keyof UserColorOverrides, fg: string, bg: string, min: number, desc: string) => {
    const ratio = contrast(fg, bg, bg);
    if (ratio + 1e-9 < min) {
      const r2 = Math.round(ratio * 100) / 100;
      record(field, `${COLOR_LABELS[field]}: ${desc} contrast is ${r2.toFixed(2)}:1 (needs ${min.toFixed(1)}:1).`, r2, min);
    }
  };

  for (const vals of variants) {
    const effBg = norm.chat_bg_color || vals.bg;
    if (norm.chat_bg_color) {
      const c = norm.chat_bg_color;
      chk('chat_bg_color', vals.fg, c, 4.5, 'primary text');
      chk('chat_bg_color', vals['fg-2'], c, 4.5, 'secondary text');
      chk('chat_bg_color', vals['fg-muted'], c, 4.5, 'muted text');
      chk('chat_bg_color', vals['border-strong'], c, 3.0, 'control border');
    }
    if (norm.sidebar_bg_color) {
      const c = norm.sidebar_bg_color;
      chk('sidebar_bg_color', vals.fg, c, 4.5, 'primary text');
      chk('sidebar_bg_color', vals['fg-muted'], c, 4.5, 'muted text');
    }
    if (norm.accent_color) {
      const c = norm.accent_color;
      chk('accent_color', c, effBg, 3.0, 'accent on background');
      chk('accent_color', c, effBg, 4.5, 'link text on background');
      chk('accent_color', c, vals['card-bg'], 4.5, 'link text on cards');
    }
    if (norm.user_bubble_color) {
      chk('user_bubble_color', vals.fg, norm.user_bubble_color, 4.5, 'text in your messages');
    }
    if (norm.assistant_bg_color) {
      chk('assistant_bg_color', vals.fg, norm.assistant_bg_color, 4.5, 'text in assistant messages');
    }
  }

  return { ok: errors.length === 0, errors, byField };
}

function validOpaqueHex(raw: string | null | undefined): string | null {
  if (!raw || typeof raw !== 'string') return null;
  const rgba = parseColor(raw);
  if (!rgba || rgba[3] < 0.999) return null;
  return toHex(rgba);
}

function sanitizeBgUrl(raw: string): string | null {
  const s = raw.trim();
  if (/^\/api\/me\/backgrounds\/[^/]+\/[0-9a-f]{24}\.(png|webp|jpg)$/.test(s)) return s;
  if (/^blob:/.test(s)) return s;
  return null;
}

export type ApplyOptions = {
  hasExplicitSidebarWidth?: boolean;
  baseBundle?: ThemeBundle;
};

let activePreview: Partial<ResolvedPersonalisation> | null = null;
let previewHook: (() => void) | null = null;
let lastCtx: {
  resolved: ResolvedPersonalisation;
  baseValues: TokenValues;
  variant: Variant;
  root?: HTMLElement;
  opts?: ApplyOptions;
} | null = null;

export function setPreviewHook(fn: () => void) {
  previewHook = fn;
}

export function getPersonalisationPreview(): Partial<ResolvedPersonalisation> | null {
  return activePreview;
}

/** Temporarily preview personalisation changes live across the whole app; call clearPersonalisationPreview() to revert. */
export function previewPersonalisation(partialResolved: Partial<ResolvedPersonalisation>) {
  activePreview = { ...(activePreview ?? {}), ...partialResolved };
  if (previewHook) {
    previewHook();
  } else if (lastCtx) {
    applyPersonalisation(
      { ...lastCtx.resolved, ...activePreview },
      lastCtx.baseValues,
      lastCtx.variant,
      lastCtx.root,
      lastCtx.opts,
    );
  }
}

/** Discard any active live preview and restore the saved/resolved personalisation state. */
export function clearPersonalisationPreview() {
  if (!activePreview) return;
  activePreview = null;
  if (previewHook) {
    previewHook();
  } else if (lastCtx) {
    applyPersonalisation(lastCtx.resolved, lastCtx.baseValues, lastCtx.variant, lastCtx.root, lastCtx.opts);
  }
}

/**
 * Apply resolved personalisation tokens and data attributes to `:root` (or a preview container).
 * Restores base theme defaults cleanly whenever an override field is null/unset.
 */
export function applyPersonalisation(
  resolved: ResolvedPersonalisation,
  baseValues: TokenValues,
  variant: Variant,
  root?: HTMLElement,
  opts: ApplyOptions = {},
) {
  const el = root ?? (typeof document !== 'undefined' ? document.documentElement : null);
  if (!el) return;
  if (!root) {
    lastCtx = { resolved, baseValues, variant, opts };
  }
  const st = el.style;

  // 1. Background & secondary surface
  const chatBg = validOpaqueHex(resolved.chat_bg_color);
  const effBg = chatBg || baseValues.bg;
  const effBg2 = chatBg
    ? mix(chatBg, variant === 'light' ? '#000000' : '#FFFFFF', variant === 'light' ? 0.04 : 0.06)
    : baseValues['bg-2'];
  st.setProperty('--bg', effBg);
  st.setProperty('--bg-2', effBg2);

  // 2. Sidebar background
  const sideBg = validOpaqueHex(resolved.sidebar_bg_color) || baseValues['sidebar-bg'];
  st.setProperty('--sidebar-bg', sideBg);

  // 3. Accent, brand-2 & contrast-checked link
  const accent = validOpaqueHex(resolved.accent_color);
  if (accent) {
    st.setProperty('--accent', accent);
    st.setProperty('--brand-2', accent);
    const linkOk =
      contrast(accent, effBg, effBg) >= 4.5 &&
      contrast(accent, baseValues['card-bg'], baseValues['card-bg']) >= 4.5;
    st.setProperty('--link', linkOk ? accent : baseValues.link);
    st.setProperty('--focus-ring', `color-mix(in srgb, ${accent} 26%, transparent)`);
  } else {
    st.setProperty('--accent', baseValues.accent);
    st.setProperty('--brand-2', baseValues['brand-2']);
    st.setProperty('--link', baseValues.link);
    st.setProperty('--focus-ring', `color-mix(in srgb, ${baseValues.accent} 26%, transparent)`);
  }

  // 4. User message bubble & safe foreground
  const userBg = validOpaqueHex(resolved.user_bubble_color);
  if (userBg) {
    st.setProperty('--user-msg-bg', userBg);
    st.setProperty('--user-msg-fg', safeForegroundFor(userBg, baseValues.fg));
  } else {
    st.setProperty('--user-msg-bg', baseValues['user-msg-bg']);
    st.setProperty('--user-msg-fg', baseValues['user-msg-fg'] ?? baseValues.fg);
  }

  // 5. Assistant message appearance & surface
  const asstStyle =
    resolved.assistant_appearance === 'card' || resolved.assistant_appearance === 'tinted'
      ? resolved.assistant_appearance
      : 'flat';
  el.dataset.assistantStyle = asstStyle;
  const customAsstBg = validOpaqueHex(resolved.assistant_bg_color);
  if (customAsstBg) {
    st.setProperty('--assistant-msg-bg', customAsstBg);
  } else if (asstStyle === 'card') {
    st.setProperty('--assistant-msg-bg', baseValues['card-bg']);
  } else if (asstStyle === 'tinted') {
    st.setProperty('--assistant-msg-bg', effBg2);
  } else {
    st.setProperty('--assistant-msg-bg', chatBg || baseValues['assistant-msg-bg']);
  }

  // 6. Alignment, density, typography & widths
  if (resolved.user_align === 'left' || resolved.user_align === 'right') {
    el.dataset.align = resolved.user_align;
  } else {
    el.dataset.align = opts.baseBundle?.user_align === 'left' ? 'left' : 'right';
  }

  if (resolved.density === 'compact' || resolved.density === 'comfortable') {
    el.dataset.density = resolved.density;
  } else {
    el.dataset.density = opts.baseBundle?.density === 'compact' ? 'compact' : 'comfortable';
  }

  const fs = resolved.font_size ?? opts.baseBundle?.font_size;
  if (typeof fs === 'number' && fs >= 13 && fs <= 18) {
    st.setProperty('--font-size', `${fs}px`);
  }

  const widthChoice = resolved.conversation_width ?? opts.baseBundle?.message_width;
  const msgW = widthChoice === 'narrow' ? '640px' : widthChoice === 'wide' ? '1000px' : '768px';
  st.setProperty('--msg-w', msgW);

  const sw = resolved.sidebar_width ?? opts.baseBundle?.sidebar_width;
  if (typeof sw === 'number' && sw >= 220 && sw <= 420) {
    st.setProperty('--sidebar-w', `${sw}px`);
    if (opts.hasExplicitSidebarWidth) {
      st.setProperty('--sidebar-user-w', `${sw}px`);
    } else if (!root && typeof localStorage !== 'undefined') {
      try {
        const dragged = localStorage.getItem('sem.sidebar.w');
        if (dragged) st.setProperty('--sidebar-user-w', dragged);
        else st.removeProperty('--sidebar-user-w');
      } catch {
        st.removeProperty('--sidebar-user-w');
      }
    }
  }

  // 7. Reduced motion
  el.dataset.reducedMotion =
    resolved.reduced_motion === 'on' || resolved.reduced_motion === 'off' ? resolved.reduced_motion : 'system';

  // 8. Chat background preset or custom image + scrim
  const rawImg = resolved.chat_bg_image || '';
  if (rawImg.startsWith('preset:')) {
    const preset = bgPresetStyle(rawImg.slice(7), variant);
    if (preset) {
      el.dataset.chatBg = 'preset';
      st.setProperty('--chat-bg-image', preset.image);
      st.setProperty('--chat-bg-size', preset.size);
      st.setProperty('--chat-bg-preset-color', chatBg || preset.color);
      st.setProperty('--chat-bg-scrim', '0');
    } else {
      el.dataset.chatBg = 'none';
      st.removeProperty('--chat-bg-image');
      st.removeProperty('--chat-bg-size');
      st.removeProperty('--chat-bg-preset-color');
      st.removeProperty('--chat-bg-scrim');
    }
  } else if (rawImg) {
    const safeUrl = sanitizeBgUrl(rawImg);
    if (safeUrl) {
      const scrim = Math.max(0.55, Math.min(0.95, Number(resolved.chat_bg_scrim ?? 0.78)));
      el.dataset.chatBg = 'image';
      st.setProperty('--chat-bg-image', `url("${safeUrl}")`);
      st.setProperty('--chat-bg-scrim', String(scrim));
      st.removeProperty('--chat-bg-size');
      st.removeProperty('--chat-bg-preset-color');
    } else {
      el.dataset.chatBg = 'none';
      st.removeProperty('--chat-bg-image');
      st.removeProperty('--chat-bg-size');
      st.removeProperty('--chat-bg-preset-color');
      st.removeProperty('--chat-bg-scrim');
    }
  } else {
    el.dataset.chatBg = 'none';
    st.removeProperty('--chat-bg-image');
    st.removeProperty('--chat-bg-size');
    st.removeProperty('--chat-bg-preset-color');
    st.removeProperty('--chat-bg-scrim');
  }
}
