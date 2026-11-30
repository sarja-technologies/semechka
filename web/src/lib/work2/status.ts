// The words a Work state is shown with, everywhere: the conversation, the agent lists, the sidebar and the composer. Icons and
// colours only add to these words, so a state never depends on its shape or colour. Pure: no DOM and no imports, so both
// `node --test` and format.ts load it (format.ts takes its labels from here; there is no second table).

export const STATE_WORDS: Record<string, string> = {
  running: 'Running', planning: 'Planning', planned: 'Plan ready', wrapping_up: 'Finishing', queued: 'Queued', pending: 'Pending',
  ready: 'Ready', requested: 'Starting', approved: 'Approved', retry_wait: 'Retrying soon',
  waiting_approval: 'Needs approval', awaiting_approval: 'Needs approval', waiting_children: 'Waiting for its agents',
  waiting_input: 'Waiting for you', paused: 'Paused', interrupted: 'Interrupted, resuming', cancelling: 'Stopping',
  succeeded: 'Done', partial_success: 'Partly done', failed: 'Failed', denied: 'Denied', blocked: 'Blocked', skipped: 'Skipped',
  cancelled: 'Stopped'
};

/** The word for a state. A state with no word shows its own name (underscores as spaces); no state shows 'Unknown'. */
export function stateWord(status: string | null | undefined): string {
  if (!status) return 'Unknown';
  return STATE_WORDS[status] ?? status.replace(/_/g, ' ');
}

// ---- what a status looks like: one colour meaning and one shape per status (agent 7) ---------------------------------------
// Colour means: blue = working (the agent or its tool is doing something now); amber = needs the person or is partly done;
// green = done; red = failed (only a failure, never a refusal or a stop); neutral = anything else. The shape is always there
// too, so no status is told apart by colour alone. A status with no entry here is neutral with its own name.
export type Tone = 'run' | 'warn' | 'ok' | 'bad' | 'idle';
/** A shape: a CSS shape (dot, ring, half) or one of the icon set's names. */
export type Shape = 'dot' | 'ring' | 'half' | string;
export const STATE_LOOK: Record<string, { tone: Tone; icon: Shape }> = {
  running: { tone: 'run', icon: 'dot' }, planning: { tone: 'run', icon: 'list' }, wrapping_up: { tone: 'run', icon: 'refresh' },
  approved: { tone: 'run', icon: 'play' },
  waiting_approval: { tone: 'warn', icon: 'warn' }, awaiting_approval: { tone: 'warn', icon: 'warn' }, waiting_input: { tone: 'warn', icon: 'user' },
  planned: { tone: 'warn', icon: 'approve' }, partial_success: { tone: 'warn', icon: 'half' },
  succeeded: { tone: 'ok', icon: 'check' },
  failed: { tone: 'bad', icon: 'x' },
  queued: { tone: 'idle', icon: 'menu' }, pending: { tone: 'idle', icon: 'history' }, ready: { tone: 'idle', icon: 'chevron' },
  requested: { tone: 'idle', icon: 'send' }, retry_wait: { tone: 'idle', icon: 'undo' }, waiting_children: { tone: 'idle', icon: 'network' },
  paused: { tone: 'idle', icon: 'pause' }, interrupted: { tone: 'idle', icon: 'stepback' }, cancelling: { tone: 'idle', icon: 'more' },
  cancelled: { tone: 'idle', icon: 'stop' }, denied: { tone: 'idle', icon: 'shield' }, blocked: { tone: 'warn', icon: 'lock' },
  skipped: { tone: 'idle', icon: 'stepfwd' }
};
/** The tone and shape of a status. An unknown status is neutral, with the default ring. */
export function stateLook(status: string | null | undefined): { tone: Tone; icon: Shape } {
  return (status && STATE_LOOK[status]) || { tone: 'idle', icon: 'ring' };
}
