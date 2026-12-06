# Semechka Iconography & Menu Primitives

## Grid, Stroke & Rendering Contract
- **Canvas & viewBox**: Every first-party SVG icon in [`Icon.svelte`](../web/src/lib/components/Icon.svelte), [`AgentIcon.svelte`](../web/src/lib/components/work2/AgentIcon.svelte), and [`ModelIcon.svelte`](../web/src/lib/components/chat/ModelIcon.svelte) uses a uniform **`24×24`** `viewBox="0 0 24 24"`.
- **Stroke weight**: `stroke-width="1.75"`, `stroke-linecap="round"`, `stroke-linejoin="round"`, `fill="none"` (unless `filled={true}` is passed to `Icon.svelte`).
- **Color**: Icons inherit `currentColor` (`var(--fg)`, `var(--fg-2)`, `var(--fg-muted)`, or semantic status tokens `--info`, `--success`, `--warn`, `--danger`).
- **Accessibility**: Decorative icons adjacent to text set `aria-hidden="true"`; standalone icon-only controls pass `label` or set `aria-label` on the parent button.
- **No decorative emojis**: Product UI never uses Unicode emoji characters (`U+1F300–U+1FAFF`, etc.) or banned iconography terms (`sparkle`, `sparkles`, `orb`, `glow`).

## Naming & Semantic Distinction
- **`cog` vs `sliders`**: `cog` is reserved for Settings & System Administration (`/admin/access`). `sliders` is reserved for Parameters, Density, Display Arrangements, and Experiments.
- **`chart` vs `usage`**: `chart` is a line/area trend chart for deliverables and analytics; `usage` is a bar chart for quotas and resource usage.
- **Deliverable & file icons**:
  - `markdown`: `.md` / `.markdown` documents
  - `html` / `globe-code`: `.html` / `.htm` web documents
  - `report`: structured reports
  - `filezip`: `.zip`, `.tar`, `.gz`, `.7z` archive files and ZIP exports (distinct from `archive` storage boxes and `history`)
  - `spreadsheet`, `presentation`, `pdf`, `code`, `image`, `video`, `audio`, `folder`, `file`
- **Execution & navigation**: `hardstop`, `regenerate`, `bot`, `project`, `logout`, `chevup`, `chevdown`, `chevleft`, `chevron`.

## Helper Functions
- [`fileIcon(path, kind, mime)`](../web/src/lib/work2/format.ts): maps workspace files and directories to `Icon.svelte` names.
- [`iconOfArtifact(artifact)`](../web/src/lib/work2/format.ts): maps `ArtifactRec.kind` (`chart`, `report`, `presentation`, `spreadsheet`, `html`, media) and falls back to `fileIcon`.
- [`glyphFor(agentId, iconKey)`](../web/src/lib/work2/agentIcons.ts): deterministic `24×24` geometric subagent glyphs (`asterisk`, `diamond`, `compass`, `hex`, `target`, `prism`) rendered by `AgentIcon.svelte`.
- [`StatusMark.svelte`](../web/src/lib/components/work2/StatusMark.svelte): canonical status indicator pairing color, shape/icon (`work2/status.ts`), and text label (`pill` mode for compact agent cards).

## Model & Developer Logo Policy (`NOTICE.md`)
- Administrator-uploaded model/developer icons (`/api/assets/...`) take precedence.
- Bundled third-party developer logos in [`web/static/model-logos/`](../web/static/model-logos/NOTICE.md) are restricted strictly to marks whose owners' published terms permit nominative identification without prior approval.
- For all other providers (including Yaob, Cloud/OpenAI-compatible, Anthropic-style, Google, Meta, Microsoft, NVIDIA, Ai2, Trinodal, etc.) and generic local models, [`ModelIcon.svelte`](../web/src/lib/components/chat/ModelIcon.svelte) renders original, license-free `24×24` geometric SVG emblems or monogram tiles inline — never embedding unauthorized vendor trademarks.

## Shared UI Primitives
- [`Popover.svelte`](../web/src/lib/components/ui/Popover.svelte): viewport-clamped floating surface (`--card-bg`, `1px solid var(--border)`, `--radius-menu`, `--shadow`, zero `backdrop-filter`) with auto `up`/`down` flip, `Escape` & outside `pointerdown` dismissal, and focus restoration.
- [`Menu.svelte`](../web/src/lib/components/ui/Menu.svelte): accessible menu (`ArrowUp`/`ArrowDown`/`Home`/`End`/`Escape`/`Tab`) with uniform `34px` (`28px` compact) rows.
- [`Select.svelte`](../web/src/lib/components/ui/Select.svelte): token-styled custom dropdown replacing native `<select>` elements with keyboard navigation and optional search filtering.
