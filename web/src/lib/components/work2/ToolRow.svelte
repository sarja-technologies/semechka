<script lang="ts">
  // One tool call as a single line (what it did, who did it, how it ended, how long it took) that opens to the arguments,
  // the output and the file diff. Output the stream did not carry is fetched once from /tool_calls/{id}/result on opening.
  import Icon from '$lib/components/Icon.svelte';
  import DiffView from './DiffView.svelte';
  import Markdown from '$lib/components/Markdown.svelte';
  import { documentMarkdown, plainTitle, splitReadResult } from '$lib/mdfix';
  import StatusMark from './StatusMark.svelte';
  import { toolResult, errMsg } from '$lib/work2/client';
  import { duration, execOutput, MAIN_ARG } from '$lib/work2/format';
  import { confirmation, CUT_TEXT, hiddenArgs, listArg, parseGetResult, parseWaitFor, personArgs, summaryLabel } from '$lib/work2/toolText';
  import { artifactName } from '$lib/work2/sidebar.ts';
  import type { ToolView } from '$lib/work2/fold';
  let { t, who = '', onterminal }: { t: ToolView; who?: string; onterminal?: () => void } = $props();

  let open = $state(false);
  const running = $derived(t.status === 'running' || t.status === 'approved');
  const icon = $derived(iconFor(t));
  function iconFor(x: ToolView) {
    const n = x.tool.toLowerCase();
    if (x.effect === 'exec' || x.effect === 'install' || /exec|shell|command|python|bash|run/.test(n)) return 'terminal';
    if (x.effect?.startsWith('browser') || /browser|goto|click/.test(n)) return 'globe';
    if (/search|fetch|url|web|academic|pdf/.test(n)) return 'search';
    if (x.effect === 'orchestrate' || /spawn|agent|wait|plan|message/.test(n)) return 'network';
    if (x.effect === 'propose' || x.effect === 'record' || /memory|decision|finding/.test(n)) return 'knowledge';
    return 'file';
  }
  const isExec = $derived(icon === 'terminal');
  // the argument the title already shows is not listed again (a command, a path, a URL)
  // orchestration calls do not list their internal IDs and task keys (toolText.ts)
  // (a title holds 80 characters at most of what an agent wrote: a longer text is listed, so that all of it can be read)
  const inTitle = (k: string, v: unknown) => k === MAIN_ARG[t.tool] && t.title.length < 120 && !(personArgs(t.tool, t.args ?? {}).includes(k) && String(v).trim().length > 80);
  const args = $derived(t.args && typeof t.args === 'object' ? Object.entries(t.args).filter(([k, v]) => v !== undefined && v !== null && v !== '' && !hiddenArgs(t.tool).includes(k) && !inTitle(k, v)) : []);
  // a finished call reads as what it did (the server's summary); a running one as what it is doing
  // (for calls about other agents the summary is only an internal ID or key, so the title stays)
  const OWN = ['spawn_agent', 'wait_for', 'get_result', 'message_agent', 'cancel_agent'];
  const path = $derived(typeof t.args?.path === 'string' ? t.args.path : null);
  const label = $derived(!running && t.summary && !OWN.includes(t.tool) ? summaryLabel(t.tool, t.summary, (x) => artifactName(x, path)) : t.title || t.tool);
  const argText = (v: unknown) => (typeof v === 'string' ? v : JSON.stringify(v, null, 2));
  // a Markdown file that the call wrote or read: its text is shown as the document, not as raw marks (diffs and commands stay as they are)
  // edit_file is never shown as a document: its old and new text stay exactly as the call had them
  const mdFile = $derived(!isExec && t.tool !== 'edit_file' && !t.diff?.unified && Object.values(t.args ?? {}).some((v) => typeof v === 'string' && /\.(md|markdown)$/i.test(v.trim())));
  const CONTENT = ['content', 'text', 'body', 'new_content', 'new_text'];
  // the people text of this call (a helper's brief, a message, a result, a report body) is Markdown too (toolText.ts)
  const people = $derived(personArgs(t.tool, t.args ?? {}));
  const isMd = (k: string, v: unknown) => typeof v === 'string' && (people.includes(k) || (mdFile && CONTENT.includes(k)));

  let full = $state<string | null>(null), loading = $state(false), loadErr = $state('');
  async function toggle() {
    open = !open;
    if (open && !t.output && full === null && !running && !['denied', 'cancelled', 'awaiting_approval'].includes(t.status)) {
      loading = true; loadErr = '';
      try { const r = await toolResult(t.id); const c = r.output ?? r.content ?? ''; full = isExec ? execOutput(c).output : c; } catch (e) { loadErr = errMsg(e); full = ''; } finally { loading = false; }
    }
  }
  const output = $derived.by(() => {
    const raw = t.output || full || '';
    if (!raw) return '';
    return isExec && !running ? execOutput(raw).output : raw;
  });
  // wait_for and get_result read as their parts (title, status, body); anything else, or a running call, stays in the output box
  const waited = $derived(!running && t.tool === 'wait_for' && output ? parseWaitFor(output) : null);
  const got = $derived(!running && t.tool === 'get_result' && output ? parseGetResult(output) : null);
  const said = $derived(!running && output ? confirmation(t.tool, output) : null);
  // read_file answers with a header line and, for a long file, a note that more can be read: those are plain text, and only
  // the file's own lines are shown as the document (splitReadResult in mdfix.ts)
  const readParts = $derived(t.tool === 'read_file' && mdFile && output ? splitReadResult(output) : null);
  let pre: HTMLPreElement | undefined = $state();
  $effect(() => { void output; if (pre && running) pre.scrollTop = pre.scrollHeight; });
