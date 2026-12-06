<script lang="ts" module>
  const drafts = new Map<string, string>();
</script>

<script lang="ts">
  // Work composer matching ChatGPT's execution controls:
  // - Idle: primary Send arrow (+ optional Mic when browser SpeechRecognition is genuinely available & permitted).
  // - Active execution: square Stop button with tri-mode Stop (Normal, Graceful, Hard).
  // - Left '+' opens AttachCapMenu (files, library, image hint, web search depth, skills/plugins).
  import { onDestroy, onMount, tick, untrack, type Snippet } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import Popover from '$lib/components/ui/Popover.svelte';
  import Menu from '$lib/components/ui/Menu.svelte';
  import AttachCapMenu from './AttachCapMenu.svelte';
  import MediaAssetPicker from '$lib/components/media/MediaAssetPicker.svelte';
  import { contentUrl, type Asset } from '$lib/media/assets';
  import { toast } from '$lib/toast.svelte';
  import type { CancelMode, Delivery, ResearchPrefs } from '$lib/work2/types';
  import { bytes } from '$lib/work2/format';

  type Staged = { file: File; to: 'conversation' | 'knowledge' };
  let {
    busy = false,
    cancelling = false,
    cancelMode = null,
    stopping = false,
    disabled = false,
    why = '',
    placeholder = '',
    knowledgeLabel = 'knowledge',
    draftKey = '',
    researchPrefs = null,
    placement = 'auto',
    controls,
    onsend,
    onstop,
    onresearch
  }: {
    busy?: boolean;
    cancelling?: boolean;
    cancelMode?: CancelMode | null;
    stopping?: boolean;
    disabled?: boolean;
    why?: string;
    placeholder?: string;
    knowledgeLabel?: string;
    draftKey?: string;
    researchPrefs?: ResearchPrefs | null;
    placement?: 'auto' | 'up' | 'down';
    controls?: Snippet;
    onsend: (text: string, kind: Delivery, files: Staged[]) => Promise<boolean>;
    onstop?: (mode: CancelMode) => void;
    onresearch?: (prefs: ResearchPrefs) => void;
  } = $props();

  let text = $state('');
  let files = $state<Staged[]>([]);
  let kind = $state<Delivery>('message');
  let sending = $state(false);
  let ta: HTMLTextAreaElement | undefined = $state();
  let picker: HTMLInputElement | undefined = $state();
  let plusBtn: HTMLButtonElement | undefined = $state();
  let kindBtn: HTMLButtonElement | undefined = $state();
  let stopBtn: HTMLButtonElement | undefined = $state();
  let stopOptBtn: HTMLButtonElement | undefined = $state();
  let menu = $state<'attach' | 'kind' | 'stop' | null>(null);
  let pickTo: Staged['to'] = 'conversation';

  // Capabilities state
  let libOpen = $state(false);
  let libFetching = $state(false);
  let imageHint = $state(false);
  let localResearch = $state<ResearchPrefs>({});

  const activeResearchDepth = $derived(researchPrefs?.depth ?? localResearch.depth ?? null);
  const activeAcademic = $derived(researchPrefs?.academic ?? localResearch.academic ?? false);

  export function focus() { ta?.focus(); }
  export function setText(t: string) { text = t; saveDraft(t); tick().then(grow); ta?.focus(); }
  export function insertSkill(skillName: string) { handleSelectSkill(skillName); }
  export function openFiles(to: Staged['to'] = 'conversation') { choose(to); }

  function saveDraft(val: string) {
    if (!draftKey) return;
    if (val) drafts.set(draftKey, val); else drafts.delete(draftKey);
    try {
      if (val) sessionStorage.setItem(`sem.w2.draft.${draftKey}`, val);
      else sessionStorage.removeItem(`sem.w2.draft.${draftKey}`);
    } catch { /* ignore */ }
  }

  let seenDraftKey = '';
  $effect(() => {
    const k = draftKey;
    if (!k || k === seenDraftKey) return;
    seenDraftKey = k;
    untrack(() => {
      let saved = drafts.get(k) ?? '';
      if (!saved) { try { saved = sessionStorage.getItem(`sem.w2.draft.${k}`) ?? ''; } catch { /* ignore */ } }
      text = saved;
      void tick().then(grow);
    });
  });

  // Honest SpeechRecognition check (only shown when genuinely supported and not denied)
  let hasSpeech = $state(false);
  let voicePermitted = $state(true);
  let listening = $state(false);
  let rec: any = null;
  let permStatus: PermissionStatus | null = null;

  onMount(() => {
    const SR = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
    hasSpeech = typeof SR === 'function';
    if (hasSpeech && navigator.permissions?.query) {
      navigator.permissions.query({ name: 'microphone' as PermissionName }).then((st) => {
        permStatus = st;
        voicePermitted = st.state !== 'denied';
        st.onchange = () => { voicePermitted = st.state !== 'denied'; };
      }).catch(() => { /* permissions query unsupported for microphone */ });
    }
  });

  onDestroy(() => {
    try { rec?.stop(); } catch { /* ignore */ }
    rec = null;
    if (permStatus) permStatus.onchange = null;
  });

  const showMic = $derived(hasSpeech && voicePermitted && !disabled);

  function toggleMic() {
    if (!showMic) return;
    if (listening && rec) {
      try { rec.stop(); } catch { /* ignore */ }
      listening = false;
      return;
    }
    const SR = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
    if (typeof SR !== 'function') return;
    try {
      const r = new SR();
      r.continuous = true;
      r.interimResults = false;
      r.onresult = (ev: any) => {
        let added = '';
        for (let i = ev.resultIndex; i < ev.results.length; i++) {
          if (ev.results[i].isFinal) {
            added += ev.results[i][0]?.transcript ?? '';
          }
        }
        const chunk = added.trim();
        if (chunk) {
          text = text.trimEnd() ? `${text.trimEnd()} ${chunk}` : chunk;
          saveDraft(text);
          void tick().then(grow);
        }
      };
      r.onerror = (ev: any) => {
        listening = false;
        if (ev?.error === 'not-allowed' || ev?.error === 'service-not-allowed') {
          voicePermitted = false;
          toast('Microphone permission was denied.', 'bad');
        }
      };
      r.onend = () => { listening = false; };
      rec = r;
      listening = true;
      r.start();
    } catch {
      listening = false;
      toast('Could not start voice dictation.', 'bad');
    }
  }

  const KIND: Record<Delivery, [string, string]> = {
    message: ['Next step', 'Read as soon as the current step ends.'],
    queue: ['Queue', 'Starts a new run when this one ends.'],
    interrupt: ['Interrupt', 'Stops the current step and reads your message now.'],
    redirect: ['Redirect', 'Stops the current steps and makes a new plan from your message.']
  };
  const KIND_ICON: Record<Delivery, string> = { message: 'arrowup', queue: 'list', interrupt: 'stop', redirect: 'branch' };
  const canSend = $derived((!!text.trim() || files.length > 0) && !disabled && !sending && !libFetching);

  function toggleAttachMenu() {
    menu = menu === 'attach' ? null : 'attach';
  }

  function choose(to: Staged['to']) { pickTo = to; menu = null; picker?.click(); }

  async function addLibraryAssets(assets: Asset[]) {
    if (!assets.length) return;
    libFetching = true;
    try {
      const loaded: Staged[] = [];
      for (const a of assets) {
        const res = await fetch(contentUrl(a), { credentials: 'same-origin' });
        if (!res.ok) throw new Error(`Could not load ${a.name || a.id}`);
        const blob = await res.blob();
        const ext = a.mime?.split('/')[1]?.split(';')[0] || (a.kind === 'video' ? 'mp4' : a.kind === 'audio' ? 'mp3' : 'png');
        const fname = a.name || `${a.kind}-${a.id}.${ext}`;
        loaded.push({ file: new File([blob], fname, { type: a.mime || blob.type }), to: 'conversation' });
      }
      files = [...files, ...loaded];
      ta?.focus();
    } catch {
      toast('Could not attach selected library item.', 'bad');
    } finally {
      libFetching = false;
    }
  }

  function handleToggleImage() {
    imageHint = !imageHint;
    menu = null;
    if (imageHint && !text.trim()) {
      text = 'Create an image of ';
      saveDraft(text);
      void tick().then(grow);
    }
    ta?.focus();
  }

  function handleSetResearch(depth: 'quick' | 'standard' | 'deep' | null, academic: boolean) {
    const next: ResearchPrefs = {
      ...(researchPrefs ?? localResearch),
      depth: depth ?? undefined,
      academic: academic || undefined
    };
    if (!depth) delete next.depth;
    if (!academic) delete next.academic;
    localResearch = next;
    onresearch?.(next);
  }

  async function send() {
    if (!canSend) return;
    if (listening && rec) {
      try { rec.stop(); } catch { /* ignore */ }
      listening = false;
    }
    sending = true;
    const rawText = text;
    let outText = rawText;
    if (imageHint) {
      const trimmed = outText.trim();
      if (trimmed && !/\b(generate|create|draw|render|make)\b.*\bimage\b/i.test(trimmed)) {
        outText = `Create an image: ${trimmed}`;
      }
    }
    const f = files;
    const k = busy ? kind : 'message';
    text = ''; files = []; imageHint = false; saveDraft(''); await tick(); grow();
    const ok = await onsend(outText, k, f);
    sending = false;
    if (!ok) { text = rawText; files = f; saveDraft(rawText); await tick(); grow(); }
    else kind = 'message';
    ta?.focus();
  }

  function triggerStop(mode: CancelMode) {
    menu = null;
    onstop?.(mode);
    ta?.focus();
  }

  function onStopContext(e: MouseEvent) {
    e.preventDefault();
    e.stopPropagation();
    menu = menu === 'stop' ? null : 'stop';
  }

  function key(e: KeyboardEvent) {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      send();
    } else if (e.key === 'Escape') {
      e.preventDefault();
      if (menu) menu = null; else ta?.blur();
    }
  }
  function onInput() { saveDraft(text); grow(); }
  function grow() { if (!ta) return; ta.style.height = 'auto'; ta.style.height = `${Math.min(ta.scrollHeight, 280)}px`; }

  function handleSelectSkill(skillName: string) {
    menu = null;
    const tag = `Use skill "${skillName}": `;
    if (!text.trim()) {
      text = tag;
    } else if (!text.includes(tag.trim())) {
      const a = ta?.selectionStart ?? text.length;
      const b = ta?.selectionEnd ?? text.length;
      const pre = text.slice(0, a);
      const post = text.slice(b);
      const lead = pre && !/\s$/.test(pre) ? '\n' : '';
      const tail = post && !/^\s/.test(post) ? ' ' : '';
      text = `${pre}${lead}${tag}${tail}${post}`;
    }
    saveDraft(text);
    void tick().then(() => { grow(); ta?.focus(); });
  }

  function wheel(e: WheelEvent) {
    if ((e.target as Element | null)?.closest?.('[role="dialog"]')) return;
    const el = e.currentTarget as HTMLElement;
    if (!e.deltaY || e.deltaX || getComputedStyle(el).overflowX !== 'auto' || el.scrollWidth <= el.clientWidth) return;
    e.preventDefault();
    el.scrollLeft += e.deltaY;
  }

  function picked(e: Event) {
    const inp = e.currentTarget as HTMLInputElement;
    files = [...files, ...[...(inp.files ?? [])].map((file) => ({ file, to: pickTo }))];
    inp.value = '';
    ta?.focus();
  }
  function onPaste(e: ClipboardEvent) {
    if (!e.clipboardData?.files?.length || disabled) return;
    e.preventDefault();
    files = [...files, ...[...e.clipboardData.files].map((file) => ({ file, to: 'conversation' as const }))];
  }
  function onDrop(e: DragEvent) {
    if (!e.dataTransfer?.files?.length || disabled) return;
    e.preventDefault();
    files = [...files, ...[...e.dataTransfer.files].map((file) => ({ file, to: 'conversation' as const }))];
  }

  const stoppingLabel = $derived(
    cancelMode === 'graceful' ? 'Stopping gracefully…'
      : cancelMode === 'hard' ? 'Stopping immediately…'
      : 'Stopping…'
  );
