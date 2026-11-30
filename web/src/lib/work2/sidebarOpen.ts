// Which row of Work's left sidebar looks open. Only one row may: the running agent's row (under "Running agents") while that
// agent's chat is open in the main column, otherwise the open conversation's own row. Pure: no DOM and no imports, so
// `node --test` loads it.

export type ListedRun = { conversation_id: string; agents?: { id: string }[] };

/** True when the open agent is one of the running agents listed for the open conversation (its row is the one that looks open). */
export function agentRowOpen(runs: ListedRun[], activeId: string | null, agent: string | null): boolean {
  if (!activeId || !agent) return false;
  return runs.some((r) => r.conversation_id === activeId && (r.agents ?? []).some((a) => a.id === agent));
}

/** True when a conversation's own row looks open: it is the open conversation and no agent row is open. */
export function chatRowOpen(cid: string, runs: ListedRun[], activeId: string | null, agent: string | null): boolean {
  return cid === activeId && !agentRowOpen(runs, activeId, agent);
}
