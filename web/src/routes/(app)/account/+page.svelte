<script lang="ts">
  import { goto } from '$app/navigation';
  import { onDestroy, onMount, untrack } from 'svelte';
  import { get, post, patch, del, upload, setCsrf, ApiError } from '$lib/api';
  import { app, loadMe } from '$lib/session.svelte';
  import { toast } from '$lib/toast.svelte';
  import Modal from '$lib/components/Modal.svelte';
  import Icon from '$lib/components/Icon.svelte';
  import { PRESETS, THEME_LABELS, resolve as resolveTheme } from '$lib/theme/theme';
  import {
    BG_PRESETS,
    CURATED_ACCENTS,
    CURATED_BG_TONES,
    CURATED_BUBBLE_TONES,
    bgPresetStyle,
    clearPersonalisationPreview,
    contrastCheckUserOverrides,
    previewPersonalisation,
    safeForegroundFor,
    type ResolvedPersonalisation,
    type Variant
  } from '$lib/theme/personalise';
  import { loadCatalog, catalog } from '$lib/chat/store.svelte';
  import { gate } from '$lib/work2/gate.svelte';
  import { models as fetchWorkModels } from '$lib/work2/client';
  import type { ModelRec } from '$lib/work2/types';
  import { SPOTLIGHT_SHORTCUTS } from '$lib/palette.svelte';

  const me = $derived(app.me);
  const policies = $derived<Record<string, any>>(me?.ui?.personalisation?.policies ?? {});
  const resolved = $derived<Record<string, any>>(me?.ui?.personalisation?.resolved ?? {});
  const workEnabled = $derived(!!me?.ui?.modes?.work?.enabled && gate.enabled);

  type SectionTab = 'all' | 'appearance' | 'workspace' | 'notifications' | 'security';
  let activeTab = $state<SectionTab>('all');

  // ---- Profile & Appearance state ----------------------------------------------------------------------------------
  let name = $state(untrack(() => app.me?.user?.display_name ?? ''));
  let theme = $state<string>(untrack(() => app.me?.user?.prefs?.theme ?? ''));
  let accentColor = $state<string>(untrack(() => app.me?.user?.prefs?.accent_color ?? ''));
  let userBubbleColor = $state<string>(untrack(() => app.me?.user?.prefs?.user_bubble_color ?? ''));
  let userAlign = $state<string>(untrack(() => app.me?.user?.prefs?.user_align ?? ''));
  let assistantAppearance = $state<string>(untrack(() => app.me?.user?.prefs?.assistant_appearance ?? 'flat'));
  let assistantBgColor = $state<string>(untrack(() => app.me?.user?.prefs?.assistant_bg_color ?? ''));
  let chatBgColor = $state<string>(untrack(() => app.me?.user?.prefs?.chat_bg_color ?? ''));
  let sidebarBgColor = $state<string>(untrack(() => app.me?.user?.prefs?.sidebar_bg_color ?? ''));
  let chatBgImage = $state<string>(untrack(() => app.me?.user?.prefs?.chat_bg_image ?? ''));
  let chatBgScrim = $state<number>(untrack(() => app.me?.user?.prefs?.chat_bg_scrim ?? 0.78));
  let density = $state<string>(untrack(() => app.me?.user?.prefs?.density ?? ''));
  let fontSize = $state<number>(untrack(() => app.me?.user?.prefs?.font_size ?? app.me?.ui?.personalisation?.resolved?.font_size ?? 14));
  let fontSizeCustom = $state<boolean>(untrack(() => app.me?.user?.prefs?.font_size != null));
  let conversationWidth = $state<string>(untrack(() => app.me?.user?.prefs?.conversation_width ?? ''));
  let sidebarWidth = $state<number>(untrack(() => app.me?.user?.prefs?.sidebar_width ?? app.me?.ui?.personalisation?.resolved?.sidebar_width ?? 260));
  let sidebarWidthCustom = $state<boolean>(untrack(() => app.me?.user?.prefs?.sidebar_width != null));
  let reducedMotion = $state<string>(untrack(() => app.me?.user?.prefs?.reduced_motion ?? 'system'));

  let bgUploading = $state(false);
  let appearanceBusy = $state(false);
  let appearanceErr = $state('');

  // ---- Workspace & Defaults state ----------------------------------------------------------------------------------
  let landingMode = $state<string>(untrack(() => app.me?.user?.prefs?.landing_mode ?? ''));
  let defaultModelChat = $state<string>(untrack(() => app.me?.user?.prefs?.default_model_chat ?? ''));
  let defaultModelWork = $state<string>(untrack(() => app.me?.user?.prefs?.default_model_work ?? ''));
  let defaultReasoning = $state<string>(untrack(() => app.me?.user?.prefs?.default_reasoning ?? ''));
  let defaultPermissionMode = $state<string>(untrack(() => app.me?.user?.prefs?.default_permission_mode ?? 'ask'));
  let defaultResearchDepth = $state<string>(untrack(() => app.me?.user?.prefs?.default_research_depth ?? 'standard'));
  let defaultDisabledTools = $state<string[]>(untrack(() => [...(app.me?.user?.prefs?.default_disabled_tools ?? [])]));
  let subagentModels = $state<Record<string, string>>(untrack(() => ({ ...(app.me?.user?.prefs?.default_subagent_models ?? {}) })));
  let showSubagentRouting = $state(false);
  let workspaceBusy = $state(false);
  let workspaceErr = $state('');

  let chatModels = $state<any[]>([]);
  let workModels = $state<ModelRec[]>([]);

  // ---- Notifications & Shortcuts state -----------------------------------------------------------------------------
  const DEFAULT_NOTIF = { work_complete: true, approvals: true, errors: true, sound: false, desktop: false };
  const DEFAULT_SHORTCUTS: Record<string, string> = {
    spotlight: 'Ctrl+Space',
    new_chat: 'Ctrl+Shift+O',
    new_work: 'Ctrl+Shift+W',
    toggle_sidebar: 'Ctrl+Shift+S',
    toggle_panel: 'Ctrl+Shift+P',
    mode_switch: 'Ctrl+M'
  };
  const SHORTCUT_RX =
    /^(?:Ctrl|Alt|Meta)(?:\+(?:Shift|Alt))?\+(?:Space|Enter|Tab|Slash|Period|Comma|Backslash|[A-Z0-9]|F(?:[1-9]|1[0-2])|[/\\.,])$/;

  let notifications = $state<Record<string, boolean>>(untrack(() => ({
    ...DEFAULT_NOTIF,
    ...(app.me?.ui?.personalisation?.resolved?.notifications ?? {}),
    ...(app.me?.user?.prefs?.notifications ?? {})
  })));
  let spotlightShortcut = $state<string>(untrack(() => app.me?.user?.prefs?.spotlight_shortcut ?? 'Ctrl+Space'));
  let shortcuts = $state<Record<string, string>>(untrack(() => ({
    ...DEFAULT_SHORTCUTS,
    ...(app.me?.ui?.personalisation?.resolved?.shortcuts ?? {}),
    ...(app.me?.user?.prefs?.shortcuts ?? {})
  })));
  let notifBusy = $state(false);
  let notifErr = $state('');

  // ---- Security & Data state ---------------------------------------------------------------------------------------
  let cur = $state(''), nw = $state(''), pwErr = $state('');
  let mfa = $state<{ secret: string; uri: string } | null>(null), code = $state(''), mfaErr = $state(''), mfaOff = $state(''), mfaOffOpen = $state(false);
  let sessions = $state<any[]>([]), sessErr = $state('');
  let delOpen = $state(false), delPw = $state(''), delErr = $state('');
  let resetAllOpen = $state(false), resetBusy = $state(false);

  const m = (e: unknown) => (e instanceof ApiError ? e.message : 'Something unexpected happened.');

  function syncAppearanceFromMe() {
    const p = app.me?.user?.prefs ?? {};
    const r = app.me?.ui?.personalisation?.resolved ?? {};
    name = app.me?.user?.display_name ?? '';
    theme = p.theme ?? '';
    accentColor = p.accent_color ?? '';
    userBubbleColor = p.user_bubble_color ?? '';
    userAlign = p.user_align ?? '';
    assistantAppearance = p.assistant_appearance ?? r.assistant_appearance ?? 'flat';
    assistantBgColor = p.assistant_bg_color ?? '';
    chatBgColor = p.chat_bg_color ?? '';
    sidebarBgColor = p.sidebar_bg_color ?? '';
    chatBgImage = p.chat_bg_image ?? '';
    chatBgScrim = p.chat_bg_scrim ?? r.chat_bg_scrim ?? 0.78;
    density = p.density ?? '';
    fontSize = p.font_size ?? r.font_size ?? 14;
    fontSizeCustom = p.font_size != null;
    conversationWidth = p.conversation_width ?? '';
    sidebarWidth = p.sidebar_width ?? r.sidebar_width ?? 260;
    sidebarWidthCustom = p.sidebar_width != null;
    reducedMotion = p.reduced_motion ?? 'system';
  }

  function syncWorkspaceFromMe() {
    const p = app.me?.user?.prefs ?? {};
    const r = app.me?.ui?.personalisation?.resolved ?? {};
    landingMode = p.landing_mode ?? '';
    defaultModelChat = p.default_model_chat ?? '';
    defaultModelWork = p.default_model_work ?? '';
    defaultReasoning = p.default_reasoning ?? '';
    defaultPermissionMode = p.default_permission_mode ?? r.default_permission_mode ?? 'ask';
    defaultResearchDepth = p.default_research_depth ?? r.default_research_depth ?? 'standard';
    defaultDisabledTools = [...(p.default_disabled_tools ?? [])];
    subagentModels = { ...(p.default_subagent_models ?? {}) };
  }

  function syncNotifFromMe() {
    const p = app.me?.user?.prefs ?? {};
    const r = app.me?.ui?.personalisation?.resolved ?? {};
    notifications = { ...DEFAULT_NOTIF, ...(r.notifications ?? {}), ...(p.notifications ?? {}) };
    spotlightShortcut = p.spotlight_shortcut ?? r.shortcuts?.spotlight ?? 'Ctrl+Space';
    shortcuts = { ...DEFAULT_SHORTCUTS, ...(r.shortcuts ?? {}), ...(p.shortcuts ?? {}) };
  }

  function syncFromMe() {
    syncAppearanceFromMe();
    syncWorkspaceFromMe();
    syncNotifFromMe();
  }

  // ---- Derived theme / contrast / validation helpers ---------------------------------------------------------------
  const previewThemeInfo = $derived.by(() => {
    const bundle = me?.ui?.theme ?? {};
    const choice = theme || bundle.default || 'light';
    const personal = !!theme;
    return resolveTheme(choice, bundle, personal);
  });

  const activeVariant = $derived<Variant>(previewThemeInfo.variant);

  const contrastStatus = $derived.by(() => {
    const bundle = me?.ui?.theme ?? {};
    const choice = theme || bundle.default || 'light';
    const baseVals = previewThemeInfo.values;
    let fallbackVals = undefined;
    if (choice === 'system' || (choice === 'custom' && bundle.follow_system)) {
      fallbackVals = activeVariant === 'light'
        ? (choice === 'custom' ? { ...PRESETS.dark.values, ...(bundle.custom?.dark ?? {}) } : PRESETS.dark.values)
        : (choice === 'custom' ? { ...PRESETS.light.values, ...(bundle.custom?.light ?? {}) } : PRESETS.light.values);
    }
    return contrastCheckUserOverrides(
      {
        accent_color: accentColor || null,
        user_bubble_color: userBubbleColor || null,
        assistant_bg_color: assistantBgColor || null,
        chat_bg_color: chatBgColor || null,
        sidebar_bg_color: sidebarBgColor || null
      },
      choice === 'system' ? 'system' : activeVariant,
      baseVals,
      fallbackVals
    );
  });

  const appearanceDirty = $derived.by(() => {
    const p = me?.user?.prefs ?? {};
    return (
      name.trim() !== (me?.user?.display_name ?? '').trim() ||
      theme !== (p.theme ?? '') ||
      accentColor !== (p.accent_color ?? '') ||
      userBubbleColor !== (p.user_bubble_color ?? '') ||
      userAlign !== (p.user_align ?? '') ||
      assistantAppearance !== (p.assistant_appearance ?? 'flat') ||
      assistantBgColor !== (p.assistant_bg_color ?? '') ||
      chatBgColor !== (p.chat_bg_color ?? '') ||
      sidebarBgColor !== (p.sidebar_bg_color ?? '') ||
      chatBgImage !== (p.chat_bg_image ?? '') ||
      Math.abs(chatBgScrim - (p.chat_bg_scrim ?? 0.78)) > 0.001 ||
      density !== (p.density ?? '') ||
      (fontSizeCustom ? fontSize : null) !== (p.font_size ?? null) ||
      conversationWidth !== (p.conversation_width ?? '') ||
      (sidebarWidthCustom ? sidebarWidth : null) !== (p.sidebar_width ?? null) ||
      reducedMotion !== (p.reduced_motion ?? 'system')
    );
  });

  function pushLivePreview() {
    const partial: ResolvedPersonalisation = {};
    if (policies.theme) partial.theme = theme || null;
    if (policies.accent) {
      partial.accent_color = accentColor || null;
      partial.user_bubble_color = userBubbleColor || null;
      partial.user_align = (userAlign === 'left' || userAlign === 'right') ? userAlign : null;
      partial.assistant_appearance = (assistantAppearance as any) || 'flat';
      partial.assistant_bg_color = assistantBgColor || null;
    }
    if (policies.background) {
      partial.chat_bg_color = chatBgColor || null;
      partial.sidebar_bg_color = sidebarBgColor || null;
    }
    if (policies.background_image) {
      partial.chat_bg_image = chatBgImage || '';
      partial.chat_bg_scrim = chatBgScrim;
    }
    if (policies.typography) {
      partial.density = (density === 'compact' || density === 'comfortable') ? density : null;
      partial.font_size = fontSizeCustom ? fontSize : null;
      partial.conversation_width = (conversationWidth === 'narrow' || conversationWidth === 'normal' || conversationWidth === 'wide')
        ? conversationWidth
        : null;
    }
    partial.sidebar_width = sidebarWidthCustom ? sidebarWidth : null;
    partial.reduced_motion = (reducedMotion as any) || 'system';
    previewPersonalisation(partial);
  }

  function discardPreview() {
    clearPersonalisationPreview();
    syncFromMe();
    appearanceErr = '';
  }

  onDestroy(() => {
    clearPersonalisationPreview();
  });

  // ---- Shortcut validation -----------------------------------------------------------------------------------------
  const SHORTCUT_ITEMS: { key: string; label: string }[] = [
    { key: 'new_chat', label: 'New Chat conversation' },
    { key: 'new_work', label: 'New Work conversation' },
    { key: 'toggle_sidebar', label: 'Toggle sidebar' },
    { key: 'toggle_panel', label: 'Toggle right panel' },
    { key: 'mode_switch', label: 'Switch Chat / Work mode' }
  ];

  const shortcutIssues = $derived.by(() => {
    const issues: Record<string, string> = {};
    const effective: Record<string, string> = {
      spotlight: spotlightShortcut,
      new_chat: shortcuts.new_chat || DEFAULT_SHORTCUTS.new_chat,
      new_work: shortcuts.new_work || DEFAULT_SHORTCUTS.new_work,
      toggle_sidebar: shortcuts.toggle_sidebar || DEFAULT_SHORTCUTS.toggle_sidebar,
      toggle_panel: shortcuts.toggle_panel || DEFAULT_SHORTCUTS.toggle_panel,
      mode_switch: shortcuts.mode_switch || DEFAULT_SHORTCUTS.mode_switch
    };
    const seen = new Map<string, string>();
    for (const [k, combo] of Object.entries(effective)) {
      if (!SHORTCUT_RX.test(combo)) {
        issues[k] = 'Use Ctrl/Alt/Meta + optional Shift/Alt + key (e.g. Ctrl+Shift+Y).';
        continue;
      }
      const norm = combo.toLowerCase();
      if (seen.has(norm)) {
        const other = seen.get(norm)!;
        issues[k] = `Duplicates ${other.replace('_', ' ')}.`;
        if (!issues[other]) issues[other] = `Duplicates ${k.replace('_', ' ')}.`;
      } else {
        seen.set(norm, k);
      }
    }
    return issues;
  });

  function captureShortcut(action: string, e: KeyboardEvent) {
    if (['Control', 'Shift', 'Alt', 'Meta'].includes(e.key)) return;
    if (e.key === 'Escape' || e.key === 'Tab') return;
    if (!e.ctrlKey && !e.altKey && !e.metaKey) return;
    e.preventDefault();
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
    if (SHORTCUT_RX.test(combo)) {
      shortcuts = { ...shortcuts, [action]: combo };
    }
  }

  // ---- Save & Reset handlers ---------------------------------------------------------------------------------------
  async function saveAppearance(e: Event) {
    e.preventDefault();
    appearanceErr = '';
    if (!contrastStatus.ok) {
      appearanceErr = contrastStatus.errors[0].message;
      return;
    }
    appearanceBusy = true;
    try {
      const payload: Record<string, any> = {
        display_name: name.trim(),
        sidebar_width: sidebarWidthCustom ? sidebarWidth : null,
        reduced_motion: reducedMotion || null
      };
      if (policies.theme) payload.theme = theme || null;
      if (policies.accent) {
        payload.accent_color = accentColor || null;
        payload.user_bubble_color = userBubbleColor || null;
        payload.user_align = userAlign || null;
        payload.assistant_appearance = assistantAppearance || null;
        payload.assistant_bg_color = assistantBgColor || null;
      }
      if (policies.background) {
        payload.chat_bg_color = chatBgColor || null;
        payload.sidebar_bg_color = sidebarBgColor || null;
      }
      if (policies.background_image) {
        payload.chat_bg_image = chatBgImage || null;
        if (chatBgImage && !chatBgImage.startsWith('preset:')) {
          payload.chat_bg_scrim = chatBgScrim;
        } else if (!chatBgImage) {
          payload.chat_bg_scrim = null;
        }
      }
      if (policies.typography) {
        payload.density = density || null;
        payload.font_size = fontSizeCustom ? fontSize : null;
        payload.conversation_width = conversationWidth || null;
      }
      await patch('/api/me', payload);
      try {
        if (sidebarWidthCustom) localStorage.setItem('sem.sidebar.w', `${sidebarWidth}px`);
        else localStorage.removeItem('sem.sidebar.w');
      } catch { /* ignore */ }
      clearPersonalisationPreview();
      await loadMe();
      syncAppearanceFromMe();
      toast('Appearance saved.');
    } catch (x) {
      appearanceErr = m(x);
    } finally {
      appearanceBusy = false;
    }
  }

  async function resetSection(keys: string[], label: string) {
    try {
      clearPersonalisationPreview();
      await post('/api/me/prefs/reset', { keys });
      if (keys.includes('sidebar_width')) {
        try { localStorage.removeItem('sem.sidebar.w'); } catch { /* ignore */ }
      }
      await loadMe();
      syncFromMe();
      toast(`${label} reset to defaults.`);
    } catch (x) {
      toast(m(x), 'bad');
    }
  }

  async function resetAllPersonalisations() {
    resetBusy = true;
    try {
      clearPersonalisationPreview();
      await post('/api/me/prefs/reset', {});
      try { localStorage.removeItem('sem.sidebar.w'); } catch { /* ignore */ }
      await loadMe();
      syncFromMe();
      resetAllOpen = false;
      toast('All personalisations reset to defaults.');
    } catch (x) {
      toast(m(x), 'bad');
    } finally {
      resetBusy = false;
    }
  }

  async function handleBgUpload(e: Event) {
    const input = e.currentTarget as HTMLInputElement;
    const file = input.files?.[0];
    input.value = '';
    if (!file) return;
    appearanceErr = '';
    if (file.size > 2 * 1024 * 1024) {
      appearanceErr = 'Background images are limited to 2 MB.';
      return;
    }
    bgUploading = true;
    try {
      const res = await upload<{ id: string; url: string }>('/api/me/backgrounds', file);
      chatBgImage = res.url;
      pushLivePreview();
      toast('Background uploaded. Save appearance to keep it.');
    } catch (x) {
      appearanceErr = m(x);
    } finally {
      bgUploading = false;
    }
  }

  async function saveWorkspace(e: Event) {
    e.preventDefault();
    workspaceErr = '';
    workspaceBusy = true;
    try {
      const payload: Record<string, any> = {};
      if (policies.landing_mode) payload.landing_mode = landingMode || null;
      if (policies.model_defaults) {
        payload.default_model_chat = defaultModelChat || null;
        if (workEnabled) {
          payload.default_model_work = defaultModelWork || null;
          const cleanSub: Record<string, string | null> = {};
          for (const role of ['subagent', 'research', 'coding', 'review']) {
            cleanSub[role] = subagentModels[role] || null;
          }
          payload.default_subagent_models = cleanSub;
        }
      }
      if (policies.work_defaults && workEnabled) {
        payload.default_reasoning = defaultReasoning || null;
        payload.default_permission_mode = defaultPermissionMode || null;
        payload.default_research_depth = defaultResearchDepth || null;
        payload.default_disabled_tools = defaultDisabledTools;
      }
      await patch('/api/me', payload);
      await loadMe();
      syncWorkspaceFromMe();
      toast('Workspace defaults saved.');
    } catch (x) {
      workspaceErr = m(x);
    } finally {
      workspaceBusy = false;
    }
  }

  async function saveNotificationsAndShortcuts(e: Event) {
    e.preventDefault();
    notifErr = '';
    const firstIssue = Object.values(shortcutIssues)[0];
    if (firstIssue) {
      notifErr = firstIssue;
      return;
    }
    notifBusy = true;
    try {
      await patch('/api/me', {
        notifications,
        spotlight_shortcut: spotlightShortcut,
        shortcuts: {
          spotlight: spotlightShortcut,
          new_chat: shortcuts.new_chat || DEFAULT_SHORTCUTS.new_chat,
          new_work: shortcuts.new_work || DEFAULT_SHORTCUTS.new_work,
          toggle_sidebar: shortcuts.toggle_sidebar || DEFAULT_SHORTCUTS.toggle_sidebar,
          toggle_panel: shortcuts.toggle_panel || DEFAULT_SHORTCUTS.toggle_panel,
          mode_switch: shortcuts.mode_switch || DEFAULT_SHORTCUTS.mode_switch
        }
      });
      await loadMe();
      syncNotifFromMe();
      toast('Notifications and shortcuts saved.');
    } catch (x) {
      notifErr = m(x);
    } finally {
      notifBusy = false;
    }
  }

  async function requestDesktopNotificationPermission() {
    if (typeof Notification === 'undefined') {
      toast('Browser notifications are not supported on this device.', 'bad');
      return;
    }
    const perm = await Notification.requestPermission();
    if (perm === 'granted') toast('Desktop notifications allowed.');
    else toast('Desktop notifications were blocked by the browser.', 'bad');
  }

  // ---- Security & Data handlers (preserved intact) -----------------------------------------------------------------
  async function loadSessions() { try { sessions = await get('/api/auth/sessions'); } catch (e) { sessErr = m(e); } }
  onMount(loadSessions);

  let ssoInfo = $state<any>({ linked: [], available: [], has_password: true });
  async function loadSso() { try { ssoInfo = await get('/api/sso/identities'); } catch { /* optional */ } }
  onMount(loadSso);
  async function unlink(id: number) { try { await del(`/api/sso/identities/${id}`); toast('Disconnected.'); loadSso(); } catch (e) { toast(e instanceof ApiError ? e.message : 'Could not disconnect.', 'bad'); } }
  async function changePw(e: Event) { e.preventDefault(); pwErr = ''; try { const r = await post('/api/auth/password', { current: cur, new: nw }); setCsrf(r.csrf); await loadMe(); cur = nw = ''; toast('Password changed. Other sessions were signed out.'); loadSessions(); } catch (x) { pwErr = m(x); } }

  let mfaState = $state<{ enabled: boolean; policy: string; required: boolean; recovery_codes_left: number } | null>(null);
  let codes = $state<string[] | null>(null), regenOpen = $state(false), regenPw = $state(''), regenErr = $state('');
  async function loadMfa() { try { mfaState = await get('/api/auth/mfa'); } catch { /* shown from me.user.mfa */ } }
  onMount(loadMfa);
  const POLICY: Record<string, string> = {
    off: 'Your organisation does not offer two-step sign-in.', optional: 'Optional: you can turn it on or off.',
    admins: 'Required for accounts with administration access.', roles: 'Required for some roles.', everyone: 'Required for every account.'
  };
  async function regen() {
    regenErr = '';
    try { codes = (await post('/api/auth/mfa/recovery-codes', { password: regenPw })).recovery_codes; regenOpen = false; regenPw = ''; loadMfa(); }
    catch (x) { regenErr = m(x); }
  }
  function saveCodes() {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([`Recovery codes for ${me.user.email}\nEach code works once.\n\n${codes!.join('\n')}\n`], { type: 'text/plain' }));
    a.download = 'recovery-codes.txt'; a.click(); URL.revokeObjectURL(a.href);
  }
  let access = $state<{ policy: string; events: any[] } | null>(null), exporting = $state(false);
  onMount(async () => {
    try { access = await get('/api/me/content-access'); } catch { /* shown as unavailable */ }
    if (policies.model_defaults) {
      void loadCatalog('text').then((c) => { chatModels = c?.models ?? []; });
      if (workEnabled) {
        void fetchWorkModels().then((ms) => { workModels = ms.filter((x) => x.work_ready); }).catch(() => { workModels = []; });
      }
    }
    const hash = typeof location !== 'undefined' ? location.hash : '';
    if (hash === '#workspace') activeTab = 'workspace';
    else if (hash === '#notifications' || hash === '#shortcuts') activeTab = 'notifications';
    else if (hash === '#security' || hash === '#mfa') activeTab = 'security';
    else if (hash === '#appearance') activeTab = 'appearance';
  });

  async function exportData() {
    exporting = true;
    try {
      const data = await get('/api/me/export');
      const a = document.createElement('a');
      a.href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }));
      a.download = `my-data-${new Date().toISOString().slice(0, 10)}.json`; a.click(); URL.revokeObjectURL(a.href);
      toast(`Exported ${data.conversations.length} conversation${data.conversations.length === 1 ? '' : 's'}.`);
    } catch (x) { toast(m(x), 'bad'); } finally { exporting = false; }
  }
  async function beginMfa() { mfaErr = ''; try { mfa = await post('/api/auth/mfa/begin'); } catch (x) { mfaErr = m(x); } }
  async function confirmMfa(e: Event) { e.preventDefault(); mfaErr = ''; try { codes = (await post('/api/auth/mfa/confirm', { code })).recovery_codes; mfa = null; code = ''; await loadMe(); loadMfa(); toast('Multi-factor authentication is on.'); if (!app.me.mfa_enrolment_required) goto('/account'); } catch (x) { mfaErr = m(x); } }
  async function disableMfa() { try { await post('/api/auth/mfa/disable', { password: mfaOff }); mfaOffOpen = false; mfaOff = ''; codes = null; await loadMe(); loadMfa(); toast('Multi-factor authentication is off.'); } catch (x) { mfaErr = m(x); mfaOffOpen = false; } }
  async function revoke(id: string) { try { await del(`/api/auth/sessions/${id}`); loadSessions(); } catch (x) { toast(m(x), 'bad'); } }
  async function deleteMe() { delErr = ''; try { await api_del(); } catch (x) { delErr = m(x); } }
  async function api_del() { const { api } = await import('$lib/api'); await api('DELETE', '/api/me', { password: delPw }); setCsrf(''); app.me = null; goto('/login'); }

  // ---- Workspace choices filtered by server policy ceilings --------------------------------------------------------
  const MODE_OPTIONS = [
    { id: 'ask', label: 'Ask before acting', hint: 'Confirm edits, commands and network tools.' },
    { id: 'auto', label: 'Auto-approve safe tools', hint: 'Allow workspace edits automatically; confirm high-risk actions.' },
    { id: 'full', label: 'Full workspace autonomy', hint: 'Execute all enabled tools without per-step prompts.' }
  ];
  const allowedModes = $derived.by(() => {
    const maxMode = policies.max_mode || 'ask';
    if (maxMode === 'full') return MODE_OPTIONS;
    if (maxMode === 'auto') return MODE_OPTIONS.slice(0, 2);
    return MODE_OPTIONS.slice(0, 1);
  });

  const DEPTH_OPTIONS = [
    { id: 'quick', label: 'Quick' },
    { id: 'standard', label: 'Standard' },
    { id: 'deep', label: 'Deep' }
  ];
  const allowedDepths = $derived.by(() => {
    const maxDepth = policies.max_research_depth || 'standard';
    if (maxDepth === 'deep') return DEPTH_OPTIONS;
    if (maxDepth === 'standard') return DEPTH_OPTIONS.slice(0, 2);
    return DEPTH_OPTIONS.slice(0, 1);
  });

  const REASONING_OPTIONS = [
    { id: '', label: 'Organisation / model default' },
    { id: 'default', label: 'Model default' },
    { id: 'on', label: 'On' },
    { id: 'off', label: 'Off' },
    { id: 'low', label: 'Low' },
    { id: 'medium', label: 'Medium' },
    { id: 'high', label: 'High' },
    { id: 'xhigh', label: 'Extra high' },
    { id: 'max', label: 'Maximum' }
  ];

  const TOOL_OPTIONS = [
    { id: 'web_search', label: 'Web search' },
    { id: 'web_fetch', label: 'Web page fetch' },
    { id: 'browser', label: 'Interactive browser' },
    { id: 'files', label: 'Workspace files' },
    { id: 'terminal', label: 'Terminal commands' },
    { id: 'image_gen', label: 'Image generation' },
    { id: 'python', label: 'Python sandbox' }
  ];

  const SUBAGENT_ROLES = [
    { id: 'subagent', label: 'General subagent' },
    { id: 'research', label: 'Research specialist' },
    { id: 'coding', label: 'Coding specialist' },
    { id: 'review', label: 'Review specialist' }
  ];

  function toggleDisabledTool(id: string) {
    if (defaultDisabledTools.includes(id)) {
      defaultDisabledTools = defaultDisabledTools.filter((x) => x !== id);
    } else {
      defaultDisabledTools = [...defaultDisabledTools, id];
    }
  }

  // Mini preview styling helpers
  const previewPreset = $derived(chatBgImage.startsWith('preset:') ? bgPresetStyle(chatBgImage.slice(7), activeVariant) : null);
  const previewUserFg = $derived(userBubbleColor ? safeForegroundFor(userBubbleColor, previewThemeInfo.values.fg) : 'var(--user-msg-fg, var(--fg))');
  const usableWorkModels = $derived(workModels.length ? workModels : []);
  const usableChatModels = $derived(chatModels.length ? chatModels : (catalog('text')?.models ?? []));
