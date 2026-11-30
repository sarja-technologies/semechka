<script lang="ts">
  // The Work composer: the same box, round buttons and rhythm as Chat's composer, without its media machinery.
  // Text, files (to this conversation or to the knowledge), the chips the page passes in (project, model),
  // and send. While a run works, a message can be read at the next step, wait for the run to end, interrupt it or redirect it (the
  // choice appears once there is something to send), and Stop ends the run.
  // Enter sends, Shift+Enter is a new line, Esc leaves the box (it never stops a run: that is the Stop button).
  import { tick, type Snippet } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import type { Delivery } from '$lib/work2/types';
  import { bytes } from '$lib/work2/format';

  type Staged = { file: File; to: 'conversation' | 'knowledge' };
  let { busy = false, stopping = false, disabled = false, why = '', placeholder = '', knowledgeLabel = 'knowledge', controls, onsend, onstop }:
    { busy?: boolean; stopping?: boolean; disabled?: boolean; why?: string; placeholder?: string; knowledgeLabel?: string; controls?: Snippet;
      onsend: (text: string, kind: Delivery, files: Staged[]) => Promise<boolean>; onstop?: () => void } = $props();

  let text = $state(''), files = $state<Staged[]>([]), kind = $state<Delivery>('message'), sending = $state(false);
  let ta: HTMLTextAreaElement | undefined = $state(), picker: HTMLInputElement | undefined = $state();
  let menu = $state<'attach' | 'kind' | null>(null), pickTo: Staged['to'] = 'conversation';
  export function focus() { ta?.focus(); }
  export function setText(t: string) { text = t; tick().then(grow); ta?.focus(); }

  const KIND: Record<Delivery, [string, string]> = {
    message: ['Next step', 'Read as soon as the current step ends.'],
    queue: ['Queue', 'Starts a new run when this one ends.'],
    interrupt: ['Interrupt', 'Stops the current step and reads your message now.'],
    redirect: ['Redirect', 'Stops the current steps and makes a new plan from your message.']
  };
  // each choice of when a message is read has its icon in its menu
  const KIND_ICON: Record<Delivery, string> = { message: 'arrowup', queue: 'list', interrupt: 'stop', redirect: 'branch' };
  const canSend = $derived(!!text.trim() && !disabled && !sending);
  /** a menu's first option takes the focus when it opens; Escape closes it and gives the focus back to its button */
  function focusFirst(node: HTMLElement) { node.querySelector<HTMLElement>('[role="menuitem"], [role="menuitemradio"]')?.focus(); }
  function menuKey(e: KeyboardEvent) {
    if (e.key !== 'Escape') return;
    e.preventDefault(); e.stopPropagation();
    const wrap = (e.currentTarget as HTMLElement).closest('.pop-wrap');
    menu = null;
    tick().then(() => wrap?.querySelector<HTMLElement>('.wc-trig')?.focus());
  }
  async function send() {
    if (!canSend) return;
    sending = true;
    const t = text, f = files, k = busy ? kind : 'message';
    text = ''; files = []; await tick(); grow();
    const ok = await onsend(t, k, f);
    sending = false;
    if (!ok) { text = t; files = f; await tick(); grow(); }
    else kind = 'message';
    ta?.focus();
  }
  function key(e: KeyboardEvent) {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
    else if (e.key === 'Escape') { e.preventDefault(); if (menu) menu = null; else ta?.blur(); }
  }
  function grow() { if (!ta) return; ta.style.height = 'auto'; ta.style.height = `${Math.min(ta.scrollHeight, 280)}px`; }
  function choose(to: Staged['to']) { pickTo = to; menu = null; picker?.click(); }
  /* a mouse wheel moves a row of chips that runs past the box sideways; the menus inside the row scroll as usual */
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
  function onDrop(e: DragEvent) {
    if (!e.dataTransfer?.files?.length || disabled) return;
    e.preventDefault();
    files = [...files, ...[...e.dataTransfer.files].map((file) => ({ file, to: 'conversation' as const }))];
  }
  function outside(e: MouseEvent) { if (menu && !(e.target as HTMLElement).closest('.wc-pop, .wc-trig')) menu = null; }
</script>

