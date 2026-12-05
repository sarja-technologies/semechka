<script lang="ts">
  // The scrolling conversation. Only the newest slice of a long thread is in the page; earlier messages load when the
  // reader scrolls up (keeping their place). While a reply arrives the view follows it, unless the reader scrolled away.
  import { onMount, tick, type Snippet } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import StreamText from '$lib/components/StreamText.svelte';
  import UserText from '$lib/components/UserText.svelte';
  import Sources from '$lib/components/Sources.svelte';
  import CopyAndSpeed from '$lib/components/CopyAndSpeed.svelte';
  import Message from './Message.svelte';
  import Thinking from './Thinking.svelte';
  import ModelIcon from './ModelIcon.svelte';
  import type { Thread, Msg, MsgActions } from '$lib/chat/thread.svelte';
  import { activityText } from '$lib/chat/websearch.svelte';
  import { follow as followBox, type Follow } from '$lib/work2/follow';

  let { thread, labelFor, act, canBranch, techOn, showSources, selected = null, highlightMsgId = null, empty, modelState }:
    { modelState?: (id: string | undefined) => string | null | undefined; thread: Thread; labelFor: (m: { model: string | null }) => string; act: MsgActions; canBranch: boolean; techOn: boolean; showSources: boolean;
      selected?: string | null; highlightMsgId?: string | null; empty: Snippet } = $props();

  let scroller: HTMLDivElement | undefined = $state(), inner: HTMLDivElement | undefined = $state(), top: HTMLDivElement | undefined = $state();
  // keeps the newest message in view while the reply grows (work2/follow.ts, shared with Work); only the reader's own upward scroll stops it
  let fw: Follow | null = null;
  let away = $state(false);
  const live = $derived(thread.live);
  const shown = $derived.by<Msg[]>(() => {
    const l = thread.live;
    if (!l || !l.anchor || l.mode === 'send') return thread.messages;
    const i = thread.messages.findIndex((m) => m.id === l.anchor);
    return i >= 0 ? thread.messages.slice(0, i) : thread.messages;
  });
  const lastAssistant = $derived([...thread.messages].reverse().find((m) => m.role === 'assistant'));

  // the jump control shows when the reader has scrolled away from the newest message
  function updateAway() { away = !!fw && !fw.following && (thread.messages.length > 0 || !!live); }
  /** Instant: the view goes to the end and follows from then on. */
  export function toBottom() {
    if (!fw) return;
    fw.stick(); away = false;
  }

  // Growth (a streamed block, a picture finishing, an image loading, the message box or the window changing size) keeps the
  // view at the end while it follows. Older messages keep their place: the reader scrolled up to them, which stopped following.
  onMount(() => {
    if (scroller && inner) {
      fw = followBox(scroller, inner);
      // added after the follower's own listener, so it reads the follower's new state
      scroller.addEventListener('scroll', updateAway, { passive: true });
    }
    const io = new IntersectionObserver((es) => { if (es.some((e) => e.isIntersecting)) older(); }, { root: scroller, rootMargin: '400px 0px 0px 0px' });
    if (top) io.observe(top);
    return () => {
      io.disconnect();
      fw?.destroy(); fw = null;
      scroller?.removeEventListener('scroll', updateAway);
    };
  });

  let activeHighlight = $state<string | null>(null);
  let hlTimer: ReturnType<typeof setTimeout> | undefined;
  let seen = '';
  let seenHl = '';
  function focusHighlighted(mid: string): boolean {
    if (!scroller) return false;
    const esc = typeof CSS !== 'undefined' && typeof CSS.escape === 'function' ? CSS.escape(mid) : mid.replace(/"/g, '\\"');
    const el = scroller.querySelector<HTMLElement>(`[data-msg="${esc}"]`);
    if (!el) return false;
    fw?.pause();
    updateAway();
    el.scrollIntoView({ behavior: 'smooth', block: 'center' });
    activeHighlight = mid;
    clearTimeout(hlTimer);
    hlTimer = setTimeout(() => { if (activeHighlight === mid) activeHighlight = null; }, 3500);
    return true;
  }

  // A newly opened conversation starts at its end, unless a deep link (?m=<id>) targets a specific message.
  $effect(() => {
    const key = `${thread.id}:${thread.loading}`;
    const hl = highlightMsgId;
    const hlKey = hl ? `${thread.id}:${hl}` : '';
    if (thread.loading) return;
    if (hl && hlKey !== seenHl) {
      seen = key;
      seenHl = hlKey;
      tick().then(() => { if (!focusHighlighted(hl)) toBottom(); });
      return;
    }
    if (key !== seen) {
      seen = key;
      if (!hl) tick().then(() => toBottom());
    }
  });
  // Sending always brings the end into view.
  $effect(() => { if (live && live.status === 'sending') tick().then(() => toBottom()); });
  $effect(() => () => clearTimeout(hlTimer));

  async function older() {
    if (!scroller || !thread.hasMore || thread.loadingOlder) return;
    const wasFollowing = !!fw?.following;
    fw?.pause();   // held while the older messages are added: following must not pull the view back down
    const h0 = scroller.scrollHeight, t0 = scroller.scrollTop;
    const n = await thread.loadOlder();
    if (!n) { if (wasFollowing) fw?.stick(); return; }
    await tick();
    scroller.scrollTop = t0 + (scroller.scrollHeight - h0); // the same message stays under the reader's eyes
  }
  // why a reply has not started: its place in the queue, or the engine finishing replies on another chat model
  const queueText = (q: any) => q.reason === 'engine_busy' ? 'Waiting for the engine to finish another reply'
    : q.reason === 'model_switch' ? 'Waiting for replies from another model to finish'
    : `In queue, position ${q.position}`;
  const loadingText = (l: { elapsed: number }) => `Starting ${live?.model || 'model'}…${l.elapsed >= 1 ? ` (${Math.round(l.elapsed)} s)` : ''}`;
  // what a Yaob system reports it is doing before it writes (searching the web, reading what it found)
  const activity = $derived(live && !live.text ? activityText(live.activity) : '');
  const statusText = $derived(live ? (live.status === 'stopping' ? 'Stopping' : live.queue ? queueText(live.queue) : live.loading ? loadingText(live.loading) : live.status === 'sending' ? 'Sending' : activity ? activity : live.text ? 'Assistant is writing' : 'Assistant is replying') : thread.outcome);
  const liveWord = $derived(!live ? '' : live.queue ? queueText(live.queue) : live.status === 'sending' ? 'Waiting for the model' : live.status === 'stopping' ? 'Stopping' : live.loading ? loadingText(live.loading) : activity ? activity : live.text ? '' : live.reasoning ? 'Thinking' : 'Waiting for the first words');
  const liveKnown = $derived((live?.sources ?? []).filter((x: any) => !x.url));
  const liveCited = $derived((live?.sources ?? []).filter((x: any) => !!x.url));
</script>

<!-- One announcement per reply, never per token: screen readers hear that a reply started and how it ended. -->
<div class="tv">
<div class="sr-only" role="status" aria-live="polite" data-chat-status>{statusText}</div>
<div class="scroll" bind:this={scroller} data-chat-scroll data-total={thread.total} tabindex="-1" aria-label="Messages">
  <div class="col" bind:this={inner}>
    <div bind:this={top} class="top" aria-hidden={!thread.hasMore}>
      {#if thread.hasMore}
        <button class="btn ghost sm" onclick={older} disabled={thread.loadingOlder}>{thread.loadingOlder ? 'Loading earlier messages…' : `Show earlier messages (${thread.total - thread.messages.length} more)`}</button>
      {/if}
    </div>

    {#if thread.loading}<p class="muted" role="status">Loading conversation…</p>
    {:else if thread.error}<div class="notice bad" role="alert"><div>{thread.error} <a href="/chat">Start a new conversation</a></div></div>
    {:else if !shown.length && !live}{@render empty()}{/if}

    {#each shown as m (m.id)}
      <Message {m} label={labelFor(m)} busy={thread.busy} {canBranch} canRegenerate={canBranch && (!m.local || m.id === lastAssistant?.id)} {techOn} {showSources}
        selected={selected === m.id || activeHighlight === m.id} {act} thinking={thread.thoughts[m.id]} thinkOpen={!!thread.thinkOpen[m.id]} onthink={(o) => (thread.thinkOpen[m.id] = o)} />
    {/each}

    {#if live}
      {#if live.mode !== 'regenerate' && (live.userText || live.userAttachments.length)}
        <article class="msg user pending" aria-label="You">
          <div class="body">
            {#if live.userAttachments.length}<div class="tiny muted">{live.userAttachments.length} attachment{live.userAttachments.length === 1 ? '' : 's'}</div>{/if}
            {#if live.userText}<div class="bubble"><UserText text={live.userText} /></div><div class="acts"><CopyAndSpeed text={live.userText} label="Copy message" /></div>{/if}
          </div>
        </article>
      {/if}
      <article class="msg assistant" aria-label={live.model} aria-busy="true">
        <div class="who">
          <ModelIcon icon={act.icon(null)} label={live.model} size={20} /><span>{labelFor({ model: live.model })}</span>
          {#if liveWord}<span class="state"><span class="dot" aria-hidden="true"></span>{liveWord}</span>{/if}
        </div>
        {#if live.loading}<p class="small muted" data-testid="model-loading">This model was not in memory, so it is being started. The first reply after that takes up to about a minute; later ones are quick.</p>{/if}
        {#if live.queue}<p class="small muted">{live.queue.running} of {live.queue.limit} reply slot{live.queue.limit === 1 ? '' : 's'} in use; {live.queue.waiting} waiting. Your request starts when it reaches the front. Stop leaves the queue.</p>{/if}
        {#if showSources && (liveKnown.length || live.skipped)}<Sources sources={liveKnown} skipped={live.skipped ?? 0} />{/if}
        {#if live.trimmed}<p class="tiny muted"><Icon name="info" size={13} /> The {live.trimmed} oldest message{live.trimmed === 1 ? '' : 's'} did not fit in this model's context window and {live.trimmed === 1 ? 'is' : 'are'} left out of this reply.</p>{/if}
        {#if live.reasoning}<Thinking text={live.reasoning} live expanded={!!thread.thinkOpen.live} ontoggle={(o) => (thread.thinkOpen.live = o)} />{/if}
        {#if live.text}<StreamText text={live.text} />{/if}
        {#if showSources && liveCited.length}<Sources sources={liveCited} kind="web" />{/if}
      </article>
    {/if}
    {#if thread.sendError}<div class="notice bad" role="alert"><div>{thread.sendError}</div></div>{/if}
  </div>
</div>
{#if away}
  <button class="btn sm jump" onclick={() => toBottom()} aria-label="Jump to the latest message"><Icon name="chevdown" size={15} /> Latest</button>
{/if}
</div>

<style>
  .tv { flex: 1; min-height: 0; display: flex; flex-direction: column; position: relative; }
  .scroll { flex: 1; overflow-y: auto; min-height: 0; overscroll-behavior: contain; position: relative; outline: none; }
  .col { max-width: var(--msg-w); margin: 0 auto; padding: 16px 24px 24px; width: 100%; min-height: 100%; display: flex; flex-direction: column; box-sizing: border-box; }
  .top { min-height: 1px; display: flex; justify-content: center; margin-bottom: 8px; }
  .msg { margin: 0 0 20px; display: flex; flex-direction: column; }
  .msg.user { align-items: flex-start; }
  :global([data-align='right']) .msg.user { align-items: flex-end; }
  .msg.user .body { max-width: min(85%, 72ch); display: grid; gap: 4px; }
  .bubble { white-space: pre-wrap; overflow-wrap: anywhere; background: var(--user-msg-bg); border-radius: var(--radius); padding: 8px 14px; }
  .pending { opacity: 0.8; }
  .acts { display: flex; min-height: 28px; }
  .who { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; font-size: 13px; font-weight: 600; }
  .state { display: inline-flex; align-items: center; gap: 6px; font-weight: 400; color: var(--fg-muted); }
  .dot { width: 6px; height: 6px; border-radius: 50%; background: var(--accent); }
  @media (prefers-reduced-motion: no-preference) { .dot { animation: pulse 1.1s ease-in-out infinite; } @keyframes pulse { 50% { opacity: 0.25; } } }
  .jump { position: absolute; left: 50%; transform: translateX(-50%); bottom: 12px; box-shadow: var(--shadow); border-radius: 999px; z-index: 5; }
  .col :global(.msg.sel .body) { outline: 2px solid var(--accent); outline-offset: 6px; border-radius: var(--radius-sm); background: color-mix(in srgb, var(--accent) 6%, transparent); transition: background-color 240ms var(--ease), outline-color 240ms var(--ease); }
  @media (max-width: 719px) { .col { padding: 12px 12px 16px; } }
</style>