</script>

<div class="pg">
  <header class="pg-head">
    <div>
      <h1>Account and personalisation</h1>
      <p class="small muted" style="margin:4px 0 0">
        Signed in as <span class="mono">{me.user.email}</span>.
        Roles: {me.roles.map((r: any) => r.label).join(', ')}{me.teams.length ? `. Teams: ${me.teams.map((t: any) => t.name).join(', ')}` : ''}.
      </p>
    </div>
    <button type="button" class="btn sm danger" onclick={() => (resetAllOpen = true)}>
      <Icon name="refresh" size={14} /> Reset all personalisations to defaults
    </button>
  </header>

  {#if me.mfa_enrolment_required}
    <div class="notice warn" role="alert">
      <div><strong>Multi-factor authentication is required.</strong> Set it up under Security below. Until you do, only this page is available.</div>
    </div>
  {/if}

  <nav class="tabs" aria-label="Account sections">
    {#each [
      ['all', 'All sections'],
      ['appearance', 'Appearance'],
      ['workspace', 'Workspace & Defaults'],
      ['notifications', 'Notifications & Shortcuts'],
      ['security', 'Security & Data']
    ] as [id, label] (id)}
      <button type="button" class:on={activeTab === id} onclick={() => (activeTab = id as SectionTab)}>{label}</button>
    {/each}
  </nav>

  {#if appearanceDirty}
    <div class="preview-bar" role="status">
      <span class="small"><strong>Live preview active</strong> — changes are applied across this window until you save or discard.</span>
      <div class="row" style="gap:8px">
        <button type="button" class="btn sm ghost" onclick={discardPreview} disabled={appearanceBusy}>Discard preview</button>
        <button type="button" class="btn sm primary" onclick={saveAppearance} disabled={appearanceBusy || !name.trim() || !contrastStatus.ok}>
          {appearanceBusy ? 'Saving…' : 'Save appearance'}
        </button>
      </div>
    </div>
  {/if}

  <!-- ======================== APPEARANCE ======================== -->
  {#if activeTab === 'all' || activeTab === 'appearance'}
    <section class="panel" id="appearance">
      <div class="panel-h">
        <h2 style="font-size:16px">Profile and appearance</h2>
        <button
          type="button"
          class="btn ghost sm"
          onclick={() => resetSection([
            'theme', 'accent_color', 'user_bubble_color', 'user_align', 'assistant_appearance', 'assistant_bg_color',
            'chat_bg_color', 'chat_bg_image', 'chat_bg_scrim', 'sidebar_bg_color', 'sidebar_width',
            'density', 'font_size', 'conversation_width', 'reduced_motion'
          ], 'Appearance')}
        >
          Reset appearance
        </button>
      </div>
      <form class="panel-b stack" onsubmit={saveAppearance}>
        {#if appearanceErr}<div class="notice bad" role="alert">{appearanceErr}</div>{/if}

        <div class="field" style="margin-bottom:0">
          <label for="dn">Display name</label>
          <input id="dn" class="input" bind:value={name} maxlength="120" style="max-width:380px" />
        </div>

        <hr style="margin:4px 0" />

        <!-- Theme -->
        <div class="subsec">
          <div class="subsec-h">
            <h3>Theme</h3>
            {#if !policies.theme}
              <span class="chip"><Icon name="lock" size={12} /> Managed by your organisation</span>
            {/if}
          </div>
          {#if policies.theme}
            <div class="seg-grid" role="radiogroup" aria-label="Theme">
              <button type="button" class="choice-pill" class:on={theme === ''} onclick={() => { theme = ''; pushLivePreview(); }}>
                Organisation default ({THEME_LABELS[me.ui.theme.default] ?? me.ui.theme.default})
              </button>
              {#each me.ui.theme.choices as c (c)}
                <button type="button" class="choice-pill" class:on={theme === c} onclick={() => { theme = c; pushLivePreview(); }}>
                  {THEME_LABELS[c] ?? c}
                </button>
              {/each}
              <button type="button" class="choice-pill" class:on={theme === 'system'} onclick={() => { theme = 'system'; pushLivePreview(); }}>
                Match device (System)
              </button>
            </div>
          {:else}
            <p class="hint">Active theme: <strong>{THEME_LABELS[resolved.theme] ?? resolved.theme}</strong>.</p>
          {/if}
        </div>

        <!-- Accent & Message Appearance -->
        <div class="subsec">
          <div class="subsec-h">
            <h3>Accent and message colours</h3>
            {#if !policies.accent}
              <span class="chip"><Icon name="lock" size={12} /> Managed by your organisation</span>
            {/if}
          </div>

          {#if policies.accent}
            <div class="grid-2">
              <div class="field">
                <div class="row" style="justify-content:space-between">
                  <span class="label">Accent colour</span>
                  {#if accentColor}<button type="button" class="linkish tiny" onclick={() => { accentColor = ''; pushLivePreview(); }}>Reset</button>{/if}
                </div>
                <div class="swatches">
                  {#each CURATED_ACCENTS as sw (sw.id)}
                    {@const hex = sw[activeVariant]}
                    <button
                      type="button"
                      class="swatch"
                      class:on={accentColor.toUpperCase() === hex.toUpperCase()}
                      style={`background:${hex}`}
                      title={`${sw.label} (${hex})`}
                      aria-label={`Accent ${sw.label}`}
                      onclick={() => { accentColor = hex; pushLivePreview(); }}
                    ></button>
                  {/each}
                  <label class="picker-wrap" title="Custom accent colour">
                    <input type="color" value={accentColor || previewThemeInfo.values.accent} oninput={(e) => { accentColor = e.currentTarget.value.toUpperCase(); pushLivePreview(); }} aria-label="Custom accent colour picker" />
                    <span class="tiny mono">{accentColor || 'Default'}</span>
                  </label>
                </div>
                {#if contrastStatus.byField.accent_color}
                  <span class="err">{contrastStatus.byField.accent_color}</span>
                {:else if accentColor}
                  <span class="hint tiny">Contrast verified against backgrounds and cards.</span>
                {/if}
              </div>

              <div class="field">
                <div class="row" style="justify-content:space-between">
                  <span class="label">Your message alignment</span>
                  {#if userAlign}<button type="button" class="linkish tiny" onclick={() => { userAlign = ''; pushLivePreview(); }}>Reset</button>{/if}
                </div>
                <div class="seg" role="radiogroup" aria-label="Your message alignment">
                  <button type="button" class:on={userAlign === '' ? (me.ui.theme.user_align !== 'left') : userAlign === 'right'} onclick={() => { userAlign = 'right'; pushLivePreview(); }}>Right</button>
                  <button type="button" class:on={userAlign === '' ? (me.ui.theme.user_align === 'left') : userAlign === 'left'} onclick={() => { userAlign = 'left'; pushLivePreview(); }}>Left</button>
                </div>
              </div>

              <div class="field">
                <div class="row" style="justify-content:space-between">
                  <span class="label">Your message bubble colour</span>
                  {#if userBubbleColor}<button type="button" class="linkish tiny" onclick={() => { userBubbleColor = ''; pushLivePreview(); }}>Reset</button>{/if}
                </div>
                <div class="swatches">
                  {#each CURATED_BUBBLE_TONES as sw (sw.id)}
                    {@const hex = sw[activeVariant]}
                    <button
                      type="button"
                      class="swatch"
                      class:on={userBubbleColor.toUpperCase() === hex.toUpperCase()}
                      style={`background:${hex}`}
                      title={`${sw.label} (${hex})`}
                      aria-label={`Your message bubble ${sw.label}`}
                      onclick={() => { userBubbleColor = hex; pushLivePreview(); }}
                    ></button>
                  {/each}
                  <label class="picker-wrap" title="Custom message bubble colour">
                    <input type="color" value={userBubbleColor || previewThemeInfo.values['user-msg-bg']} oninput={(e) => { userBubbleColor = e.currentTarget.value.toUpperCase(); pushLivePreview(); }} aria-label="Custom user bubble colour picker" />
                    <span class="tiny mono">{userBubbleColor || 'Default'}</span>
                  </label>
                </div>
                {#if contrastStatus.byField.user_bubble_color}
                  <span class="err">{contrastStatus.byField.user_bubble_color}</span>
                {/if}
              </div>

              <div class="field">
                <div class="row" style="justify-content:space-between">
                  <span class="label">Assistant message appearance</span>
                  {#if assistantBgColor || assistantAppearance !== 'flat'}
                    <button type="button" class="linkish tiny" onclick={() => { assistantAppearance = 'flat'; assistantBgColor = ''; pushLivePreview(); }}>Reset</button>
                  {/if}
                </div>
                <div class="seg" role="radiogroup" aria-label="Assistant message appearance">
                  <button type="button" class:on={assistantAppearance === 'flat'} onclick={() => { assistantAppearance = 'flat'; pushLivePreview(); }}>Flat prose</button>
                  <button type="button" class:on={assistantAppearance === 'card'} onclick={() => { assistantAppearance = 'card'; pushLivePreview(); }}>Subtle card</button>
                  <button type="button" class:on={assistantAppearance === 'tinted'} onclick={() => { assistantAppearance = 'tinted'; pushLivePreview(); }}>Tinted surface</button>
                </div>
                <div class="swatches" style="margin-top:6px">
                  <span class="tiny muted">Optional fill:</span>
                  {#each CURATED_BUBBLE_TONES as sw (sw.id)}
                    {@const hex = sw[activeVariant]}
                    <button
                      type="button"
                      class="swatch sm"
                      class:on={assistantBgColor.toUpperCase() === hex.toUpperCase()}
                      style={`background:${hex}`}
                      title={`${sw.label} (${hex})`}
                      aria-label={`Assistant surface ${sw.label}`}
                      onclick={() => { assistantBgColor = hex; if (assistantAppearance === 'flat') assistantAppearance = 'tinted'; pushLivePreview(); }}
                    ></button>
                  {/each}
                  <label class="picker-wrap" title="Custom assistant background colour">
                    <input type="color" value={assistantBgColor || previewThemeInfo.values['card-bg']} oninput={(e) => { assistantBgColor = e.currentTarget.value.toUpperCase(); if (assistantAppearance === 'flat') assistantAppearance = 'tinted'; pushLivePreview(); }} aria-label="Custom assistant surface colour picker" />
                    <span class="tiny mono">{assistantBgColor || 'Auto'}</span>
                  </label>
                </div>
                {#if contrastStatus.byField.assistant_bg_color}
                  <span class="err">{contrastStatus.byField.assistant_bg_color}</span>
                {/if}
              </div>
            </div>
          {:else}
            <p class="hint">Accent, message alignment and bubble colours are set by your organisation.</p>
          {/if}
        </div>

        <!-- Surface & Background Colours + Images -->
        <div class="subsec">
          <div class="subsec-h">
            <h3>Chat and sidebar backgrounds</h3>
            {#if !policies.background && !policies.background_image}
              <span class="chip"><Icon name="lock" size={12} /> Managed by your organisation</span>
            {/if}
          </div>

          {#if policies.background}
            <div class="grid-2">
              <div class="field">
                <div class="row" style="justify-content:space-between">
                  <span class="label">Chat background colour</span>
                  {#if chatBgColor}<button type="button" class="linkish tiny" onclick={() => { chatBgColor = ''; pushLivePreview(); }}>Reset</button>{/if}
                </div>
                <div class="swatches">
                  {#each CURATED_BG_TONES as sw (sw.id)}
                    {@const hex = sw[activeVariant]}
                    <button
                      type="button"
                      class="swatch"
                      class:on={chatBgColor.toUpperCase() === hex.toUpperCase()}
                      style={`background:${hex}`}
                      title={`${sw.label} (${hex})`}
                      aria-label={`Chat background ${sw.label}`}
                      onclick={() => { chatBgColor = hex; pushLivePreview(); }}
                    ></button>
                  {/each}
                  <label class="picker-wrap" title="Custom chat background colour">
                    <input type="color" value={chatBgColor || previewThemeInfo.values.bg} oninput={(e) => { chatBgColor = e.currentTarget.value.toUpperCase(); pushLivePreview(); }} aria-label="Custom chat background picker" />
                    <span class="tiny mono">{chatBgColor || 'Default'}</span>
                  </label>
                </div>
                {#if contrastStatus.byField.chat_bg_color}
                  <span class="err">{contrastStatus.byField.chat_bg_color}</span>
                {/if}
              </div>

              <div class="field">
                <div class="row" style="justify-content:space-between">
                  <span class="label">Sidebar background colour</span>
                  {#if sidebarBgColor}<button type="button" class="linkish tiny" onclick={() => { sidebarBgColor = ''; pushLivePreview(); }}>Reset</button>{/if}
                </div>
                <div class="swatches">
                  {#each CURATED_BG_TONES as sw (sw.id)}
                    {@const hex = sw[activeVariant]}
                    <button
                      type="button"
                      class="swatch"
                      class:on={sidebarBgColor.toUpperCase() === hex.toUpperCase()}
                      style={`background:${hex}`}
                      title={`${sw.label} (${hex})`}
                      aria-label={`Sidebar background ${sw.label}`}
                      onclick={() => { sidebarBgColor = hex; pushLivePreview(); }}
                    ></button>
                  {/each}
                  <label class="picker-wrap" title="Custom sidebar background colour">
                    <input type="color" value={sidebarBgColor || previewThemeInfo.values['sidebar-bg']} oninput={(e) => { sidebarBgColor = e.currentTarget.value.toUpperCase(); pushLivePreview(); }} aria-label="Custom sidebar background picker" />
                    <span class="tiny mono">{sidebarBgColor || 'Default'}</span>
                  </label>
                </div>
                {#if contrastStatus.byField.sidebar_bg_color}
                  <span class="err">{contrastStatus.byField.sidebar_bg_color}</span>
                {/if}
              </div>
            </div>
          {:else}
            <p class="hint">Chat and sidebar surface colours are managed by your organisation.</p>
          {/if}

          {#if policies.background_image}
            <div class="field" style="margin-top:8px">
              <div class="row" style="justify-content:space-between">
                <span class="label">Background pattern or custom image</span>
                {#if chatBgImage}
                  <button type="button" class="linkish tiny" onclick={() => { chatBgImage = ''; pushLivePreview(); }}>Remove background</button>
                {/if}
              </div>
              <div class="preset-grid">
                <button
                  type="button"
                  class="preset-card"
                  class:on={!chatBgImage}
                  onclick={() => { chatBgImage = ''; pushLivePreview(); }}
                >
                  <span class="preset-thumb" style={`background:${chatBgColor || previewThemeInfo.values.bg}`}></span>
                  <span class="tiny">None</span>
                </button>
                {#each BG_PRESETS as bp (bp.id)}
                  {@const st = bgPresetStyle(bp.id, activeVariant)}
                  {@const val = `preset:${bp.id}`}
                  <button
                    type="button"
                    class="preset-card"
                    class:on={chatBgImage === val}
                    onclick={() => { chatBgImage = val; pushLivePreview(); }}
                  >
                    <span
                      class="preset-thumb"
                      style={st ? `background-color:${st.color}; background-image:${st.image}; background-size:${st.size}` : ''}
                    ></span>
                    <span class="tiny">{bp.label}</span>
                  </button>
                {/each}
              </div>

              <div class="row" style="margin-top:10px; align-items:center">
                <label class="btn sm" class:disabled={bgUploading}>
                  <Icon name="upload" size={14} /> {bgUploading ? 'Uploading…' : 'Upload custom image'}
                  <input type="file" accept="image/png,image/webp,image/jpeg" class="sr-only" onchange={handleBgUpload} disabled={bgUploading} />
                </label>
                {#if chatBgImage && !chatBgImage.startsWith('preset:')}
                  <span class="chip ok">Custom image selected</span>
                  <button type="button" class="btn ghost sm danger" onclick={() => { chatBgImage = ''; pushLivePreview(); }}>
                    <Icon name="trash" size={14} /> Remove
                  </button>
                {:else}
                  <span class="hint tiny">PNG, WebP or JPEG, up to 2 MB. Stored privately to your account.</span>
                {/if}
              </div>

              {#if chatBgImage && !chatBgImage.startsWith('preset:')}
                <div class="field" style="margin-top:10px; max-width:340px">
                  <label for="bg-scrim">Readability overlay scrim: {Math.round(chatBgScrim * 100)}%</label>
                  <input id="bg-scrim" type="range" min="0.55" max="0.95" step="0.01" bind:value={chatBgScrim} oninput={pushLivePreview} />
                  <span class="hint tiny">Higher values keep text crisp over detailed photographs.</span>
                </div>
              {/if}
            </div>
          {:else}
            <p class="hint">Custom background patterns and uploaded images are disabled by your organisation.</p>
          {/if}
        </div>

        <!-- Mini Conversation Preview -->
        <div class="mini-preview" class:has-img={!!chatBgImage && !chatBgImage.startsWith('preset:')} class:has-preset={!!previewPreset}
          style={`--pv-bg:${chatBgColor || previewThemeInfo.values.bg}; --pv-fg:${previewThemeInfo.values.fg}; --pv-border:${previewThemeInfo.values.border}; --pv-accent:${accentColor || previewThemeInfo.values.accent}; --pv-user:${userBubbleColor || previewThemeInfo.values['user-msg-bg']}; --pv-user-fg:${previewUserFg};`}
        >
          {#if previewPreset}
            <div class="pv-layer" style={`background-color:${chatBgColor || previewPreset.color}; background-image:${previewPreset.image}; background-size:${previewPreset.size};`}></div>
          {:else if chatBgImage && !chatBgImage.startsWith('preset:')}
            <div class="pv-layer pv-photo" style={`background-image:url("${chatBgImage}"); opacity:${1 - chatBgScrim};`}></div>
          {/if}
          <div class="pv-content" class:left={(userAlign || me.ui.theme.user_align) === 'left'}>
            <div class="pv-user" style={`background:${userBubbleColor || 'var(--user-msg-bg)'}; color:${previewUserFg}`}>
              Can you summarise the latest rollout notes?
            </div>
            <div
              class="pv-asst"
              class:card={assistantAppearance === 'card'}
              class:tinted={assistantAppearance === 'tinted'}
              style={assistantBgColor ? `background:${assistantBgColor}` : ''}
            >
              <span>All checks passed across three regions. View the <span class="pv-link">deployment summary</span> for details.</span>
            </div>
          </div>
        </div>

        <!-- Typography, Layout & Motion -->
        <div class="subsec">
          <div class="subsec-h">
            <h3>Typography, layout and motion</h3>
            {#if !policies.typography}
              <span class="chip"><Icon name="lock" size={12} /> Typography managed by your organisation</span>
            {/if}
          </div>

          <div class="grid-2">
            {#if policies.typography}
              <div class="field">
                <label for="d">Density</label>
                <select id="d" class="input" bind:value={density} onchange={pushLivePreview}>
                  <option value="">Organisation default ({me.ui.theme.density})</option>
                  <option value="comfortable">Comfortable</option>
                  <option value="compact">Compact</option>
                </select>
              </div>

              <div class="field">
                <label for="cw">Conversation width</label>
                <select id="cw" class="input" bind:value={conversationWidth} onchange={pushLivePreview}>
                  <option value="">Organisation default ({me.ui.theme.message_width})</option>
                  <option value="narrow">Narrow (640px)</option>
                  <option value="normal">Normal (768px)</option>
                  <option value="wide">Wide (1000px)</option>
                </select>
              </div>

              <div class="field">
                <div class="row" style="justify-content:space-between">
                  <label for="fs">Font size: {fontSizeCustom ? `${fontSize}px` : `Default (${me.ui.theme.font_size}px)`}</label>
                  {#if fontSizeCustom}
                    <button type="button" class="linkish tiny" onclick={() => { fontSizeCustom = false; fontSize = me.ui.theme.font_size ?? 14; pushLivePreview(); }}>Reset</button>
                  {/if}
                </div>
                <input id="fs" type="range" min="13" max="18" step="1" bind:value={fontSize} oninput={() => { fontSizeCustom = true; pushLivePreview(); }} />
              </div>
            {:else}
              <div class="field">
                <span class="label">Typography &amp; density</span>
                <p class="hint" style="margin:0">{resolved.density}, {resolved.font_size}px, {resolved.conversation_width} width</p>
              </div>
            {/if}

            <div class="field">
              <div class="row" style="justify-content:space-between">
                <label for="sw">Sidebar width: {sidebarWidthCustom ? `${sidebarWidth}px` : `Default (${me.ui.theme.sidebar_width}px)`}</label>
                {#if sidebarWidthCustom}
                  <button type="button" class="linkish tiny" onclick={() => { sidebarWidthCustom = false; sidebarWidth = me.ui.theme.sidebar_width ?? 260; pushLivePreview(); }}>Reset</button>
                {/if}
              </div>
              <input id="sw" type="range" min="220" max="420" step="4" bind:value={sidebarWidth} oninput={() => { sidebarWidthCustom = true; pushLivePreview(); }} />
            </div>

            <div class="field">
              <label for="rm">Reduced motion</label>
              <select id="rm" class="input" bind:value={reducedMotion} onchange={pushLivePreview}>
                <option value="system">Match system setting</option>
                <option value="on">On (minimise animations)</option>
                <option value="off">Off (allow animations)</option>
              </select>
            </div>
          </div>
        </div>

        <div class="row">
          <button class="btn primary" disabled={appearanceBusy || !name.trim() || !contrastStatus.ok}>
            {appearanceBusy ? 'Saving…' : 'Save appearance'}
          </button>
          {#if !contrastStatus.ok}
            <span class="err">Fix the contrast warning above before saving.</span>
          {/if}
        </div>
      </form>
    </section>
  {/if}

  <!-- ======================== WORKSPACE & DEFAULTS ======================== -->
  {#if activeTab === 'all' || activeTab === 'workspace'}
    <section class="panel" id="workspace">
      <div class="panel-h">
        <h2 style="font-size:16px">Workspace and behaviour defaults</h2>
        <button
          type="button"
          class="btn ghost sm"
          onclick={() => resetSection([
            'landing_mode', 'default_model_chat', 'default_model_work', 'default_reasoning',
            'default_permission_mode', 'default_disabled_tools', 'default_research_depth', 'default_subagent_models'
          ], 'Workspace defaults')}
        >
          Reset defaults
        </button>
      </div>
      <form class="panel-b stack" onsubmit={saveWorkspace}>
        {#if workspaceErr}<div class="notice bad" role="alert">{workspaceErr}</div>{/if}

        <!-- Landing mode -->
        <div class="subsec">
          <div class="subsec-h">
            <h3>Start page</h3>
            {#if !policies.landing_mode}<span class="chip"><Icon name="lock" size={12} /> Managed by your organisation</span>{/if}
          </div>
          {#if policies.landing_mode}
            <div class="field" style="max-width:340px; margin-bottom:0">
              <label for="lm">Landing mode after sign-in</label>
              <select id="lm" class="input" bind:value={landingMode}>
                <option value="">Organisation default ({me.ui.home === 'work' ? 'Work' : 'Chat'})</option>
                <option value="chat">Chat</option>
                {#if workEnabled}<option value="work">Work</option>{/if}
              </select>
            </div>
          {:else}
            <p class="hint" style="margin:0">Landing mode is set to <strong>{me.ui.home === 'work' ? 'Work' : 'Chat'}</strong> by your organisation.</p>
          {/if}
        </div>

        <!-- Default models -->
        <div class="subsec">
          <div class="subsec-h">
            <h3>Default models</h3>
            {#if !policies.model_defaults}<span class="chip"><Icon name="lock" size={12} /> Managed by your organisation</span>{/if}
          </div>
          {#if policies.model_defaults}
            <div class="grid-2">
              <div class="field">
                <label for="dmc">Default Chat model</label>
                <select id="dmc" class="input" bind:value={defaultModelChat}>
                  <option value="">Organisation default</option>
                  {#each usableChatModels as cm (cm.id)}
                    <option value={cm.id}>{cm.alias || cm.name || cm.id}</option>
                  {/each}
                </select>
              </div>
              {#if workEnabled}
                <div class="field">
                  <label for="dmw">Default Work model</label>
                  <select id="dmw" class="input" bind:value={defaultModelWork}>
                    <option value="">Organisation default</option>
                    {#each usableWorkModels as wm (wm.id)}
                      <option value={wm.id}>{wm.label || wm.id}</option>
                    {/each}
                  </select>
                </div>
              {/if}
            </div>

            {#if workEnabled}
              <div style="margin-top:4px">
                <button type="button" class="btn ghost sm" aria-expanded={showSubagentRouting} onclick={() => (showSubagentRouting = !showSubagentRouting)}>
                  <Icon name={showSubagentRouting ? 'chevdown' : 'chevron'} size={14} /> Advanced subagent role routing
                </button>
                {#if showSubagentRouting}
                  <div class="grid-2" style="margin-top:10px">
                    {#each SUBAGENT_ROLES as sr (sr.id)}
                      <div class="field">
                        <label for={`sub-${sr.id}`}>{sr.label}</label>
                        <select
                          id={`sub-${sr.id}`}
                          class="input"
                          value={subagentModels[sr.id] ?? ''}
                          onchange={(e) => { subagentModels = { ...subagentModels, [sr.id]: e.currentTarget.value }; }}
                        >
                          <option value="">Inherit Work default</option>
                          {#each usableWorkModels as wm (wm.id)}
                            <option value={wm.id}>{wm.label || wm.id}</option>
                          {/each}
                        </select>
                      </div>
                    {/each}
                  </div>
                {/if}
              </div>
            {/if}
          {:else}
            <p class="hint" style="margin:0">Personal default models are managed by your organisation.</p>
          {/if}
        </div>

        <!-- Work Behaviour Defaults -->
        {#if workEnabled}
          <div class="subsec">
            <div class="subsec-h">
              <h3>Work defaults</h3>
              {#if !policies.work_defaults}<span class="chip"><Icon name="lock" size={12} /> Managed by your organisation</span>{/if}
            </div>
            {#if policies.work_defaults}
              <div class="grid-2">
                <div class="field">
                  <label for="dreason">Default reasoning effort</label>
                  <select id="dreason" class="input" bind:value={defaultReasoning}>
                    {#each REASONING_OPTIONS as ro (ro.id)}
                      <option value={ro.id}>{ro.label}</option>
                    {/each}
                  </select>
                </div>

                <div class="field">
                  <label for="dmode">Default permission mode</label>
                  <select id="dmode" class="input" bind:value={defaultPermissionMode}>
                    {#each allowedModes as mo (mo.id)}
                      <option value={mo.id}>{mo.label}</option>
                    {/each}
                  </select>
                  <span class="hint tiny">Maximum allowed by your organisation: <strong>{policies.max_mode}</strong>.</span>
                </div>

                <div class="field">
                  <label for="ddepth">Default research depth</label>
                  <select id="ddepth" class="input" bind:value={defaultResearchDepth}>
                    {#each allowedDepths as dp (dp.id)}
                      <option value={dp.id}>{dp.label}</option>
                    {/each}
                  </select>
                  <span class="hint tiny">Maximum allowed by your organisation: <strong>{policies.max_research_depth}</strong>.</span>
                </div>
              </div>

              <div class="field" style="margin-top:8px">
                <span class="label">Default disabled tools</span>
                <p class="hint tiny" style="margin:0 0 6px">Checked tools start turned off in new Work conversations.</p>
                <div class="tool-grid">
                  {#each TOOL_OPTIONS as t (t.id)}
                    <label class="row small">
                      <input type="checkbox" checked={defaultDisabledTools.includes(t.id)} onchange={() => toggleDisabledTool(t.id)} />
                      <span>{t.label}</span>
                    </label>
                  {/each}
                </div>
              </div>
            {:else}
              <p class="hint" style="margin:0">
                Permission mode ceiling: <strong>{policies.max_mode}</strong> · Research depth ceiling: <strong>{policies.max_research_depth}</strong>.
              </p>
            {/if}
          </div>
        {/if}

        {#if policies.landing_mode || policies.model_defaults || (workEnabled && policies.work_defaults)}
          <div>
            <button class="btn primary" disabled={workspaceBusy}>{workspaceBusy ? 'Saving…' : 'Save workspace defaults'}</button>
          </div>
        {/if}
      </form>
    </section>
  {/if}

  <!-- ======================== NOTIFICATIONS & SHORTCUTS ======================== -->
  {#if activeTab === 'all' || activeTab === 'notifications'}
    <section class="panel" id="notifications">
      <div class="panel-h">
        <h2 style="font-size:16px">Notifications and keyboard shortcuts</h2>
        <button
          type="button"
          class="btn ghost sm"
          onclick={() => resetSection(['notifications', 'spotlight_shortcut', 'shortcuts'], 'Notifications and shortcuts')}
        >
          Reset notifications &amp; shortcuts
        </button>
      </div>
      <form class="panel-b stack" onsubmit={saveNotificationsAndShortcuts}>
        {#if notifErr}<div class="notice bad" role="alert">{notifErr}</div>{/if}

        <div class="subsec">
          <div class="subsec-h"><h3>Notifications</h3></div>
          <div class="stack" style="gap:8px">
            <label class="row small"><input type="checkbox" bind:checked={notifications.work_complete} /> <span>Notify when a Work run finishes</span></label>
            <label class="row small"><input type="checkbox" bind:checked={notifications.approvals} /> <span>Notify when a Work tool requests approval</span></label>
            <label class="row small"><input type="checkbox" bind:checked={notifications.errors} /> <span>Notify on run or request errors</span></label>
            <label class="row small"><input type="checkbox" bind:checked={notifications.sound} /> <span>Play a subtle completion sound</span></label>
            <div class="row" style="justify-content:space-between">
              <label class="row small"><input type="checkbox" bind:checked={notifications.desktop} /> <span>Show desktop notifications when tab is in the background</span></label>
              <button type="button" class="btn ghost sm" onclick={requestDesktopNotificationPermission}>Check browser permission</button>
            </div>
          </div>
        </div>

        <hr style="margin:4px 0" />

        <div class="subsec">
          <div class="subsec-h"><h3>Keyboard shortcuts</h3></div>
          <div class="field" style="max-width:380px">
            <label for="sp-sc">Spotlight shortcut</label>
            <select id="sp-sc" class="input" bind:value={spotlightShortcut}>
              {#each SPOTLIGHT_SHORTCUTS as sc (sc.id)}
                <option value={sc.id}>{sc.label}{sc.id === 'Ctrl+Space' ? ' (Default)' : ''}</option>
              {/each}
            </select>
            {#if shortcutIssues.spotlight}<span class="err">{shortcutIssues.spotlight}</span>{/if}
            <p class="hint">Opens Spotlight universal search from anywhere in the app. Ctrl/Cmd + K also stays active.</p>
          </div>

          <div class="grid-2">
            {#each SHORTCUT_ITEMS as item (item.key)}
              <div class="field">
                <div class="row" style="justify-content:space-between">
                  <label for={`sc-${item.key}`}>{item.label}</label>
                  {#if shortcuts[item.key] !== DEFAULT_SHORTCUTS[item.key]}
                    <button type="button" class="linkish tiny" onclick={() => { shortcuts = { ...shortcuts, [item.key]: DEFAULT_SHORTCUTS[item.key] }; }}>Reset</button>
                  {/if}
                </div>
                <input
                  id={`sc-${item.key}`}
                  class="input mono"
                  value={shortcuts[item.key] ?? DEFAULT_SHORTCUTS[item.key]}
                  aria-invalid={!!shortcutIssues[item.key]}
                  oninput={(e) => { shortcuts = { ...shortcuts, [item.key]: e.currentTarget.value }; }}
                  onkeydown={(e) => captureShortcut(item.key, e)}
                  placeholder={DEFAULT_SHORTCUTS[item.key]}
                />
                {#if shortcutIssues[item.key]}
                  <span class="err">{shortcutIssues[item.key]}</span>
                {:else}
                  <span class="hint tiny">Click and press keys, or edit directly. Default: <kbd>{DEFAULT_SHORTCUTS[item.key]}</kbd></span>
                {/if}
              </div>
            {/each}
          </div>
        </div>

        <div>
          <button class="btn primary" disabled={notifBusy || Object.keys(shortcutIssues).length > 0}>
            {notifBusy ? 'Saving…' : 'Save notifications & shortcuts'}
          </button>
        </div>
      </form>
    </section>
  {/if}

  <!-- ======================== SECURITY & DATA ======================== -->
  {#if activeTab === 'all' || activeTab === 'security'}
    <section class="panel" id="security"><div class="panel-h"><h2 style="font-size:16px">Password</h2></div><form class="panel-b" onsubmit={changePw}>
      {#if pwErr}<div class="notice bad" role="alert">{pwErr}</div>{/if}
      <div class="field"><label for="cp">Current password</label><input id="cp" class="input" type="password" autocomplete="current-password" bind:value={cur} /></div>
      <div class="field"><label for="np">New password</label><input id="np" class="input" type="password" autocomplete="new-password" bind:value={nw} /></div>
      <button class="btn" disabled={!cur || !nw}>Change password</button><p class="hint" style="margin-top:8px">Changing it signs out every other session.</p></form></section>

    <section class="panel" id="mfa"><div class="panel-h"><h2 style="font-size:16px">Multi-factor authentication</h2><span class="chip {me.user.mfa ? 'ok' : ''}">{me.user.mfa ? 'On' : 'Off'}</span></div><div class="panel-b">
      {#if mfaErr}<div class="notice bad" role="alert">{mfaErr}</div>{/if}
      {#if mfaState}<p class="small muted">{POLICY[mfaState.policy] ?? ''}{mfaState.required && mfaState.policy !== 'everyone' ? ' That includes you.' : ''}</p>{/if}
      {#if codes}
        <div class="notice warn codes" role="status"><div>
          <strong>Save these recovery codes now.</strong> Each one lets you sign in once if you lose your authenticator. They are not shown again; making new ones replaces them.
          <ul class="mono">{#each codes as c (c)}<li>{c}</li>{/each}</ul>
          <div class="row"><button class="btn sm" onclick={saveCodes}>Download as a text file</button><button class="btn sm" onclick={() => navigator.clipboard?.writeText(codes!.join('\n')).then(() => toast('Copied'))}>Copy</button><button class="btn ghost sm" onclick={() => (codes = null)}>I have saved them</button></div>
        </div></div>
      {/if}
      {#if me.user.mfa}
        <p class="small">An authenticator app code is required each time you sign in. {#if mfaState}You have <strong>{mfaState.recovery_codes_left}</strong> unused recovery code{mfaState.recovery_codes_left === 1 ? '' : 's'}.{/if}</p>
        {#if mfaState && mfaState.recovery_codes_left < 3}<p class="small warn-t">Running low: make new recovery codes.</p>{/if}
        <div class="row"><button class="btn" onclick={() => { regenErr = ''; regenOpen = true; }}>Make new recovery codes</button>
          {#if !mfaState?.required}<button class="btn ghost" onclick={() => (mfaOffOpen = true)}>Turn off</button>{:else}<span class="hint">Required by your organisation, so it cannot be turned off.</span>{/if}</div>
      {:else if mfaState?.policy === 'off'}
        <p class="small">Not available.</p>
      {:else if mfa}
        <p class="small">Add this key to an authenticator app (time-based, 6 digits, 30 seconds), then enter the code it shows.</p>
        <dl class="kv"><dt>Key</dt><dd>{mfa.secret}</dd><dt>Setup link</dt><dd>{mfa.uri}</dd></dl>
        <form onsubmit={confirmMfa} style="margin-top:12px"><div class="field"><label for="mc">Code</label><input id="mc" class="input mono" inputmode="numeric" maxlength="8" bind:value={code} autocomplete="one-time-code" style="max-width:160px" /></div><button class="btn primary" disabled={!code}>Confirm and turn on</button></form>
      {:else}<p class="small">Adds a second step at sign-in. Recommended for anyone with administration access.</p><button class="btn primary" onclick={beginMfa}>Set up</button>{/if}
    </div></section>

    {#if ssoInfo.available.length || ssoInfo.linked.length}
    <section class="panel"><div class="panel-h"><h2 style="font-size:16px">Single sign-on</h2></div><div class="panel-b">
      <p class="small">Connect your account to your organisation’s identity provider so you can sign in with it. You must be signed in here with your current method; nothing is connected automatically.</p>
      {#if ssoInfo.linked.length}<ul class="plain">{#each ssoInfo.linked as l (l.id)}<li class="row"><span class="grow">{l.provider}</span><button class="btn sm" onclick={() => unlink(l.id)} disabled={!ssoInfo.has_password}>Disconnect</button></li>{/each}</ul>
        {#if !ssoInfo.has_password}<p class="hint">This account has no password, so it cannot be disconnected.</p>{/if}{/if}
      <div class="row">{#each ssoInfo.available.filter((a: any) => !ssoInfo.linked.some((l: any) => l.provider_id === a.id)) as a (a.id)}<a class="btn" href={`/api/sso/${a.id}/start?link=1&return_to=/account`} data-sveltekit-reload>Connect {a.name}</a>{/each}</div>
    </div></section>
    {/if}

    <section class="panel"><div class="panel-h"><h2 style="font-size:16px">Signed-in devices</h2></div><div class="panel-b">
      {#if sessErr}<div class="notice bad">{sessErr}</div>{/if}
      <div class="tablewrap"><table class="t"><caption class="sr-only">Active sessions</caption><thead><tr><th>Browser</th><th>Address</th><th>Last active</th><th></th></tr></thead><tbody>
        {#each sessions as s}<tr><td class="wrap small">{s.ua.slice(0, 60) || 'Unknown'}{#if s.current} <span class="chip ok">This device</span>{/if}</td><td class="mono">{s.ip}</td><td>{new Date(s.last_seen * 1000).toLocaleString()}</td><td>{#if !s.current}<button class="btn sm" onclick={() => revoke(s.id)}>Sign out</button>{/if}</td></tr>{/each}
      </tbody></table></div></div></section>

    <section class="panel"><div class="panel-h"><h2 style="font-size:16px">Your data</h2></div><div class="panel-b stack">
      <div class="row"><div class="grow"><strong class="small">Download a copy</strong><p class="hint" style="margin:0">Your account, preferences, every conversation including earlier versions of replies, folders, and the list of your attachments and generated pictures and videos (each downloadable from its own link). Saved as JSON.</p></div>
        <button class="btn" onclick={exportData} disabled={exporting}>{exporting ? 'Preparing…' : 'Download'}</button></div>
      <div>
        <strong class="small">Administrator access to your conversations</strong>
        {#if !access}<p class="hint">Not available right now.</p>
        {:else}
          <p class="hint" style="margin:0 0 8px">{access.policy === 'off' ? 'Turned off: no administrator can read your conversations through this service.' : 'Administrators with a specific permission may open a conversation after giving a reason. Every time it happens it is recorded and listed here.'}</p>
          {#if access.events.length}
            <ul class="plain acc">{#each access.events as ev, i (i)}<li><span class="small"><strong>{ev.by}</strong> {ev.action}{#if ev.conversation_id} (<a href={`/chat/${ev.conversation_id}`}>open</a>){/if}</span><span class="tiny muted">{new Date(ev.ts * 1000).toLocaleString()}{ev.reason ? ` · Reason: ${ev.reason}` : ''}</span></li>{/each}</ul>
          {:else}<p class="small muted">No administrator has listed or opened your conversations.</p>{/if}
        {/if}
      </div>
    </div></section>

    {#if me.can_delete_account}
    <section class="panel"><div class="panel-h"><h2 style="font-size:16px">Delete account</h2></div><div class="panel-b"><p class="small">Permanently removes your account, conversations, attachments and generated pictures and videos from this server. Copies inside server backups are removed only when those backups expire, and pictures you gave the generation engine to edit or animate are kept by that engine under its own rules.</p><button class="btn danger" onclick={() => (delOpen = true)}>Delete my account…</button></div></section>
    {/if}
  {/if}
</div>

<Modal bind:open={resetAllOpen} title="Reset all personalisations to defaults?">
  <p class="small">This clears your custom theme, accent and background colours, uploaded background selection, typography overrides, workspace defaults, notification toggles and custom shortcuts back to organisation defaults. Your display name and security settings are kept.</p>
  {#snippet footer()}
    <button class="btn" onclick={() => (resetAllOpen = false)}>Cancel</button>
    <button class="btn danger solid" onclick={resetAllPersonalisations} disabled={resetBusy}>{resetBusy ? 'Resetting…' : 'Reset all'}</button>
  {/snippet}
</Modal>
<Modal bind:open={mfaOffOpen} title="Turn off multi-factor authentication?"><div class="field"><label for="mp">Confirm with your password</label><input id="mp" class="input" type="password" bind:value={mfaOff} /></div>{#snippet footer()}<button class="btn" onclick={() => (mfaOffOpen = false)}>Cancel</button><button class="btn danger solid" onclick={disableMfa} disabled={!mfaOff}>Turn off</button>{/snippet}</Modal>
<Modal bind:open={regenOpen} title="Make new recovery codes?"><p class="small">Your current codes stop working. Confirm with your password.</p>{#if regenErr}<div class="notice bad" role="alert">{regenErr}</div>{/if}<div class="field"><label for="rp">Password</label><input id="rp" class="input" type="password" autocomplete="current-password" bind:value={regenPw} /></div>{#snippet footer()}<button class="btn" onclick={() => (regenOpen = false)}>Cancel</button><button class="btn primary" onclick={regen} disabled={!regenPw}>Make new codes</button>{/snippet}</Modal>
<Modal bind:open={delOpen} title="Delete your account?"><p class="small">This cannot be undone. Enter your password to confirm.</p>{#if delErr}<div class="notice bad" role="alert">{delErr}</div>{/if}<div class="field"><label for="dp">Password</label><input id="dp" class="input" type="password" bind:value={delPw} /></div>{#snippet footer()}<button class="btn" onclick={() => (delOpen = false)}>Cancel</button><button class="btn danger solid" onclick={deleteMe} disabled={!delPw}>Delete account</button>{/snippet}</Modal>

<style>
  .pg { padding: 24px; max-width: 860px; display: grid; gap: 16px; }
  .pg-head { display: flex; flex-wrap: wrap; align-items: flex-start; justify-content: space-between; gap: 12px; }
  .tabs { display: flex; flex-wrap: wrap; gap: 6px; border-bottom: 1px solid var(--border); padding-bottom: 8px; }
  .tabs button {
    all: unset;
    padding: 6px 12px;
    border-radius: var(--radius-sm);
    font-size: 13px;
    font-weight: 500;
    color: var(--fg-2);
    cursor: pointer;
    border: 1px solid transparent;
  }
  .tabs button:hover { background: var(--hover); color: var(--fg); }
  .tabs button.on { background: var(--selected); color: var(--fg); border-color: var(--border-strong); font-weight: 600; }
  .tabs button:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }

  .preview-bar {
    position: sticky;
    top: 8px;
    z-index: 6;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 10px 14px;
    background: var(--card-bg);
    border: 1px solid var(--accent);
    border-radius: var(--radius);
    box-shadow: var(--shadow);
  }

  .subsec { display: grid; gap: 10px; }
  .subsec-h { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
  .subsec-h h3 { font-size: 14px; color: var(--fg); }
  .grid-2 { display: grid; gap: 12px 16px; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); align-items: start; }
  .grid-2 .field { margin-bottom: 0; }

  .seg-grid { display: flex; flex-wrap: wrap; gap: 6px; }
  .choice-pill {
    all: unset;
    padding: 6px 12px;
    border-radius: var(--radius-sm);
    border: 1px solid var(--border-strong);
    background: var(--surface);
    font-size: 13px;
    cursor: pointer;
  }
  .choice-pill:hover { background: var(--hover); }
  .choice-pill.on { background: var(--selected); border-color: var(--accent); font-weight: 600; }
  .choice-pill:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }

  .seg { display: inline-flex; flex-wrap: wrap; border: 1px solid var(--border-strong); border-radius: var(--radius-sm); padding: 2px; gap: 2px; justify-self: start; }
  .seg button { all: unset; padding: 0 10px; height: 28px; display: inline-flex; align-items: center; border-radius: calc(var(--radius-sm) - 2px); cursor: pointer; font-size: 13px; }
  .seg button.on { background: var(--selected); font-weight: 600; }
  .seg button:focus-visible { outline: 2px solid var(--accent); }

  .swatches { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
  .swatch {
    width: 26px;
    height: 26px;
    border-radius: 999px;
    border: 1px solid var(--border-strong);
    cursor: pointer;
    padding: 0;
  }
  .swatch.sm { width: 22px; height: 22px; }
  .swatch.on { outline: 2px solid var(--accent); outline-offset: 2px; }
  .swatch:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }

  .picker-wrap {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 2px 8px 2px 4px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: var(--surface);
    cursor: pointer;
  }
  .picker-wrap input[type='color'] { width: 22px; height: 22px; border: 0; padding: 0; background: transparent; cursor: pointer; }

  .preset-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(108px, 1fr)); gap: 8px; }
  .preset-card {
    all: unset;
    display: grid;
    gap: 4px;
    padding: 6px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: var(--surface);
    cursor: pointer;
    text-align: center;
  }
  .preset-card:hover { border-color: var(--border-strong); }
  .preset-card.on { border-color: var(--accent); background: var(--selected); font-weight: 600; }
  .preset-card:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .preset-thumb { height: 40px; border-radius: calc(var(--radius-sm) - 2px); border: 1px solid var(--border); background-repeat: repeat; }

  .mini-preview {
    position: relative;
    overflow: hidden;
    border: 1px solid var(--border);
    border-radius: var(--radius);
    background-color: var(--pv-bg);
    color: var(--pv-fg);
    padding: 14px;
  }
  .pv-layer { position: absolute; inset: 0; z-index: 0; pointer-events: none; background-repeat: repeat; }
  .pv-layer.pv-photo { background-size: cover; background-position: center; background-repeat: no-repeat; }
  .pv-content { position: relative; z-index: 1; display: grid; gap: 10px; }
  .pv-user { justify-self: end; max-width: 78%; padding: 8px 13px; border-radius: calc(var(--radius) * 1.4); font-size: 13px; }
  .pv-content.left .pv-user { justify-self: start; }
  .pv-asst { font-size: 13px; line-height: 1.5; }
  .pv-asst.card { background: var(--assistant-msg-bg, var(--card-bg)); border: 1px solid var(--pv-border); border-radius: var(--radius); padding: 10px 12px; }
  .pv-asst.tinted { background: var(--assistant-msg-bg, var(--bg-2)); border-radius: var(--radius); padding: 10px 12px; }
  .pv-link { color: var(--pv-accent); text-decoration: underline; }

  .tool-grid { display: grid; gap: 8px 16px; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); }
  input[type='range'] { accent-color: var(--accent); width: 100%; }

  .codes ul { columns: 2; margin: 8px 0; padding-left: 18px; font-size: 14px; }
  .acc li { display: grid; gap: 2px; padding: 6px 0; border-bottom: 1px solid var(--border); }
  .warn-t { color: var(--warn); }
  @media (max-width: 719px) { .pg { padding: 16px; } }
  @media (pointer: coarse) {
    .tabs button, .choice-pill, .seg button { min-height: 40px; }
    .swatch, .swatch.sm { min-width: 40px; min-height: 40px; width: 40px; height: 40px; }
    .picker-wrap input[type='color'] { min-width: 40px; min-height: 40px; width: 40px; height: 40px; }
    input[type='range'] { min-height: 44px; }
    label.row:has(> input[type='checkbox'], > input[type='radio']) { min-height: 44px; align-items: center; }
  }
</style>
