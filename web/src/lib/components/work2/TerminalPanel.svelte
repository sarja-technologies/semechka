<script lang="ts">
  // What ran in the workspace: the agents' commands (their exec tool calls, output as it streamed) and commands the person
  // runs here. Honest about what it is: one command at a time in the workspace sandbox, not an interactive terminal.
  import { tick } from 'svelte';
  import Icon from '$lib/components/Icon.svelte';
  import StatusMark from './StatusMark.svelte';
  import { agentName, leadId, type RunFold } from '$lib/work2/fold';
  import { duration, when } from '$lib/work2/format';
  import { cancelCommand, execsFor, forget, runCommand } from '$lib/work2/term.svelte';
  import { toolResult, type WsOwner } from '$lib/work2/client';
  import { execOutput } from '$lib/work2/format';

  let { owner, runs }: { owner: WsOwner; runs: RunFold[] } = $props();
  const EXEC = /^(exec|shell|bash|run|run_command|run_python|terminal|command)$/i;
  type Entry = { key: string; who: string; command: string; status: string; exit?: number | null; output: string; error?: string; at: number; seconds?: number; mine?: string; agent?: boolean };
  // an agent's command streams its output only while the page watches that agent; a finished one's output is its saved
  // result (GET /tool_calls/{id}/result), read once
  let saved = $state<Record<string, { output: string; exit: number | null }>>({});
  const asked = new Set<string>();
  const entries = $derived.by<Entry[]>(() => {
    const out: Entry[] = [];
    for (const f of runs) {
      const lead = leadId(f);
      for (const t of Object.values(f.tools)) {
        if (!EXEC.test(t.tool)) continue;
        const a = t.agent_id ? f.agents[t.agent_id] : null;
        out.push({ key: t.id, who: !a || a.id === lead ? 'Orchestrator' : agentName(a), command: String(t.args?.command ?? t.args?.cmd ?? t.args?.shell ?? t.title), status: t.status,
          exit: t.exit_code ?? saved[t.id]?.exit, output: t.output || saved[t.id]?.output || '', error: t.error, at: t.ts ?? 0, seconds: t.seconds, agent: true });
      }
    }
    for (const x of execsFor(owner)) out.push({ key: x.id, who: 'You', command: x.command, status: x.state === 'done' ? (x.exit_code ? 'failed' : 'succeeded') : x.state === 'starting' ? 'running' : x.state,
      exit: x.exit_code, output: x.output, error: x.error, at: x.started, seconds: x.ended ? x.ended - x.started : undefined, mine: x.state === 'running' ? x.id : undefined });
    return out.sort((a, b) => a.at - b.at);
  });
  $effect(() => {
    for (const e of entries) {
      if (!e.agent || e.output || asked.has(e.key) || !['succeeded', 'failed'].includes(e.status)) continue;
      asked.add(e.key);
      toolResult(e.key).then((r) => { saved[e.key] = execOutput(String(r.content ?? r.output ?? '')); }).catch(() => { /* the row keeps saying there is no output */ });
    }
  });
  let open = $state<Record<string, boolean>>({});
  const isOpen = (e: Entry) => open[e.key] ?? (e.status === 'running' || e.key === entries[entries.length - 1]?.key);

  const where = $derived('project' in owner ? "this project's workspace" : "this chat's workspace");
  let cmd = $state(''), sending = $state(false), end: HTMLDivElement | undefined = $state(), input: HTMLInputElement | undefined = $state();
  const history = $derived(execsFor(owner).map((x) => x.command));
  let hi = -1;
  // the page follows the output while the person is at the bottom of the panel, and jumps to it after a command they ran
  function follow(force = false) {
    const box = end?.closest('.body') as HTMLElement | null | undefined;
    // only the panel's own box scrolls: scrollIntoView would also move the boxes around it, and so the whole page
    if (box && (force || box.scrollHeight - box.scrollTop - box.clientHeight < 80)) box.scrollTop = box.scrollHeight;
  }
  async function run() {
    const c = cmd.trim(); if (!c || sending) return;
    sending = true; cmd = ''; hi = -1;
    await runCommand(owner, c);
    sending = false;
    await tick(); follow(true); input?.focus();
  }
  function key(e: KeyboardEvent) {
    if (e.key === 'Enter') { e.preventDefault(); run(); }
    else if (e.key === 'ArrowUp' && history.length) { e.preventDefault(); hi = hi < 0 ? history.length - 1 : Math.max(0, hi - 1); cmd = history[hi]; }
    else if (e.key === 'ArrowDown' && hi >= 0) { e.preventDefault(); hi = hi + 1 >= history.length ? -1 : hi + 1; cmd = hi < 0 ? '' : history[hi]; }
  }
  $effect(() => { void entries.length; tick().then(() => follow()); });