</script>

<div class="tr" class:open data-tool={t.tool} data-status={t.status} data-call={t.id}>
  <button type="button" class="line" aria-expanded={open} onclick={toggle}>
    <span class="chev" class:shut={!open} aria-hidden="true"><Icon name="chevdown" size={12} /></span>
    <span class="ic" aria-hidden="true"><Icon name={icon} size={14} /></span>
    <span class="ttl" title={label}>{label}</span>
    {#if who}<span class="who">{who}</span>{/if}
    {#if t.seconds != null && t.seconds >= 1 && !running}<span class="sec">{duration(t.seconds * 1000)}</span>{/if}
    <StatusMark status={t.status} bare={t.status === 'succeeded'} />
  </button>
  {#if open}
    <div class="body">
      {#if t.summary && label !== t.title}<p class="sum">{t.title}</p>{/if}
      {#if args.length}
        <dl class="args">{#each args as [k, v] (k)}{@const items = listArg(t.tool, k, v)}<dt>{k}</dt><dd>{#if items}{#each items as it, i (i)}
              <section class="part">
                {#if it.title}<h4 class="pt">{plainTitle(it.title)}</h4>{/if}
                {#if it.after.length}<p class="tiny muted note">Starts after: {it.after.map((x) => plainTitle(x)).join(', ')}</p>{/if}
                <div class="md"><Markdown text={it.body} /></div>
              </section>{/each}{:else if isMd(k, v)}<div class="md"><Markdown text={people.includes(k) ? (v as string) : documentMarkdown(v as string)} /></div>{:else}<pre>{argText(v)}</pre>{/if}</dd>{/each}</dl>
      {/if}
      {#if t.risk}<p class="risk"><Icon name="warn" size={13} /> {t.risk}</p>{/if}
      {#if loading}<p class="tiny muted" role="status">Loading the result…</p>{/if}
      {#if loadErr}<p class="tiny err">{loadErr}</p>{/if}
      {#if readParts && !running}
        {#if readParts.head}<p class="tiny muted read-head">{readParts.head}</p>{/if}
        <div class="md"><Markdown text={documentMarkdown(readParts.body)} /></div>
        {#if readParts.tail}<p class="tiny muted read-head">{readParts.tail}</p>{/if}
      {:else if waited}
        {#each waited.parts as p, i (i)}
          <section class="part">
            <div class="ph"><h4 class="pt">{plainTitle(p.title)}</h4><StatusMark status={p.partial && p.status === 'succeeded' ? 'partial_success' : p.status} /></div>
            {#if p.body}<div class="md"><Markdown text={p.body} /></div>{/if}
            {#if p.cut}<p class="tiny muted note">{CUT_TEXT}</p>{/if}
          </section>
        {/each}
        {#if waited.timedOut}<p class="tiny muted note">The wait timed out. Agents that hadn't finished kept running.</p>{/if}
        {#if waited.note}<p class="tiny muted note">{waited.note}</p>{/if}
      {:else if got}
        <div class="ph"><StatusMark status={got.status} /></div>
        {#if got.body}<div class="md"><Markdown text={got.body} /></div>{/if}
      {:else if said}
        <p class="tiny muted note">{said}</p>
      {:else if output || running}
        <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
        <pre class="term" bind:this={pre} role="region" tabindex="0" aria-label={`Output of ${t.title || t.tool}`}>{output || 'No output yet.'}</pre>
      {/if}
      {#if t.exit_code != null && t.exit_code !== 0}<p class="tiny err">Exit code {t.exit_code}</p>{/if}
      {#if t.error}<p class="small err">{t.error}</p>{/if}
      {#if t.diff?.unified}<DiffView unified={t.diff.unified} path={t.diff.path ?? ''} />{/if}
      {#if isExec && onterminal}<button type="button" class="linkish tiny" onclick={onterminal}>Open in Terminal</button>{/if}
    </div>
  {/if}
</div>

<style>
  .md { position: relative; margin: 4px 0; font-size: 14px; min-width: 0; max-height: 360px; overflow: auto; overscroll-behavior: contain; }
  .tr { margin: 0 0 2px; }
  .note { margin: 0; }
  .part { display: grid; gap: 4px; min-width: 0; }
  .ph { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 10px; font-size: 13px; min-width: 0; }
  .pt { margin: 0; font-size: 14px; font-weight: 600; color: var(--fg); min-width: 0; overflow-wrap: anywhere; }
  .line { all: unset; box-sizing: border-box; display: flex; align-items: center; gap: 7px; width: 100%; min-height: 28px; padding: 0 6px; border-radius: var(--radius-sm); cursor: pointer; color: var(--fg-2); font-size: 13px; }
  .line:hover { background: var(--hover); color: var(--fg); } .line:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .chev { display: grid; color: var(--fg-muted); transition: transform var(--fast) var(--ease); } .chev.shut { transform: rotate(-90deg); }
  .ic { display: grid; color: var(--fg-muted); }
  .ttl { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .who { color: var(--fg-muted); font-size: 12px; white-space: nowrap; }
  .sec { color: var(--fg-muted); font-size: 12px; font-variant-numeric: tabular-nums; white-space: nowrap; }
  .body { display: grid; gap: 8px; padding: 4px 6px 10px 39px; min-width: 0; }
  .sum { margin: 0; font-size: 13px; color: var(--fg-2); }
  .args { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: 2px 10px; margin: 0; font-size: 12px; }
  .args dt { color: var(--fg-muted); font-family: var(--mono); }
  .args dd { margin: 0; min-width: 0; }
  .args pre { margin: 0; font: 12px/1.5 var(--mono); white-space: pre-wrap; overflow-wrap: anywhere; max-height: 180px; overflow: auto; }
  .term { margin: 0; background: var(--m-stage); color: #e6e6e6; border-radius: var(--radius-sm); padding: 8px 10px; font: 12px/1.55 var(--mono); overflow: auto; max-height: 300px; white-space: pre-wrap; overflow-wrap: anywhere; }
  .term:focus-visible { outline: 2px solid var(--accent); }
  .risk { margin: 0; font-size: 12px; color: var(--fg-2); display: flex; gap: 6px; align-items: center; }
  .risk :global(svg) { color: var(--warn); flex: none; }
  .linkish { justify-self: start; }
  @media (pointer: coarse) { .line { min-height: 40px; } }
</style>