<svelte:window onclick={outside} />
<!-- svelte-ignore a11y_no_static_element_interactions -->
<div class="wc" ondragover={(e) => { if (e.dataTransfer?.types.includes('Files')) e.preventDefault(); }} ondrop={onDrop}>
  <div class="box" class:off={disabled}>
    {#if files.length}
      <ul class="tray" aria-label="Files to send">
        {#each files as s, i (i)}
          <li class="fc"><Icon name="file" size={14} /><span class="fn" title={s.file.name}>{s.file.name}</span><span class="tiny muted">{bytes(s.file.size)}, {s.to === 'knowledge' ? knowledgeLabel : 'this conversation'}</span>
            <button type="button" class="x" aria-label={`Remove ${s.file.name}`} onclick={() => (files = files.filter((_, j) => j !== i))}><Icon name="x" size={13} /></button></li>
        {/each}
      </ul>
    {/if}
    <label class="sr-only" for="wk-msg">Message</label>
    <textarea id="wk-msg" bind:this={ta} bind:value={text} rows="1" oninput={grow} onkeydown={key} {disabled}
      placeholder={disabled ? why : placeholder || (busy ? 'Send a message' : 'Describe the work')}></textarea>
    <div class="bar">
      <span class="pop-wrap">
        <button type="button" class="round wc-trig" aria-label="Add files" aria-haspopup="menu" aria-expanded={menu === 'attach'} disabled={disabled} onclick={() => (menu = menu === 'attach' ? null : 'attach')} title="Add files"><Icon name="plus" size={18} /></button>
        {#if menu === 'attach'}
          <div class="wc-pop up" role="menu" tabindex="-1" use:focusFirst onkeydown={menuKey}>
            <button role="menuitem" onclick={() => choose('conversation')}><Icon name="attach" size={15} /><span>Attach to this conversation<small>Copied into the workspace for this work</small></span></button>
            <button role="menuitem" onclick={() => choose('knowledge')}><Icon name="knowledge" size={15} /><span>Add to {knowledgeLabel}<small>Kept and searched in later conversations too</small></span></button>
          </div>
        {/if}
      </span>
      <input bind:this={picker} type="file" multiple hidden onchange={picked} aria-label="Choose files" />
      <div class="ctl" onwheel={wheel}>{@render controls?.()}</div>
      <span class="acts">
      {#if busy}
        {#if text.trim() || kind !== 'message'}<span class="pop-wrap">
          <button type="button" class="chipb wc-trig" aria-haspopup="menu" aria-expanded={menu === 'kind'} onclick={() => (menu = menu === 'kind' ? null : 'kind')} title={KIND[kind][1]} data-testid="delivery">
            {KIND[kind][0]}<Icon name="chevdown" size={13} /></button>
          {#if menu === 'kind'}
            <div class="wc-pop up right" role="menu" tabindex="-1" aria-label="When your message is read" use:focusFirst onkeydown={menuKey}>
              {#each Object.entries(KIND) as [k, [l, h]] (k)}
                <button role="menuitemradio" aria-checked={kind === k} onclick={() => { kind = k as Delivery; menu = null; ta?.focus(); }}>
                  <span class="ck">{#if kind === k}<Icon name="check" size={14} />{/if}</span><Icon name={KIND_ICON[k as Delivery]} size={15} /><span>{l}<small>{h}</small></span></button>
              {/each}
            </div>
          {/if}
        </span>{/if}
        <button type="button" class="round stop" onclick={onstop} disabled={stopping} aria-label="Stop the run" title={stopping ? 'Stopping' : 'Stop the run and all its agents'}><Icon name="stop" size={15} /></button>
      {/if}
      <button type="button" class="round send" onclick={send} disabled={!canSend} aria-label="Send" title={disabled ? why : 'Send (Enter)'}><Icon name="arrowup" size={18} /></button>
      </span>
    </div>
  </div>
</div>

<style>
  .wc { width: 100%; container: wc / inline-size; }
  .box { position: relative; background: var(--composer-bg); border: 1px solid var(--border); border-radius: var(--radius-composer); box-shadow: var(--shadow-sm); padding: 10px 10px 8px 14px; display: grid; gap: 6px; transition: border-color var(--fast) var(--ease); }
  .box:focus-within { border-color: var(--border-strong); box-shadow: var(--shadow-sm), 0 0 0 1px var(--border-strong); }
  .box.off { opacity: 0.7; }
  textarea { all: unset; box-sizing: border-box; width: 100%; min-height: 24px; max-height: 280px; overflow-y: auto; font: inherit; font-size: 15px; line-height: 1.5; color: var(--fg); white-space: pre-wrap; overflow-wrap: anywhere; padding: 2px 0; }
  textarea::placeholder { color: var(--fg-muted); }
  .bar { display: flex; flex-wrap: nowrap; align-items: center; gap: 6px; min-width: 0; margin-left: -4px; }
  .ctl { position: relative; flex: 1 1 0; display: flex; align-items: center; gap: 4px; min-width: 0; overscroll-behavior: contain; }
  .acts { display: flex; align-items: center; gap: 6px; margin-left: auto; flex: none; }
  .round { all: unset; box-sizing: border-box; flex: none; width: 32px; height: 32px; border-radius: 50%; display: grid; place-items: center; cursor: pointer; color: var(--fg-2); border: 1px solid var(--border); background: var(--composer-bg); }
  .round:hover:not(:disabled) { background: var(--hover); color: var(--fg); }
  .round:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
  .round:disabled { opacity: 0.45; cursor: not-allowed; }
  .send { background: var(--btn-primary-bg); color: var(--btn-primary-fg); border-color: var(--btn-primary-bg); }
  .send:hover:not(:disabled) { background: color-mix(in srgb, var(--btn-primary-bg) 88%, var(--bg)); color: var(--btn-primary-fg); }
  .stop { color: var(--fg); }
  .chipb { all: unset; box-sizing: border-box; display: inline-flex; align-items: center; gap: 4px; height: 28px; padding: 0 10px; border-radius: 999px; font-size: 13px; color: var(--fg-2); cursor: pointer; background: var(--bg-2); white-space: nowrap; }
  .chipb:hover { color: var(--fg); background: var(--hover); } .chipb:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
  .pop-wrap { position: relative; display: inline-flex; }
  .wc-pop { position: absolute; z-index: 40; left: 0; bottom: calc(100% + 6px); min-width: 260px; max-width: min(340px, 86vw); padding: 4px; background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius-menu); box-shadow: var(--shadow); display: grid; }
  .wc-pop.right { left: auto; right: 0; }
  .wc-pop button { all: unset; box-sizing: border-box; display: flex; gap: 8px; align-items: flex-start; padding: 7px 10px; border-radius: var(--radius-sm); cursor: pointer; font-size: 14px; color: var(--fg); }
  .wc-pop button :global(svg) { flex: none; margin-top: 2px; color: var(--fg-muted); }
  .wc-pop button:hover, .wc-pop button:focus-visible { background: var(--hover); outline: none; }
  .wc-pop small { display: block; font-size: 12px; color: var(--fg-muted); }
  .ck { width: 14px; flex: none; display: grid; margin-top: 2px; }
  .tray { list-style: none; margin: 0; padding: 0; display: flex; flex-wrap: wrap; gap: 6px; }
  .fc { display: inline-flex; align-items: center; gap: 6px; max-width: 100%; padding: 3px 4px 3px 8px; border-radius: var(--radius-sm); background: var(--bg-2); font-size: 13px; }
  .fn { max-width: 22ch; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .x { all: unset; display: grid; place-items: center; width: 22px; height: 22px; border-radius: 6px; cursor: pointer; color: var(--fg-muted); }
  .x:hover { background: var(--hover); color: var(--fg); } .x:focus-visible { outline: 2px solid var(--accent); }
  @media (pointer: coarse) { .round { width: 40px; height: 40px; } .chipb { height: 36px; } }
  /* phones: the + and the buttons keep their place; the chips stay in the same line and swipe sideways, each keeping its label */
  /* in a narrow box the row is the scrolling box: it is not the box a menu is placed in (static), so no menu is cut off by it */
  @container wc (max-width: 560px) { .ctl { position: static; flex-wrap: nowrap; overflow-x: auto; overscroll-behavior-x: contain; scrollbar-width: none; padding: 3px; margin: -3px; } .ctl::-webkit-scrollbar { display: none; } .ctl::after { content: ''; flex: 0 0 3px; } .ctl > :global(*) { flex: 0 0 auto; } }
</style>