</script>

<!-- svelte-ignore a11y_no_static_element_interactions -->
<div class="wc" ondragover={(e) => { if (e.dataTransfer?.types.includes('Files')) e.preventDefault(); }} ondrop={onDrop}>
  <div class="box" class:off={disabled}>
    {#if files.length || imageHint || activeResearchDepth || activeAcademic}
      <ul class="tray" aria-label="Attached files and tools">
        {#if imageHint}
          <li class="fc tool-chip">
            <Icon name="image" size={13} />
            <span>Create image</span>
            <button type="button" class="x" aria-label="Remove Create image" onclick={() => (imageHint = false)}><Icon name="x" size={12} /></button>
          </li>
        {/if}
        {#if activeResearchDepth || activeAcademic}
          <li class="fc tool-chip">
            <Icon name="globe" size={13} />
            <span>Web search: {activeResearchDepth ?? 'standard'}{activeAcademic ? ' · Academic' : ''}</span>
            <button type="button" class="x" aria-label="Reset web search preference" onclick={() => handleSetResearch(null, false)}><Icon name="x" size={12} /></button>
          </li>
        {/if}
        {#each files as s, i (i)}
          <li class="fc"><Icon name="file" size={14} /><span class="fn" title={s.file.name}>{s.file.name}</span><span class="tiny muted">{bytes(s.file.size)}, {s.to === 'knowledge' ? knowledgeLabel : 'this conversation'}</span>
            <button type="button" class="x" aria-label={`Remove ${s.file.name}`} onclick={() => (files = files.filter((_, j) => j !== i))}><Icon name="x" size={13} /></button></li>
        {/each}
      </ul>
    {/if}
    <label class="sr-only" for="wk-msg">Message</label>
    <textarea id="wk-msg" bind:this={ta} bind:value={text} rows="1" oninput={onInput} onkeydown={key} onpaste={onPaste} {disabled}
      placeholder={disabled ? why : placeholder || (busy ? 'Send a follow-up or steer the active run' : 'Work with Semechka')}></textarea>
    <div class="bar">
      <span class="pop-wrap">
        <button
          type="button"
          class="round plus-btn wc-trig"
          bind:this={plusBtn}
          aria-label="Add files and tools"
          aria-haspopup="menu"
          aria-expanded={menu === 'attach'}
          disabled={disabled}
          onclick={toggleAttachMenu}
          title="Add files and tools"
          data-testid="composer-plus"
        >
          <Icon name="plus" size={18} />
        </button>
        <Popover
          open={menu === 'attach'}
          anchor={plusBtn}
          verticalAnchor={plusBtn?.closest('.box') as HTMLElement | null}
          {placement}
          align="left"
          role="presentation"
          maxHeight={480}
          onclose={() => { if (menu === 'attach') menu = null; }}
        >
          <AttachCapMenu
            {knowledgeLabel}
            researchDepth={activeResearchDepth}
            academic={activeAcademic}
            {imageHint}
            onAttachFiles={choose}
            onOpenLibrary={() => { menu = null; libOpen = true; }}
            onToggleImage={handleToggleImage}
            onSetResearch={handleSetResearch}
            onSelectSkill={handleSelectSkill}
            onClose={() => { menu = null; plusBtn?.focus(); }}
          />
        </Popover>
      </span>
      <input bind:this={picker} type="file" multiple hidden onchange={picked} aria-label="Choose files" />
      <div class="ctl" onwheel={wheel}>{@render controls?.()}</div>

      <span class="acts">
        {#if cancelling}
          <span class="stopping-pill" role="status" data-testid="stopping-status">
            <span>{stoppingLabel}</span>
            {#if cancelMode !== 'hard'}
              <button type="button" class="force-btn" onclick={() => triggerStop('hard')} title="Immediately terminate all agents and processes">Hard stop</button>
            {/if}
          </span>
        {/if}

        {#if showMic}
          <button
            type="button"
            class="round mic-btn"
            class:listening
            aria-pressed={listening}
            aria-label={listening ? 'Stop voice dictation' : 'Start voice dictation'}
            title={listening ? 'Listening… click to stop' : 'Voice dictation'}
            onclick={toggleMic}
            data-testid="composer-mic"
          >
            <Icon name={listening ? 'micoff' : 'mic'} size={17} />
          </button>
        {/if}

        {#if busy}
          {#if text.trim() || files.length || kind !== 'message'}
            <span class="pop-wrap">
              <button type="button" bind:this={kindBtn} class="chipb wc-trig" aria-haspopup="menu" aria-expanded={menu === 'kind'} onclick={() => (menu = menu === 'kind' ? null : 'kind')} title={KIND[kind][1]} data-testid="delivery">
                {KIND[kind][0]}<Icon name="chevdown" size={13} />
              </button>
              <Menu
                open={menu === 'kind'}
                anchor={kindBtn}
                align="right"
                placement="up"
                ariaLabel="When your message is read"
                width={300}
                onclose={() => { if (menu === 'kind') menu = null; }}
              >
                {#each Object.entries(KIND) as [k, [l, h]] (k)}
                  <button type="button" role="menuitemradio" aria-checked={kind === k} onclick={() => { kind = k as Delivery; menu = null; ta?.focus(); }}>
                    <span class="ck">{#if kind === k}<Icon name="check" size={14} />{/if}</span><Icon name={KIND_ICON[k as Delivery]} size={15} /><span>{l}<small>{h}</small></span>
                  </button>
                {/each}
              </Menu>
            </span>
            <button type="button" class="chipb steer-send" onclick={send} disabled={!canSend} aria-label="Send follow-up" title="Send follow-up (Enter)" data-testid="steer-send">
              <Icon name="arrowup" size={14} /> Send
            </button>
          {/if}

          <span class="pop-wrap stop-group">
            <button
              type="button"
              bind:this={stopOptBtn}
              class="stop-opt wc-trig"
              aria-label="Stop options"
              aria-haspopup="menu"
              aria-expanded={menu === 'stop'}
              disabled={stopping}
              onclick={() => (menu = menu === 'stop' ? null : 'stop')}
              title="Stop options (Graceful or Hard stop)"
              data-testid="stop-options-trigger"
            >
              <Icon name="chevdown" size={12} />
            </button>
            <button
              type="button"
              bind:this={stopBtn}
              class="stop-sq wc-trig"
              onclick={() => triggerStop('normal')}
              oncontextmenu={onStopContext}
              disabled={stopping}
              aria-label="Stop the run"
              title="Click to stop · Right-click for Graceful or Hard stop"
              data-testid="composer-stop"
            >
              <span class="sq" aria-hidden="true"></span>
            </button>
            <Menu
              open={menu === 'stop'}
              anchor={stopOptBtn ?? stopBtn}
              align="right"
              placement="up"
              ariaLabel="Stop options"
              testid="stop-menu"
              width={320}
              onclose={() => { if (menu === 'stop') menu = null; }}
            >
              <button type="button" role="menuitem" data-stop-mode="normal" onclick={() => triggerStop('normal')}>
                <Icon name="stop" size={15} />
                <span>Stop<small class="m-sub">Interrupt generation, cancel active operations and return control to composer</small></span>
              </button>
              <button type="button" role="menuitem" data-stop-mode="graceful" onclick={() => triggerStop('graceful')}>
                <Icon name="pause" size={15} />
                <span>Graceful stop<small class="m-sub">Finish safe current step, checkpoint work, shut down subagents and summarize</small></span>
              </button>
              <button type="button" role="menuitem" class="danger" data-stop-mode="hard" onclick={() => triggerStop('hard')}>
                <Icon name="hardstop" size={15} />
                <span>Hard stop<small class="m-sub">Immediately terminate orchestrator, subagents, inference and container processes</small></span>
              </button>
            </Menu>
          </span>
        {:else}
          <button type="button" class="round send" onclick={send} disabled={!canSend} aria-label="Send" title={disabled ? why : 'Send (Enter)'} data-testid="composer-send">
            <Icon name="arrowup" size={18} />
          </button>
        {/if}
      </span>
    </div>
  </div>
</div>

<MediaAssetPicker bind:open={libOpen} accept="studio" title="Add from Library" onpick={addLibraryAssets} />

<style>
  .wc { width: 100%; container: wc / inline-size; position: relative; z-index: 2; }
  .box { position: relative; background: var(--composer-bg); border: 1px solid var(--border); border-radius: 22px; box-shadow: var(--shadow-sm); padding: 12px 12px 10px 16px; display: grid; gap: 8px; transition: border-color var(--fast) var(--ease); }
  .box:focus-within { border-color: var(--border-strong); box-shadow: var(--shadow-sm), 0 0 0 1px var(--border-strong); }
  .box.off { opacity: 0.7; }
  textarea { all: unset; box-sizing: border-box; width: 100%; min-height: 24px; max-height: 280px; overflow-y: auto; font: inherit; font-size: 15px; line-height: 1.5; color: var(--fg); white-space: pre-wrap; overflow-wrap: anywhere; padding: 2px 0; }
  textarea::placeholder { color: var(--fg-muted); }
  .bar { display: flex; flex-wrap: nowrap; align-items: center; gap: 6px; min-width: 0; margin-left: -4px; }
  .ctl { position: relative; flex: 1 1 0; display: flex; align-items: center; justify-content: flex-end; gap: 6px; min-width: 0; overscroll-behavior: contain; }
  .acts { display: flex; align-items: center; gap: 6px; flex: none; }
  .round { all: unset; box-sizing: border-box; flex: none; width: 32px; height: 32px; border-radius: 50%; display: grid; place-items: center; cursor: pointer; color: var(--fg-2); border: 1px solid var(--border); background: var(--composer-bg); }
  .round:hover:not(:disabled) { background: var(--hover); color: var(--fg); }
  .round:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .round:disabled { opacity: 0.45; cursor: not-allowed; }
  .plus-btn { border-color: transparent; background: transparent; color: var(--fg-2); }
  .plus-btn:hover:not(:disabled) { background: var(--hover); color: var(--fg); }
  .mic-btn { border-color: transparent; background: transparent; color: var(--fg-2); }
  .mic-btn.listening { color: var(--danger); background: var(--danger-soft); border-color: var(--danger); }
  .send { background: var(--btn-primary-bg); color: var(--btn-primary-fg); border-color: var(--btn-primary-bg); }
  .send:hover:not(:disabled) { background: color-mix(in srgb, var(--btn-primary-bg) 88%, var(--bg)); color: var(--btn-primary-fg); }

  /* ChatGPT-style square stop button + accessible options trigger */
  .stop-group { align-items: center; gap: 2px; }
  .stop-sq {
    all: unset;
    box-sizing: border-box;
    width: 32px;
    height: 32px;
    border-radius: 50%;
    background: var(--btn-primary-bg);
    color: var(--btn-primary-fg);
    display: grid;
    place-items: center;
    cursor: pointer;
    transition: opacity var(--fast) var(--ease);
  }
  .stop-sq:hover:not(:disabled) { opacity: 0.88; }
  .stop-sq:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .stop-sq:disabled { opacity: 0.45; cursor: not-allowed; }
  .sq { width: 10px; height: 10px; border-radius: 2px; background: currentColor; display: block; }
  .stop-opt {
    all: unset;
    box-sizing: border-box;
    width: 22px;
    height: 28px;
    border-radius: var(--radius-sm);
    display: grid;
    place-items: center;
    color: var(--fg-muted);
    cursor: pointer;
  }
  .stop-opt:hover:not(:disabled) { background: var(--hover); color: var(--fg); }
  .stop-opt:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }

  .stopping-pill {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    height: 26px;
    padding: 0 9px;
    border-radius: 999px;
    background: var(--bg-2);
    border: 1px solid var(--border);
    font-size: 12px;
    color: var(--fg-2);
    white-space: nowrap;
  }
  .force-btn {
    all: unset;
    cursor: pointer;
    color: var(--danger);
    font-weight: 600;
    font-size: 11.5px;
    padding-left: 4px;
    border-left: 1px solid var(--border);
  }
  .force-btn:hover { text-decoration: underline; }
  .force-btn:focus-visible { outline: 2px solid var(--accent); border-radius: 2px; }

  .chipb { all: unset; box-sizing: border-box; display: inline-flex; align-items: center; gap: 4px; height: 28px; padding: 0 10px; border-radius: 999px; font-size: 13px; color: var(--fg-2); cursor: pointer; background: var(--bg-2); white-space: nowrap; }
  .chipb:hover:not(:disabled) { color: var(--fg); background: var(--hover); }
  .chipb:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .steer-send { font-weight: 500; color: var(--fg); border: 1px solid var(--border); }

  .pop-wrap { position: relative; display: inline-flex; }
  .m-sub { display: block; font-size: 12px; color: var(--fg-muted); font-weight: 400; margin-top: 1px; }
  .ck { width: 14px; flex: none; display: grid; margin-top: 2px; }
  .tray { list-style: none; margin: 0; padding: 0; display: flex; flex-wrap: wrap; gap: 6px; }
  .fc { display: inline-flex; align-items: center; gap: 6px; max-width: 100%; padding: 3px 4px 3px 8px; border-radius: var(--radius-sm); background: var(--bg-2); font-size: 13px; }
  .tool-chip { border: 1px solid var(--border); color: var(--fg-2); font-size: 12.5px; border-radius: 999px; padding: 2px 6px 2px 9px; }
  .fn { max-width: 22ch; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .x { all: unset; display: grid; place-items: center; width: 20px; height: 20px; border-radius: 6px; cursor: pointer; color: var(--fg-muted); }
  .x:hover { background: var(--hover); color: var(--fg); } .x:focus-visible { outline: 2px solid var(--accent); }
  @media (pointer: coarse) { .round, .stop-sq { width: 40px; height: 40px; } .stop-opt { width: 28px; height: 36px; } .chipb { height: 36px; } }
  @container wc (max-width: 560px) { .ctl { position: static; flex-wrap: nowrap; justify-content: flex-start; overflow-x: auto; overscroll-behavior-x: contain; scrollbar-width: none; padding: 3px; margin: -3px; } .ctl::-webkit-scrollbar { display: none; } .ctl::after { content: ''; flex: 0 0 3px; } .ctl > :global(*) { flex: 0 0 auto; } }
</style>
