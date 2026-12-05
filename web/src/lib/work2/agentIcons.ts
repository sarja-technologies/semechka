// Deterministic geometric glyphs & DESIGN.md-compliant hues for Work subagents.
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
    path: 'M8 1.5v13M2.4 4.75l11.2 6.5M13.6 4.75l-11.2 6.5'
  },
  {
    key: 1,
    name: 'diamond',
    color: 'var(--info)',
    path: 'M8 1.5L14.5 8 8 14.5 1.5 8z'
  },
  {
    key: 2,
    name: 'spark',
    color: '#C25238',
    path: 'M8 1.5l1.9 4.6 4.6 1.9-4.6 1.9L8 14.5 6.1 9.9 1.5 8l4.6-1.9z'
  },
  {
    key: 3,
    name: 'hex',
    color: 'var(--accent)',
    path: 'M8 1.5l5.6 3.25v6.5L8 14.5 2.4 11.25v-6.5z'
  },
  {
    key: 4,
    name: 'orbit',
    color: 'var(--warn)',
    path: 'M8 2.5a5.5 5.5 0 100 11 5.5 5.5 0 100-11zM8 6a2 2 0 100 4 2 2 0 100-4z'
  },
  {
    key: 5,
    name: 'prism',
    color: '#2E7D6B',
    path: 'M8 2L14 13H2zM8 2v11'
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
