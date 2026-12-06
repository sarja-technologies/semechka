// Deterministic geometric glyphs & DESIGN.md-compliant hues for Work subagents (24x24 viewBox, 1.75 stroke).
export type AgentGlyph = {
  key: number;
  name: string;
  color: string;
  path: string;
};

export const AGENT_GLYPHS: AgentGlyph[] = [
  {
    key: 0,
    name: 'asterisk',
    color: 'var(--success)',
    path: 'M12 3v18M4.2 7.5l15.6 9M19.8 7.5l-15.6 9'
  },
  {
    key: 1,
    name: 'diamond',
    color: 'var(--info)',
    path: 'M12 3l9 9-9 9-9-9z'
  },
  {
    key: 2,
    name: 'compass',
    color: '#C25238',
    path: 'M12 3l2.6 6.4L21 12l-6.4 2.6L12 21l-2.6-6.4L3 12l6.4-2.6z'
  },
  {
    key: 3,
    name: 'hex',
    color: 'var(--accent)',
    path: 'M12 3l7.8 4.5v9L12 21l-7.8-4.5v-9z'
  },
  {
    key: 4,
    name: 'target',
    color: 'var(--warn)',
    path: 'M12 3.5a8.5 8.5 0 100 17 8.5 8.5 0 100-17zM12 8.5a3.5 3.5 0 100 7 3.5 3.5 0 100-7z'
  },
  {
    key: 5,
    name: 'prism',
    color: '#2E7D6B',
    path: 'M12 3.5l8.5 16h-17zM12 3.5v16'
  }
];

export function glyphIndex(agentId?: string | null, explicitKey?: number | null): number {
  if (typeof explicitKey === 'number' && Number.isFinite(explicitKey)) {
    return ((Math.trunc(explicitKey) % AGENT_GLYPHS.length) + AGENT_GLYPHS.length) % AGENT_GLYPHS.length;
  }
  const s = agentId ?? '';
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) >>> 0;
  return h % AGENT_GLYPHS.length;
}

export function glyphFor(agentId?: string | null, explicitKey?: number | null): AgentGlyph {
  return AGENT_GLYPHS[glyphIndex(agentId, explicitKey)];
}