</script>

<div class="tp">
  <p class="what tiny muted">Each command runs once in {where} and shows its output. This is not an interactive terminal: commands that wait for input or draw full-screen will not work.</p>
  <div class="list" role="log" aria-label="Commands and output" aria-live="polite">
    {#if !entries.length}<p class="small muted pad">Commands the agents run, and commands you run below, appear here with their output.</p>{/if}
    {#each entries as e (e.key)}
      <div class="ex" data-testid="exec">
        <button class="hd" aria-expanded={isOpen(e)} onclick={() => (open[e.key] = !isOpen(e))}>
          <span class="chev" class:shut={!isOpen(e)}><Icon name="chevdown" size={12} /></span>
          <code class="cmd">{e.command}</code>
          <span class="who">{e.who}</span>
          <StatusMark status={e.status} bare />
        </button>
        {#if isOpen(e)}
          <pre class="term">{e.output || (e.status === 'running' ? '' : 'No output.')}{#if e.status === 'running'}<span class="cur" aria-hidden="true"></span>{/if}</pre>
          <div class="ft tiny muted">
            {#if e.exit != null}<span>Exit code {e.exit}</span>{/if}
            {#if e.seconds != null}<span>{duration(e.seconds * 1000)}</span>{/if}
            {#if e.at}<span>{when(e.at)}</span>{/if}
            {#if e.error}<span class="err">{e.error}</span>{/if}
            {#if e.mine}<button class="btn ghost sm" onclick={() => cancelCommand(e.mine!)}><Icon name="stop" size={12} /> Stop command</button>{/if}
          </div>
        {/if}
      </div>
    {/each}
    <div bind:this={end} aria-hidden="true"></div>
  </div>
  <form class="in" onsubmit={(e) => { e.preventDefault(); run(); }}>
    <label class="sr-only" for="wk-cmd">Command to run in the workspace</label>
    <span class="pr" aria-hidden="true">$</span>
    <input id="wk-cmd" bind:this={input} bind:value={cmd} onkeydown={key} autocomplete="off" spellcheck="false" placeholder="Run a command" />
    <button class="btn sm" type="submit" disabled={!cmd.trim() || sending}>Run</button>
    {#if execsFor(owner).some((x) => x.state !== 'running' && x.state !== 'starting')}<button class="btn ghost sm" type="button" onclick={() => forget(owner)} title="Remove your finished commands from this list">Clear mine</button>{/if}
  </form>
</div>

<style>
  .tp { display: flex; flex-direction: column; }
  .what { margin: 8px 12px 4px; }
  .pad { margin: 8px 4px; }
  .list { position: relative; padding: 4px 8px 8px; display: grid; align-content: start; gap: 4px; }
  .ex { min-width: 0; }
  .hd { all: unset; box-sizing: border-box; display: flex; align-items: center; gap: 6px; width: 100%; min-height: 28px; padding: 0 6px; border-radius: var(--radius-sm); cursor: pointer; }
  .hd:hover { background: var(--hover); } .hd:focus-visible { outline: 2px solid var(--accent); outline-offset: -2px; }
  .chev { display: grid; color: var(--fg-muted); transition: transform var(--fast) var(--ease); } .chev.shut { transform: rotate(-90deg); }
  .cmd { flex: 1; min-width: 0; font: 12.5px var(--mono); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--fg); background: none; }
  .who { font-size: 12px; color: var(--fg-muted); flex: none; }
  .term { margin: 2px 0 0; padding: 8px 10px; background: var(--m-stage); color: #e6e6e6; border-radius: var(--radius-sm); font: 12px/1.5 var(--mono); white-space: pre-wrap; overflow-wrap: anywhere; }
  .cur { display: inline-block; width: 7px; height: 13px; vertical-align: text-bottom; background: #e6e6e6; opacity: 0.7; }
  .ft { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 12px; padding: 4px 6px 6px; }
  .in { position: sticky; bottom: 0; z-index: 1; display: flex; align-items: center; gap: 6px; padding: 8px; border-top: 1px solid var(--border); background: var(--bg); }
  .pr { font: 13px var(--mono); color: var(--fg-muted); padding-left: 4px; }
  .in input { flex: 1; min-width: 0; height: 30px; box-sizing: border-box; border: 1px solid var(--border); border-radius: var(--radius-sm); background: var(--card-bg); color: var(--fg); font: 13px var(--mono); padding: 0 8px; }
  .in input:focus-visible { outline: 2px solid var(--accent); outline-offset: -1px; border-color: transparent; }
</style>
