# 02 - Semechka Chat design system and reusable components

Scope: Chat is the visual and UX benchmark for the new Work. Read-only investigation of `/home/dembele/Documents/GitHub/semechka-work2` (branch `feature/work-overhaul`, = production 0.21.0). All paths below are relative to that worktree unless absolute. Nothing was built, installed or run; `web/node_modules` does not exist in this checkout.

Evidence level: everything below was read from source. Visuals were checked from existing PNGs (see section 10). Nothing was verified in a running app by me. Anything not read is marked UNVERIFIED.

---

## 1. Stack and project organisation

| Item | Fact | Source |
|---|---|---|
| Framework | Svelte 5.57.2 (runes: `$state`, `$derived`, `$effect`, `$props`, `$bindable`, snippets), SvelteKit 3.1.0, Vite 8.3.5, TypeScript 5.9 | `web/package.json`, `web/pnpm-lock.yaml` |
| Adapter / rendering | `adapter-static` with `fallback: 'index.html'` (pure SPA); `ssr = false`, `prerender = false`, `trailingSlash = 'never'` | `web/vite.config.ts`, `web/src/routes/+layout.ts` |
| Runtime deps (only 6) | `marked@18.1.1`, `dompurify@3.4.17`, `highlight.js@11.12.0` (core + 12 languages), `three@0.172.0` (GLB viewer), `@fontsource/ibm-plex-sans`, `@fontsource/ibm-plex-mono` | `web/package.json` |
| Dev deps | `@playwright/test ^1.64.1`, `@axe-core/playwright`, `svelte-check`, `@types/three` | same |
| Not present | No UI kit, no Tailwind, no icon package, no chart lib, no xterm.js, no Monaco/CodeMirror, no mermaid, no KaTeX, no split-pane lib, no virtualised list lib, no state lib (module-level `$state` objects/classes are the stores) | package.json |
| Test scripts | `pnpm test` = `node --test` on pure-TS tests in `src/lib/{work,workmode,media,editor,studio/inspector,imajutsu,admin,chat}/*.test.ts`; `pnpm e2e` = Playwright (system Chrome) | package.json |
| Styling approach | Hand-written CSS: one global `src/app.css` (192 lines, utility classes `.btn .input .chip .panel .notice .row .stack .kv .prose table.t` etc.) plus scoped `<style>` per component using CSS variables. No CSS framework. | `web/src/app.css` |

Route organisation (`web/src/routes`):
- `+layout.svelte` (root): boots `loadPublic()` then `loadMe()`, redirects to `/login?next=` when signed out, handles offline banner, mounts `<Toasts/>`, skip link.
- `(app)/+layout.svelte` (signed-in shell, 90 lines): `.app` flex row = optional `Sidebar` + `.col` (`AppHeader`, `<main id="main">`, `BottomNav`, optional footer); also mounts global `Palette` and `MediaViewer`. Sidebar is shown only on `/chat*` (`hasSidebar`), collapse state in `localStorage['sem.sidebar']`, width in `sem.sidebar.w`. Global keys: `Ctrl/Cmd+Shift+O` new chat, `Ctrl/Cmd+Shift+S` toggle sidebar, `/` focus search, `g c`/`g a`/`g u` chords.
- `(app)/chat/[[id]]/+page.svelte`: just `<ChatView/>`.
- `(app)/work/+page.svelte`, `(app)/code`, `(app)/workspaces`: all three are redirect stubs (`/chat?mode=work` or `/chat`). There is no standalone Work route today.
- Other `(app)` pages: `library`, `knowledge` (183 lines), `agents` (= "Assistants", 118 lines), `usage`, `help`, `account`, `experimental/*`, `image`, `video`, `imajutsu`, `openjutsu`, `editor`, `studio3d`, `organisation/[oid]/*`, `unavailable/[mode]`.
- `admin/*` (own layout, 20+ pages), `login signup verify setup reset forgot`.

Primary nav is data-driven from `/api/me` `ui` (`web/src/lib/nav.ts`): `ALL` = Chat + Experiments only (`PrimaryId = 'chat' | 'experimental'`); secondary pages (library, knowledge, agents, usage, help) live in the account menu and the command palette. Drift: DESIGN.md says header shows "Chat, Experiments"; the staging screenshot `~/.cache/claude-tmp/web-dev/shots/wd/w4-approval.png` shows Chat / Images / Videos / Experimental tabs, so that screenshot is older than 0.21 nav (UNVERIFIED which is live).

Adding a Work route means: add an entry to `ALL` in `nav.ts` (and the `PrimaryId` union and the `on` map in `primaryNav`), add a route folder, extend `hasSidebar` logic in `(app)/+layout.svelte`, and add `Palette` sources in `palette.svelte.ts`.

---

## 2. Design contract and tokens

### 2.1 Governing documents
- `DESIGN.md` (120 lines) is the contract: "a well-made instrument, not a landing page". Bans: purple/violet/indigo, gradients of any kind, glass/blur, glow, 3D blobs, sparkle/orb icons, emoji as icons, fake gauges, invented numbers, confetti, parallax, staggered fade-in. Accent is only for the one primary action per view, links, focus rings, active nav. Charts/status use semantic colour plus a label or shape.
- `scripts/design-lint.sh` greps `web/src` for `gradient(`, `backdrop-filter`, purple/violet/etc keywords, `sparkle|orb|glow`, hex colours in hue 250-335, emoji, and checks `web/src/lib/theme/tokens.json` equals `backend/semechka/theme/tokens.json`. Note: the lint also bans the word `glow`/`orb`/`gradient(` in comments and code, so Work code must avoid them (e.g. `Thinking.svelte` uses `mask-image: linear-gradient(...)` at line ~46 - the lint matches `gradient(`; either it carries a `design-lint:allow` marker or lint would fail: UNVERIFIED which).
- `docs/DESIGN_REVIEW.md` (138 lines): three review passes. Pass 2 = 77 Playwright tests (wizard, auth, chat 10, outage, admin 16, palette 6, a11y 18, viewports 13, smoke). Pass 3 (0.4.0) redesign reviewed against real servers, Chrome screenshots at 375/768/1280/1920, light and dark; Firefox ran tests only. A screen reader was never run.
- Hard gates in DESIGN.md: WCAG 2.2 AA, contrast 4.5:1 text / 3:1 UI, 24 px min target (they use 32+; 44 px on `pointer: coarse`), reflow to 320 px, skip link, live regions, dialogs trap focus, reduced motion.

### 2.2 Themes and the mechanism
Four themes: Light, Dark, Graphite (dark grey), organisation Custom (separate light and dark variants), plus "Match device".
- Source of truth: `backend/semechka/theme/tokens.json`, copied byte-identical to `web/src/lib/theme/tokens.json` (keys: `schema, note, groups, tokens, contrast, presets, typography`). 27 tokens in 6 groups, 23 contrast pairs, three presets.
- Runtime: `web/src/lib/theme/theme.ts`
  - `resolve(choice, bundle, personal)` (line 25) decides which preset/variant.
  - `writeTokens(el, values, variant, bundle)` (line 39) writes each `--<token>` to `el.style`, plus `color-scheme`, `--shadow`, `--shadow-sm`, `--font`, `--font-size`, `--radius`, `--radius-sm`, `--sidebar-w`, `--msg-w`.
  - `applyTheme(...)` (line 57) calls the above on `document.documentElement` and sets `data-theme`, `data-variant`, `data-density`, `data-align` (user bubble side), updates `<meta name=theme-color>`.
  - `session.svelte.ts` `refreshTheme()` is called after `loadPublic`/`loadMe` and on `prefers-color-scheme` change.
  - `setCustomCss()` injects admin-validated CSS into `#sem-custom-css` for chat pages only (removed on `/account`, admin and sign-in). New Work pages will inherit this, so selectors must stay stable.
- `app.css` lines 6-37 hold static first-paint values (Light, and Dark when `prefers-color-scheme: dark` with no `data-theme`).
- Components never hard-code colours; they use only the variables. Exceptions are the media/terminal surfaces below.

### 2.3 Token values (from `tokens.json`/DESIGN.md)

| token | Light | Dark | Graphite |
|---|---|---|---|
| `--brand` / `--btn-primary-bg` | #1F1F1F | #ECECEC | #E6E8E4 |
| `--accent` / `--link` | #0B6E69 (teal) | #6CC3B9 | #7CC9BF |
| `--bg` | #FAFAF9 | #191919 | #24282A |
| `--bg-2` | #F1F1F0 | #222222 | #2B3032 |
| `--sidebar-bg` | #F3F3F2 | #151515 | #1F2325 |
| `--composer-bg` | #FFFFFF | #232323 | #2E3335 |
| `--card-bg` | #FFFFFF | #212121 | #2C3133 |
| `--user-msg-bg` | #EEEEEC | #2B2B2B | #353B3D |
| `--fg` / `--fg-muted` | #171717 / #5E5E5E | #ECECEC / #9C9C9C | #E8EAE6 / #A9B0AD |
| `--border` / `--border-strong` | #E5E5E3 / #8A8A87 | #2D2D2D / #6B6B6B | #3D4345 / #737A7D |
| `--success` / `--warn` / `--danger` / `--info` | #23744F / #875A0F / #BC3631 / #36698A | #55C595 / #D9A441 / #EF6D67 / #7DB3D4 | #5CC99A / #DCAA4A / #F38E8A / #84B9D9 |

Other token ids in the file: `brand-2`, `header-bg`, `assistant-msg-bg` (same as `--bg` so replies are unboxed), `fg-2`, `hover`, `selected`, `btn-bg`, `btn-fg`, `btn-primary-fg`.

Derived (in `app.css` lines 39-54, not in tokens.json):
- Aliases: `--surface = --card-bg`, `--surface-2 = --bg-2`, `--accent-soft = --selected`, `--accent-fg = --btn-primary-fg`.
- Soft status tints: `--danger-soft|--success-soft|--warn-soft|--info-soft = color-mix(in srgb, <status> 10%, var(--card-bg))`.
- Shape: `--radius: 10px` (admin 0-16), `--radius-sm: 8px` (= 0.75 radius, min 2), `--radius-chip: 999px`, `--radius-menu: radius+2`, `--radius-composer: radius*2`.
- Type: `--font` = `system-ui...` (admin may choose IBM Plex Sans / humanist / serif; stacks in `tokens.json` `typography.fonts`), `--mono: 'IBM Plex Mono', ui-monospace, 'SFMono-Regular', Menlo, monospace`, `--font-size: 14px` (admin-settable). Body line-height 1.5; headings 1.25, weight 600, tracking -0.01em. h1 22 / h2 17 / h3 15 / h4 14. Scale in DESIGN.md: 12/13/14/16/20/28 (28 = empty-chat welcome, weight 400).
- Space: `--s1..--s7 = 4/8/12/16/24/32/48`, `--pad: 16px`, `--row: 36px` (comfortable) / 30px (`[data-density=compact]`), `--side-row: 32px` / 28px.
- Layout vars: `--rail: 232px`, `--sidebar-w: 260px` (user override `--sidebar-user-w`), `--header-h: 48px`, `--msg-w: 768px` (640 narrow / 1000 wide admin setting).
- Motion: `--ease: cubic-bezier(0.2,0,0,1)`, `--fast: 120ms`, `--medium: 180ms`; `prefers-reduced-motion: reduce` kills all animation and transition globally (`app.css` line ~168). Classes `.fade`, `.pop-in`.
- Media/stage tokens (`app.css` ~178-190): `--m-ring: var(--info)`, `--m-ring-soft`, `--m-card`, `--m-stage: #0c0d0e`, `--m-chrome`, `--m-chrome-fg/-muted/-line`, `--m-radius: 12px`. `--m-stage` is the near-black terminal/viewer surface used by `ToolCard`'s `.term`. These are the only fixed (non-theme) dark colours.
- Shadows: `--shadow` (floating: menus/dialogs) and `--shadow-sm` (composer, buttons), set per variant.
- Syntax highlighting: only 4 rules in `app.css` (`.hljs-keyword/-built_in = accent bold`, `.hljs-string/-attr/-number = success`, `.hljs-comment = muted italic`, `.hljs-title/-function = info`). Theme-aware by construction; no separate highlight stylesheet.

### 2.4 Global classes to reuse (app.css)
`.btn` (+ `.primary .danger .danger.solid .ghost .sm .icon`), `.input` (also `select.input`, `textarea.input`), `.field` / `.label` / `.hint` / `.err`, `.chip` (+ `.ok .warn .bad .info`), `.panel` (+ `.panel-h`, `.panel-b`), `.notice` (+ `.info .warn .bad .ok`), `.tablewrap` + `table.t` (sticky header, `.num` mono right-aligned), `.row`, `.stack`, `.grow`, `.spacer`, `.kv` (definition grid), `.prose` (markdown), `.mono`, `.muted`, `.small`, `.tiny`, `.sr-only`, `.skip`, `.linkish`, `kbd`. Focus ring is global: `:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px }`. Inputs use `--border-strong` (3:1 boundary requirement).

---

## 3. Layout patterns and breakpoints

- Shell: sidebar (full height, left) + column (slim 40-48 px `AppHeader`, scrolling `<main>`). `100dvh` flex; `main` is `overflow:auto; display:flex; flex-direction:column`.
- Sidebar: default 260 px (`--sidebar-w`), user-resizable 220-420 px via a 6 px pointer-capture grip with `role="separator"`, `aria-valuenow`, keyboard resize (`resizeKey`), persisted to `localStorage['sem.sidebar.w']` as `--sidebar-user-w` (`Sidebar.svelte` lines 119-135, 226). Below 900 px it becomes a fixed sheet (`min(320px, 88vw)`, scrim, `translateX` transition).
- Conversation column: `.col { max-width: var(--msg-w) (768); margin: 0 auto; padding: 16px 24px 24px }` in `ThreadView.svelte`; composer dock is the same max width (`ChatView.svelte` `.dock > * { max-width: var(--msg-w) }`), padding `0 24px 14px` (8px on phones).
- Technical-details side drawer: `grid-template-columns: minmax(0,1fr) 300px`; below 1100 px it becomes a fixed bottom sheet (`max-height: 45vh`). This is the only existing "right panel" pattern in Chat.
- Breakpoints actually used (count of `max-width` media queries in src): 560 (23x, small forms), 899 (18x, sidebar to sheet, mobile nav), 719 (17x, phone paddings), 1099/1100 (drawer), 1440 (9x), 720, 640, 860. Touch: `@media (pointer: coarse)` raises controls to 40-44 px.
- Phones: `BottomNav` bar replaces header tabs; sidebar is a sheet; model picker becomes a full-width row (<720 px).
- Messages: user bubble right-aligned (`[data-align='right']` set by theme bundle `user_align`), radius `calc(var(--radius)*1.8)`, bg `--user-msg-bg`, max `min(78%,72ch)`; assistant text unboxed with a `.who` header (ModelIcon 20 px + name 13 px/500). `content-visibility: auto; contain-intrinsic-size: auto 120px` on each `.msg` (Message.svelte line 112) for long threads.
- Composer: `.box` radius `--radius-composer`, bg `--composer-bg`, 1 px border + `--shadow-sm`; focus ring is the whole box (border to `--border-strong` + 1 px spread). Round 32 px icon buttons, pill segmented switches (`.ops`, `.opb`) on `--bg-2`.
- Pill segmented control (Chat | Work) lives in `.convbar` at the top of the conversation (`ChatView.svelte` lines ~159-168): `radiogroup` of two `role=radio` buttons, `--bg-2` track, active segment `--card-bg` + `--shadow-sm`, disabled while a reply is running.

---

## 4. Component inventory

Props are given as read from the `$props()` destructuring. Paths under `web/src/lib/components/`.

### 4.1 Shell and primitives (reuse verbatim)

| Component | Props / API | Notes |
|---|---|---|
| `Icon.svelte` (6.2 KB) | `{ name, size=18, label='' }` | 24x24 stroke path icons in a `P` record. Existing relevant names: `chat code image video cube audio knowledge agents usage help settings users shield cpu list grip plus phone trash edit globe stop send search check x chevron chevdown menu lock eye copy download refresh sun moon server key log palette info warn user history attach pin folder sidebar more library sliders upload workspaces context approve filter star arrowup pause play work crop rotate scissors`. Missing for Work: terminal, file/file-text, split/columns, browser/window, branch/tree (agent tree), clock/timer, bookmark, link/external, git/diff, panel-right, expand/collapse, drag handle(vertical), pdf. Add to the `P` map; keep stroke style (1.75). |
| `Modal.svelte` | `{ open=$bindable, title, children, footer?, wide=false }` | focus trap, Esc, restores focus to opener, scrim z90/dialog z91, 480 px (760 `wide`). Reuse for permission/profile dialogs. |
| `Menu.svelte` | `{ label, children: Snippet<[close]> }` | kebab ("more") button + menu with arrow-key nav. |
| `Toasts.svelte` + `toast.svelte.ts` | `toast(text, kind='ok'|'bad'|'info', ms=4500)` | polite live region, bottom-right, z200. |
| `Palette.svelte` + `palette.svelte.ts` | `registerSource({ id, commands?, search? })`, `openPalette()`, `Command = { id, group, label, hint?, keywords?, run }` | Ctrl/Cmd+K. Work should register a source (Go to profile/project, New work session, set permission mode). |
| `Wordmark.svelte` | `{ size, logo, fallback }` | org identity; never hard-code "Semechka" (DESIGN.md). |
| `BottomNav.svelte`, `AuthFrame.svelte`, `ExpBack.svelte`, `ProtectionPanel.svelte` | | not Work-relevant (BottomNav driven by `primaryNav`). |
| `ContextBar.svelte` | `{ assistantId=$bindable, collectionIds=$bindable, disabled, onchange }` | assistant + knowledge-collection chooser; precedent for "profile + knowledge" picking. Loads `/api/assistants`, `/api/knowledge/collections`. |
| `Markdown.svelte` | `{ text, cites=[] }` | uses `renderCached` + `linkCitations`; copy button delegated. |
| `StreamText.svelte` | `{ text }` | incremental markdown (see 6.2). |
| `Sources.svelte` | `{ sources, skipped=0, kind='knowledge'|'web' }` | `<details>` list; `web` kind renders numbered citations with site/date/snippet. See 4.4. |

### 4.2 Chat components (`chat/`)

| Component | Size | Props | Reuse verdict |
|---|---|---|---|
| `AppHeader.svelte` | 11.8 KB | `{ sidebar, collapsed, ontoggle, onnew, title }` | verbatim (nav tabs/account menu). Extend only via `nav.ts`. |
| `Sidebar.svelte` | 24.5 KB | `{ activeId, onnew, ondeleted, oncollapse }` | Pattern to copy for the Work sidebar (search, pinned, folders, date groups, kebab menu, context menu, infinite scroll via IntersectionObserver, resize grip). It is hard-wired to `list` store (`chat/store.svelte.ts`) and `/api/chat/*`, so it cannot be reused as-is for Profiles/Projects; fork its structure. |
| `ChatView.svelte` | 18.9 KB | `{ workspace='chat'|'code', base='/chat' }` | Host of the Chat|Work switch. Work pane is mounted lazily, then kept (`workSeen`), hidden with `.pane.off { display:none }`. Mode remembered per conversation in `localStorage['sem.mode.<id>']`. |
| `ThreadView.svelte` | 10.2 KB | `{ thread, labelFor, act, canBranch, techOn, showSources, selected, empty: Snippet, modelState }` | Scroll container with stick-to-bottom `ResizeObserver`, "Latest" jump button, older-message `IntersectionObserver` with scroll anchoring, `sr-only role=status` live region (one announcement per reply, not per token). Pattern to copy; coupled to `Thread`. |
| `Message.svelte` | 11 KB | `{ m, label, busy, canBranch, canRegenerate, techOn, showSources, selected, act, thinking, thinkOpen, onthink }` | Message anatomy (who header, body, hover-revealed action row, version arrows `1/2`, tok/s). Coupled to `Msg`. Copy styling. |
| `Composer.svelte` | **56 KB** (the biggest component) | `{ thread, workspace, assistantId=$bindable, collectionIds=$bindable, onsend(Turn), onstop, onctx, onprotect }`; exports `setOp prefer focus setText addFiles addAsset useSource setPreset current modelFor` | Contains attach tray, drop zone, op switch (Chat/Picture/Video), model chooser, web-search control, video settings, prompt history, ephemeral. Too entangled with media ops to reuse directly. The current Work pane re-implements a thin composer (see 4.5). Build a slimmer `WorkComposer` sharing the CSS (`.box`, `.round`, `.send`) and reuse `ModelChooser`, `MediaAttachmentTray`/`MediaDropzone`, `AttachMenu`. |
| `ModelChooser.svelte` | 19 KB | `{ catalog, op='text', value=$bindable, disabled, label='Model', needVision, placement='up'|'down' }` | Server-arranged catalog (`/api/models/catalog?operation=`): `sections`, `models`, `unusable`, `favourites`, `display.view`, per-model `label sub alias provider_label based_on real_id engine details icon state usable web_search`. Search, keyboard nav, favourites/arrange. Reuse verbatim once the catalog gains Work capability filters (see section 8). Currently `Operation = 'text'|'code'|'vision'|'image'|'video'` (`chat/store.svelte.ts`); there is no `'work'` operation, and the current Work pane uses a plain `<select>` fed by `gooseStatus().models` instead of this chooser. |
| `ModelIcon.svelte` | 2.3 KB | `{ icon, label, size=20 }` | uploaded asset, bundled logo (`static/model-logos/*.svg`, 11 files, `NOTICE.md`), or lettermark; reuse for agent identity in the agent tree. |
| `Thinking.svelte` | 4 KB | `{ text, live=false, expanded=false, ontoggle, label }` | Reasoning display (see 6.3). Reuse verbatim (already used by `WorkPane`). |
| `MediaCard.svelte` | 15 KB | job, kind | Picture/video job card. Reuse as artifact preview for generated media. |
| `WebSearchControl.svelte` | 5 KB | | auto/on/off web search preference (`PATCH /api/me {web_search}`); precedent for per-session tool toggles. |
| `PresetOptions`, `ProfileForm`, `VideoSettings` | | | media specific; not needed. (`ProfileForm` is OpenJutsu editing-profile form.) |

### 4.3 Work Mode components (`workmode/`, the current weak Work UI)

Total 6 components, 363 lines. They are the nearest thing to what Work needs and already follow Chat's visual language. State model: `lib/workmode/{client,store.svelte,fold,types}.ts`.

| Component | Props | Notes |
|---|---|---|
| `WorkPane.svelte` (174 lines) | `{ cid, ensure(), workable, why }`, exports `focus()` | Timeline + dock composer in one. Phases: loading / unavailable (plain-language reasons: `none/disabled/denied/not_ready/offline/error`) / ready. Status line with measured seconds ("Loading X into memory (n s)"). Select for model and for autonomy ("Ask before every action / Ask only for sensitive actions / Never asks first"). Esc cancels. Files toggle. Context usage "Context N of M". `Stop sandbox` link. Fixed to one conversation id. |
| `ToolCard.svelte` | `{ t: Item(k='tool') }` | collapsible; header = chevron + tool name (mono 12 px) + title (mono 13 px, ellipsis) + status (Running dot / Done check / Failed warn / Stopped). Running calls auto-open; finished fold to one line with a `peek` of the last output line. Body: command `<pre>`, terminal `<pre role=region tabindex=0>` on `--m-stage` (#0c0d0e), max-height 320 px, auto-scroll while running, and `DiffView`. |
| `ApprovalCard.svelte` | `{ a, ondecide(id, Decision), disabled }` | role=alert warn-tinted card: "The agent asks to use <tool> (extension)", the command `<pre>`, four buttons Allow once (primary) / Always allow / Deny / Always deny (ghost). Live countdown to auto-deny from `expires_at`. After decision collapses to a one-line result. Decisions: `allow_once allow_always deny deny_always`. |
| `ChangesCard.svelte` | `{ c: Item(k='files'), cid }` | "N files changed +a -d", file list with added/changed/deleted, lazy-loads the full diff from `/changes/<turn>`; handles truncation. |
| `DiffView.svelte` | `{ unified, path }` | unified diff, +/- shown as text and tinted with `--success-soft`/`--danger-soft`; `diffLines()` classifies lines. Max-height 360 px. |
| `FilesPanel.svelte` | `{ cid, refresh }` | flat directory browser of `/work`: folder rows, download links, "Add a file" upload. Not a tree; no preview; no editing; capped at 240 px max-height. |

Behaviour worth keeping (these are real, tested decisions): approval card never auto-allows; "no fake progress" status lines with measured wait; model-load honesty (25-90 s on the Spark); `end` items for Stopped / Interrupted-by-restart / max-steps.

### 4.4 Citations and sources (what exists)
- Inline `[n]` markers in rendered markdown become `<a class="cite">` chips via `linkCitations(html, cites)` (`markdown.ts` line 101), only when source n exists and URL is http(s); built with DOM nodes, skips `A CODE PRE KBD SAMP BUTTON`, aria-label `Source n: title`, title attribute = `title, site`. CSS `.prose a.cite` in `app.css`.
- `Sources.svelte`: `kind='web'` -> `<details data-testid=web-sources>` "N sources  site1, site2 and k more", ordered list `<li value=n>` with link (title/site), meta `site, date`, `title` attr = snippet. `kind='knowledge'` -> "Sources given to the model (N)" with passage excerpts and the honest note "Found by keyword match, not by meaning".
- Source object shape consumed: `{ n, url?, title?, site?, published?, snippet?, file?, chunk?, excerpt? }`. There is no provenance model (retrieved-at, tool call id, quote span, confidence, hash). The deep-research requirement "citations with provenance" needs new fields and UI (see section 9).
- Security posture of markdown: `marked` `gfm`, DOMPurify `USE_PROFILES: {html:true}`, `FORBID_TAGS: style form input img iframe`, `FORBID_ATTR: style`, raw model HTML rendered as escaped text (renderer `html()`), links forced `target=_blank rel="noopener noreferrer nofollow"`. Consequences for Work: images in model markdown are stripped (no `![]()` rendering), no tables styling beyond `.prose table`, no math, no diagrams, no task lists styling. Artifact/preview content therefore needs its own sandboxed viewer, not `Markdown.svelte`.

### 4.5 Media components that Work can borrow (`media/`)

| Component | Use in Work |
|---|---|
| `MediaViewer.svelte` (33 KB, mounted globally in `(app)/+layout.svelte`, driven by `lib/media/viewer.svelte.ts` `openViewer(asset, { siblings })`) | full-screen viewer for images/videos in file results; reuse verbatim for image/video artifacts. |
| `MediaAttachmentTray.svelte` (21 KB) + `lib/media/tray.svelte.ts` | attachment cards (reorder, remove, replace). Chat has `compact` mode (small square thumbs). Reuse the tray for Work uploads, but note it is image/video-centric: text/PDF/doc files render as a plain `.file` chip in `Message.svelte`. |
| `MediaDropzone.svelte` (57 lines) | drop target wrapper `{ onfiles, disabled, hint }`; reuse. |
| `AttachMenu.svelte`, `MediaAssetPicker.svelte` (library picker) | reuse for "add from Library". |
| `GlbViewer.svelte` (20 KB, three.js) | 3D artifact viewer, reuse as is. |
| `ToolResult.svelte` (97 lines) | job-following result renderer (picture on checkerboard, audio player, GLB viewer, video, download); the best existing "artifact renderer" template; polls `/api/media/jobs/<id>` every 1.5 s and pauses when `document.hidden`. |
| `VideoPreview`, `ImagePreview`, `MediaThumb`, `ImageUpscale` | media-specific. |
| `lib/components/admin/FileViewer.svelte` | modal preview of one stored file with audited download link; admin only. |

### 4.6 Other layout components with split / panel patterns
- `editor/Timeline.svelte`, `routes/(app)/editor/+page.svelte` (lines 351-360, 455-486): custom `.resizer` columns using pointer handlers `startResize/moveResize/endResize` (left and right panels). Pointer-based, no keyboard, hidden on mobile. Only other resizer apart from the Sidebar grip.
- `imajutsu/PanelRail.svelte`, `Stage.svelte`, `PanelCard.svelte`, `JobsDrawer.svelte`, `studio/JobsDrawer.svelte`: a numbered step rail with per-step summaries ("Not written", "Ready", "2 to fix"), and a jobs drawer; precedent for an agent/task progress list.
- `studio/LiveJob.svelte` (17 KB), `PipelineReadout.svelte`: live job progress UIs reporting engine progress only.
- `history/GenerationHistory.svelte`, `lib/history/store.svelte.ts`: server-backed history list.

---

## 5. Stores and client state (all module-level runes; no external store lib)

| Module | Shape |
|---|---|
| `lib/session.svelte.ts` | `app = $state({ ready, needsSetup, brand, signup, privacyNotice, me, offline, themePref, themeName, themeVariant, publicTheme, trinodal })`; `can(perm)`, `canAny(...)`, `loadPublic()`, `loadMe()` (also loads Trinodal availability before render so nav never shifts), `logout()`, `applyBrand()`, `refreshTheme()`. `app.me.ui` carries `modes`, `operations`, `composer`, `tech`, `theme`, `brand`, `ui` flags, `suggested_prompts`, `pages`, `home`. Work gating today: nothing in `ui.modes` (the Chat|Work switch is always shown); availability comes from `GET /api/work/goose/status`. |
| `lib/api.ts` (99 lines) | `api(method, path, body, signal)`, `get/post/put/patch/del`, `upload`, `postForm`, `sendForm`, `qs`, `apiHeaders`, `stream(path, body, onEvent)`, `ApiError { status, code, detail }`. Same-origin cookies, CSRF header `x-csrf-token` on non-GET (token from `/api/me`), offline => `ApiError(0, {code:'offline'})`. |
| `lib/chat/store.svelte.ts` | `list` (conversation list, folders, search, archived, `sidebarOpen`, `title`), `loadList/upsert/touch/drop/loadFolders/dateGroups`, `catalog(op)`/`loadCatalog(op,force)`/`refreshCatalogs`/`resetCatalogs` (per-operation model catalog cache). |
| `lib/chat/thread.svelte.ts` (349 lines) | `class Thread`: id, head, messages, total/hasMore (paged slices of 40, older loaded on scroll), `live: Live | null`, `thoughts`/`thinkOpen` (reasoning not persisted), `epoch` counter that invalidates in-flight updates when the user navigates, `send/regenerate/edit/stop/reload/showVersion/loadOlder`. |
| `lib/workmode/store.svelte.ts` (140 lines) | `class WorkRun`: `phase` (loading/unavailable/empty/ready), `status` (GooseStatus), `session`, `fold` (`$state.raw`), `conn` (off/live/retrying), `model`, `autonomy`; `open(cid)`, `send(text, ensure)`, `cancel`, `decide`, `change`, `stopProcess`, `destroy`. Events are batched into one `requestAnimationFrame` flush (`queue()` line 78). |
| `lib/workmode/fold.ts` (112 lines) | Pure reducer `apply(folded, events[])` ordered and idempotent by `seq`; `fromTranscript(rows, lastSeq)`; `diffLines`. Item kinds: `user assistant tool approval files model notice error end`. Has unit tests (`fold.test.ts`, `real.test.ts`). |
| `lib/workmode/client.ts` (78 lines) | typed wrappers for `/api/work/goose/*` and `followEvents(cid, since, onEvent, { onState, onGiveUp })`. |
| `lib/theme/theme.ts`, `lib/palette.svelte.ts`, `lib/toast.svelte.ts`, `lib/nav.ts`, `lib/techlabels.ts` | as described. |
| `lib/ws/*` | NOT "work": these are the Workspaces/Organisation (tenancy) helpers (`current.svelte.ts` org + members + roles, `FolderPicker.svelte`, `scrollable.ts`, `util.ts`). Name collision risk with "Work Profiles/Projects". |
| `lib/work/{types,format}.ts` | Orphaned remains of an earlier Work UI built against `/api/work` (docs/WORK_MODE.md, session/container/job status maps, `formatBytes`, `formatDuration`, `relativeTime`, `clip`, `isTextFile/isImage/isVideo`). No `.svelte` file imports `work/types`; `format.ts` helpers are imported by `studio/inspector` (NodeList, ComfyGraphView). `format.test.ts` is in `pnpm test`. Reusable helpers; stale types. |

---

## 6. How streaming is consumed

There are three distinct transports in the client, and only one of them is durable.

### 6.1 Chat text: POST + SSE over `fetch` (non-durable)
- `lib/api.ts` `stream(path, body, onEvent)` (line 73): `fetch(POST, signal)`, reads `r.body.getReader()`, splits on `\n\n`, parses lines starting with `data: ` as JSON, ignores malformed frames. Returns `{ done, abort }`. No reconnect, no event ids, no resume.
- Endpoint: `POST /api/chat/conversations/<id>/generate` (saved) or `POST /api/chat/ephemeral/generate` (no-save, history sent in the body).
- Event types handled in `Thread.text()` (`thread.svelte.ts`): `start` (status -> streaming), `delta {content, reasoning}`, `activity {state, query, count}` (web search progress), `engine {state:'loading', elapsed}` (model cold start), `queue {position, ahead, waiting, running, limit, running===true clears}`, `sources {sources, skipped}`, `trimmed {dropped}`, `error {message}`, `done {message, user_message, content, reasoning, tech, tps, sources, trimmed, status}`.
- Stop = `abort()` on the fetch. The server stores what was written; the client waits 300 ms then `reload()`s the thread. Tab close or network loss therefore ends the client's view of the reply. Whether the server keeps generating after disconnect is UNVERIFIED here (backend not in scope); the client has no mechanism to re-attach. This is the main structural difference from Work's stream and a requirement gap ("survives tab close and restarts").
- Rendering the live reply: `Thread.live` is a `$state` object mutated per event; `ThreadView` renders `<StreamText text={live.text}/>` and `<Thinking text live/>`.

### 6.2 `StreamText.svelte` (the streaming markdown renderer)
- One `requestAnimationFrame` per update at most. Text is split at `stableBoundary(text, upto)` (`markdown.ts` line 66): the last blank line outside a code fence whose next line starts a new top-level block (not an indented continuation or list item). Completed blocks are rendered once to HTML strings pushed to `frozen[]` (never re-rendered); only the unfinished tail is re-rendered each frame. A shorter text than `upto` resets (component reuse).
- Finished messages use `renderCached` (LRU of 300 entries keyed by source text, `markdown.ts` line 53).
- Code blocks: `marked` renderer emits `.codeblock > .codehead (language label + <button.copy-code>) + pre > code.hljs`. Languages registered: javascript, typescript, python, bash, json, css, xml(html/svg), sql, rust, go, yaml, c. Everything else is escaped plain text. Copy is one delegated click handler `onCodeCopyClick`. No line numbers, no wrap toggle, no filename header, no diff language, no markdown/toml/dockerfile/java/cpp/csharp/php.
- Tables: plain `<table>` inside `.prose` with 1 px borders and 4x8 padding; no horizontal scroll wrapper, no sticky header, no sort.

### 6.3 Reasoning display
`Thinking.svelte`: italic muted 14 px, compact by default (3 lines, top fade mask), "Read more" expands to `max-height: min(50vh, 28em)` scrollable region (focusable only when open), sticks to newest line while live and the reader has not scrolled away, one DOM update per frame. It shows exactly what the provider streamed, renders nothing if nothing streamed. Reasoning is NOT stored server-side (`thoughts` map lives per tab), so it is gone after reload (`thread.svelte.ts`, comment on `thoughts`). Work's `reasoning_delta` events are folded into `Item.assistant.reasoning` and come back in `fromTranscript` (`r.reasoning`), so Work transcripts DO persist reasoning.

### 6.4 Work: GET SSE with sequence resume (durable-ish; best pattern to build on)
- `workmode/client.ts` `followEvents(cid, since, onEvent, opts)` (line 39): `fetch(GET .../events?since=<seq>, accept: text/event-stream)`, parses `data:` frames, accepts an event only when `ev.seq > last`, reconnects forever with exponential backoff `min(10 s, 500 ms * 2^min(fails,5))`, reports `onState('live'|'retrying')`, gives up only on 4xx (except 408/429). `WorkRun.adopt()` loads `GET .../transcript` (items + `last_seq`) first, then follows from `last_seq`, so a page reload resumes the exact timeline. The fold reducer is idempotent by `seq`.
- Event types (fold.ts): `state`, `model_loading`, `turn_start`, `assistant_delta`, `reasoning_delta`, `tool_start`, `tool_output`, `tool_end`, `approval_request`, `approval_resolved`, `files_changed`, `usage`, `title`, `turn_end` (`stop_reason`), `error`, `notice`; unknown types are skipped. Tool output is capped at 64 KiB (keeps the tail).
- A WebSocket is not used anywhere in the client (there is no `ws/` WebSocket code; `lib/ws` is Workspaces). Everything is SSE or polling. Polling examples: `ToolResult.svelte` 1.5 s job poll (paused when tab hidden), `ChatView` resources poll 4 s, `WorkPane` 1 s tick for elapsed seconds.
- Frame discipline: events are buffered and applied once per animation frame (`WorkRun.queue`), and `fold` is `$state.raw` with immutable updates, so high-rate tool output does not thrash Svelte reactivity. Keep this for multi-agent event volume.

---

## 7. Layout and structural behaviour of the current Work pane (what a user sees)

From `ChatView.svelte` + `WorkPane.svelte` and the screenshot `~/.cache/claude-tmp/web-dev/shots/wd/w4-approval.png` (dark theme, 1440 px): Work is a mode of a single saved conversation, not a place. Same centred 768 px column, same composer chrome, Chat|Work pill centred above. Timeline items are: right-aligned user bubble; faint model-loaded line; collapsed "Thinking" disclosure; `Agent` header with `work` icon; markdown reply; `ToolCard` with terminal on near-black; amber approval card with four buttons; composer dock with model select, autonomy select, round stop button; below it "Files" and "Stop sandbox" links. It already feels native to Chat. What it lacks is structural (no side panels, no multi-session, no project context), not stylistic.

Hard limits in the current design that the overhaul must lift:
1. One session per conversation, one agent, linear timeline only.
2. Width capped to `--msg-w`; no room for a file tree + editor + terminal + browser.
3. Model `<select>` fed from `gooseStatus().models` (about 3 coding-compatible models), not the shared catalog.
4. `/work` file panel is a flat list capped to 240 px with download only.
5. No project/profile selector anywhere; the sidebar lists Chat conversations only (`list.workspace = 'chat'`).
6. `Operation` type has no work-capable filtering; catalog has no capability facets.

---

## 8. What is missing for the new Work (gap list)

Searched `src/` for resizable split panels, xterm, file explorer, terminal, iframe/browser view, artifact panel, agent tree, charts, Monaco; results:

| Need | Exists? | Closest asset |
|---|---|---|
| Resizable split panels (horizontal + vertical, persisted, keyboard-accessible, collapsible, mobile fallback) | NO generic component | Sidebar grip (`Sidebar.svelte` 119-135, 226: accessible separator + `localStorage` + CSS var) and editor `.resizer` (pointer only). Build one `SplitPane` that merges both. |
| File explorer tree (lazy children, icons by type, context menu, upload, drag/drop, git-status badges) | NO | `FilesPanel.svelte` (flat); `Sidebar.svelte` folder rows (`.fbtn`, `.chev`, `.sub`) give the visual vocabulary. |
| Code/text viewer + editor (line numbers, wrap, search, language by extension, large-file truncation, save-back) | NO | `hljs` setup in `markdown.ts` (12 langs, class-based, theme-aware); `ToolCard` `.term`, `DiffView`. Need a read-only highlighted viewer first; editor only if scoped (Monaco/CodeMirror would be the first heavy dependency - budget accordingly). |
| Terminal (interactive, ANSI colours, resize, scrollback, multiple tabs) | NO | `ToolCard` `.term` is a static `<pre>` on `--m-stage`, no ANSI parsing. Interactive PTY would need xterm.js (not installed) and a PTY websocket/SSE transport (no WS code in client). Output-only ANSI-aware viewer is a smaller first step. |
| Browser / page viewer (screenshots stream, DOM snapshot, URL bar, actions log, takeover) | NO | `MediaViewer` for screenshots; `ToolResult` pattern for job-following. `iframe` is explicitly forbidden in markdown (`FORBID_TAGS`). A remote-browser pane would show screenshot frames + action log rather than a live iframe, unless a sandboxed `<iframe sandbox>` with an isolated origin is designed. |
| Artifact panel (rendered HTML/SVG/markdown/PDF/CSV/chart previews; versions; download; open-in-panel from a chat message) | NO | `ToolResult` (typed output renderer), `MediaViewer`, `GlbViewer`. Chat has no "artifact" concept; assistant markdown cannot embed images or html. |
| PDF viewer | NO (no pdf.js) | none. |
| Table/CSV viewer, chart | NO (no chart lib; DESIGN.md bans fake gauges and requires label-plus-shape, so charts must be plain SVG with labels) | `table.t` styles. |
| Agent tree / multi-agent progress (parent-child, status, budgets, per-agent timeline, delegation depth, parallel lanes) | NO | `imajutsu/PanelRail` (numbered steps with live summaries), `studio/PipelineReadout`, `studio/LiveJob`, `ToolCard` status vocabulary (running dot / check / warn / stop). `fold.ts` has no agent id on items today (items are keyed by `turn_id`, `message_id`, `tool_call_id`). |
| Task/plan checklist, progress with real totals | NO | `JobsDrawer` patterns. Rule: only report progress the backend reports (DESIGN.md "No fake progress bars"). |
| Budget/usage meter (tokens, cost, wall-time, depth) | partial: `f.usage` "Context N of M" text | `usage` page, `.mono` + `tabular-nums` pattern. |
| Profile / Project management UI (identities, instructions, knowledge, memory, decisions, model prefs, permission policies) | NO | `routes/(app)/agents/+page.svelte` (Assistants CRUD form in a `Modal`: name, description, system prompt, visibility private/team, model, temperature, max tokens, knowledge collections) and `knowledge/+page.svelte` (collections/files) are the nearest forms; `admin/SettingRow`, `PermMatrix`, `GrantsEditor` for permission policy editing. |
| Three permission modes switcher (Ask / Automatic / Full Workspace Access) | partial | `autonomy` `<select>` + `ApprovalCard` already model Ask; "Full Workspace Access" needs a stronger confirm dialog (use `Modal` + destructive-style naming, DESIGN.md: "Destructive actions need a confirmation naming the object and the count"). |
| Background run indicator (runs that survive tab close) in sidebar/header | NO | sidebar rows could show the `.dot` pulse (already defined identically in `ThreadView`, `WorkPane`, `ToolCard`). |
| Notifications when a background run needs approval | NO (toast only, in-page) | `toast()`; browser Notification API / push not used (UNVERIFIED). |
| Keyboard/command-palette hooks for Work | none | `registerSource`. |
| Long-list virtualisation | none (uses `content-visibility: auto` + paged slices) | For timelines with thousands of events, a windowing helper is needed; `ThreadView.older()` pattern handles history paging only. |

---

## 9. Concrete guidance

### 9.1 Reuse verbatim (no code changes)
- Tokens, theming, `app.css` classes, `Icon`, `Modal`, `Menu`, `Toasts`, `Palette` (register a Work source), `Wordmark`, `AppHeader`, `BottomNav`.
- `Markdown`, `StreamText`, `Thinking`, `Sources` (web kind), `ModelIcon`, `ModelChooser`, `MediaViewer`, `GlbViewer`, `MediaDropzone`, `AttachMenu`, `MediaAssetPicker`.
- Workmode primitives: `ToolCard`, `ApprovalCard`, `DiffView`, `ChangesCard`, plus `fold.ts`/`client.ts` event model (extend, do not replace) and `followEvents` resume logic.
- Page-level conventions: `100dvh` flex shell, `<main id=main>`, skip link, one `h1` per screen, `role=status` live regions, 44 px touch targets.

### 9.2 Extend
- `fold.ts` + `types.ts`: add `agent_id`, `parent_id`, `depth`, `role` to events and a `agent_start/agent_end/agent_budget` event family; keep `seq` idempotence. Item kinds for plan/todo, search/browse step, citation, artifact, memory write.
- `Icon.svelte`: add terminal, file, file-text, split, panel-right, browser, tree, clock, link, bookmark, pdf, diff, expand, collapse, branch.
- `markdown.ts`: add languages (markdown, dockerfile, toml, ini, diff, java, cpp, csharp, php, ruby, kotlin, swift, powershell), filename header for fenced blocks (`lang:path`), optional wrap toggle, table scroll wrapper; keep DOMPurify policy. Images remain stripped; artifacts get their own renderer.
- `Sources.svelte` `web` kind: add provenance columns (retrieved-at, tool call, quote), per-claim jump; and a "knowledge file" kind with page/line anchors for project files.
- `ModelChooser` + catalog: add capability chips and filters (tools, structured output, reasoning, streaming, context, multimodal) once `/api/models/catalog` returns them; add `Operation = 'work'` (or a `capabilities` query) instead of the goose-specific list.
- `ToolCard`: accept tool kinds `search`, `browse`, `read`, `write`, `subagent`; show agent chip; keep status vocabulary. Add ANSI colour parsing in `.term` (output is currently raw text; note OUTPUT_CAP 64 KiB).
- `FilesPanel` -> tree with preview pane; reuse row styling from `Sidebar`.
- `(app)/+layout.svelte`: `hasSidebar` is path-gated to `/chat`; Work needs its own sidebar content (profiles > projects > conversations) using the same `Sidebar` skeleton (new/search/pinned/groups/kebab/resize/sheet).
- `nav.ts`: Work as a real primary place (Chat | Work | Experiments) while keeping the in-conversation Chat|Work switch (DESIGN.md says it is "Chat | Work: a two-segment switch at the top of every conversation. Both sides stay mounted"); decide whether Work remains a switch of a conversation or becomes its own route with its own conversations. Recommendation: keep the switch for ad-hoc agent turns inside Chat, add a Work place for profiles/projects, both rendering the same `WorkSession` view.

### 9.3 New components to build (all built from existing tokens, no new colours)
1. `SplitPane` (horizontal/vertical, min/max, collapse, persistence in `localStorage` with try/catch like the sidebar, `role=separator` + arrow-key resize + double-click reset, stacked tabs under 900 px).
2. `PanelTabs` (right dock tabs: Files, Preview, Terminal, Browser, Artifacts, Agents) using the pill style of `.modes`/`.opb`.
3. `FileTree` + `FileViewer` (text/code with hljs, image via `MediaViewer`, md, csv table, pdf later) + download/open-in-new-tab, honest "too large to preview".
4. `TerminalView` (output-only ANSI first; `--m-stage` surface, mono 12/1.55, tab per tool call or per shell, copy, follow toggle).
5. `BrowserView` (screenshot stream + URL + action list + "paused: needs you" state; no live iframe unless sandbox design approved).
6. `ArtifactPanel` (versioned list, sandboxed renderers: markdown, html in `<iframe sandbox>` with `srcdoc` and no same-origin, svg via sanitised `<img>` data URL, csv table, image, glb).
7. `AgentTree` / `AgentLanes` (status dot + name + current action + elapsed + budget used/limit; collapsible children; click selects timeline filter). Use status colours plus text label plus shape (DESIGN.md), never colour alone.
8. `PlanList` (todo checklist from the agent; only backend-reported state).
9. `ProfileSwitcher`, `ProjectList` (sidebar sections), `ProfileForm`/`ProjectBrief` editors (instructions, knowledge picker, memory list, decisions), built on `agents/+page.svelte` form patterns and `Modal`.
10. `PermissionModeSwitch` (3-way segmented control like `.modes`, Full Workspace Access gated by a confirm `Modal` that names the workspace and what becomes possible; persistent chip in the dock whenever not Ask).
11. `RunBadge` for sidebar rows / header: pulsing `.dot` (existing keyframes) + short state ("Needs approval", "Running 12 min"), with `aria-live` polite.
12. `CitationCard` hover/popover for `a.cite` (title, site, snippet, retrieved-at).
13. `WorkComposer` (slim): `.box` chrome + `AttachMenu` + `ModelChooser` + `PermissionModeSwitch` + send/stop round buttons; do not fork the 56 KB `Composer`.

### 9.4 Look-and-feel rules to hold so Work reads as Chat
- Same column rhythm: 768 px reading column in the centre pane; side panels use `--bg`/`--sidebar-bg` with `1px solid var(--border)` separators, no card shadows. Cards only when a block needs its own boundary (tool calls, approvals, file changes already do: `border:1px solid var(--border); border-radius: var(--radius); background: var(--card-bg)`).
- Terminal/viewer surfaces are the only dark-fixed blocks (`--m-stage`).
- One accent use per view (primary action). Approval card uses `--warn` tint, not accent.
- Sentence-case, plain copy, causes named, no exclamation marks, no emoji (DESIGN.md Voice). Status lines come from measured values.
- Motion: 120 ms opacity/transform for state changes only; no staggered fade-in; pulse `.dot` is the only looping animation and is disabled under reduced motion.
- Density: respect `--row`, `--side-row` and `[data-density=compact]`; panel rows 32 px (28 compact).
- Pills for segmented switches and chips, round 32 px icon buttons in the composer, `--radius-sm` rows.
- Every disabled control explains why (title + visible hint). Empty states state what the thing is and the one action that fills it.
- Run `scripts/design-lint.sh` (bans `gradient(`, `backdrop-filter`, `glow`, `orb`, purple/violet hues, emoji).

---

## 10. Tests and screenshot tooling to reuse

### Playwright and test harness
- `web/playwright.config.ts`: system Chrome (`channel:'chrome'`), 1 worker, 60 s timeout, `webServer` array starts a fake inference backend (`backend/tests/fakebackend.py` on its own port) and two throwaway Semechka servers with fresh data dirs (fresh = wizard, seeded = signed-in specs). `E2E_FIREFOX=1` runs Firefox (BiDi, snap profile caveat in comments). Global setup `e2e/global-setup.ts` seeds users and saves sessions.
- Specs in `web/e2e/`: `smoke, auth, chat, outage, admin, palette, a11y, viewports, wizard, trinodal`. Fixtures `e2e/support/fixtures.ts`: `as(role)` opens a pre-authenticated page; `VIEWPORTS` = 375x812, 768x1024, 1280x800, 1920x1080; helpers `signIn`, `noHorizontalScroll`, `modelButton`, `modelOptions`. `e2e/support/shots.ts` `shot(page, name, fullPage)` writes to `web/shots-out/` (git-ignored) or `docs/screenshots/` when `E2E_SHOTS=docs`.
- `a11y.spec.ts` runs axe (WCAG 2.0/2.1/2.2 A and AA tags) per route in all 3 themes, plus keyboard-only flows, visible-focus (>= 2 px) on every Tab stop, landmarks (one main, one h1), live regions, reduced motion, 40 px touch targets on phones. `viewports.spec.ts` asserts no page-level horizontal scroll and no overflowing element at 375/768/1280/1920. Any new Work route should be added to both lists; they are the cheapest regression net for "feels like Chat".
- Other Playwright configs: `playwright.live.config.ts` + `e2e-live/live.spec.ts` (real servers), `playwright.media.config.ts` + `e2e_media/` (20 specs, `fake_engine.py`, `helpers.ts`, `STUDIO_HARNESS.md`), `playwright.admin.config.ts`, `playwright.inspector.config.ts`, `playwright.studio3d*.config.ts` + `e2e_3d/`, `playwright.staging.config.ts`.
- Work-specific tooling already present: `web/dev/fake_goose.py` (FastAPI mock of the Goose Work API, scripted, never runs commands; Vite proxy via `SEMECHKA_FAKE_GOOSE=http://127.0.0.1:8794`, see `vite.config.ts`), `web/dev/work-mock/server.mjs` (33 KB Node mock) and `web/dev/work-mock/shoot.mjs` (Playwright script that screenshots every Work screen at desktop 1440x900 and phone 375x812, light and dark, records console errors and horizontal overflow; uses hard-coded `executablePath: '/opt/google/chrome/chrome'`). No e2e spec currently covers Work Mode (grep in `e2e/`, `e2e_media/` found Work mentions only in `chat.spec.ts` unrelated text, `e2e-live`, `palette`). Work coverage today = unit tests (`fold.test.ts`, `real.test.ts`) only.
- Ad-hoc screenshot scripts at `web/`: `shots-staging.mjs` (logs in with args against staging :8790 and shoots listed routes), `shots-admin-staging.mjs`, `shots-yaob*.mjs`. These embed a staging host and take credentials from argv (do not copy the pattern for secrets).
- `pnpm contrast` -> `scripts/contrast_check.py` (token contrast pairs); `scripts/design-lint.sh`.
- `perf/bench.mjs`: UI perf bench (UNVERIFIED content; not read).

### Screenshots to understand the look
- `docs/screenshots/*.png` (24 files) are the pre-0.4.0 "Paper/Carbon" generation (older 3-column layout with teal "New chat" button). Not representative of 0.21.
- `docs/screenshots/0.4.0/` (11 files, the redesign): e.g. `salted-member-thread-dark.png` shows the current language (slim sidebar with "New conversation"/Search/Folders/date groups, centred 768 px column, unboxed assistant reply with model icon, rounded user bubble, large rounded composer with `+`, Chat/Picture pills, model picker and round send).
- Most useful for Work: `~/.cache/claude-tmp/web-dev/shots/wd/w1-empty.png ... w6-changes.png` (mock-backed Work screens: empty, starting, loading model, approval, done, changes) and `.../shots/c27/c3-streaming.png` (Chat | Work pill, "Waiting for the first words", composer). These are mock-generated and may predate 0.21: UNVERIFIED as current.
- No screenshot of production 0.21.0 Work exists in the repo; capture a fresh set via `shoot.mjs`/`e2e/support/shots.ts` against a mock before and after the overhaul.

---

## 11. Recommendations for the overhaul

1. Treat Chat's CSS variables and `app.css` classes as the only styling API. Do not introduce Tailwind, a UI kit or new colour tokens. Add at most a few Work-only CSS variables derived with `color-mix()` from existing tokens (like `--m-*`), defined in `app.css` and covered by `contrast_check.py`.
2. Build the generic pieces first and in this order: `SplitPane` (with persistence, keyboard, mobile stacking), `PanelTabs`, `FileTree + FileViewer`, `TerminalView`, `ArtifactPanel`, `AgentTree`. Each as a self-contained component with its own props and a test page under the mock server.
3. Keep `fold.ts` as the single reducer for agent events; extend with agent identity and budgets, keep `seq` idempotence and the one-flush-per-frame batching, keep `$state.raw`. Add a windowed renderer for timelines beyond a few hundred items (Chat only uses `content-visibility` + paged loading, which will not hold for long multi-agent runs with 64 KiB tool outputs).
4. Move Chat's own text stream onto the same resumable GET-SSE-with-`seq` pattern only if Chat durability is in scope; at minimum make Work and all deep-research/background runs use `followEvents` + transcript bootstrap (already proven in `WorkRun.open`). Do not use `lib/api.ts` `stream()` for background work: it cannot resume.
5. Replace the goose-specific model `<select>` with `ModelChooser` fed by the shared catalog and add capability facets; keep honesty rules (unknown capability = left out, not guessed; "Not available to you" section collapsed).
6. Give Work a real sidebar (Profiles > Projects > Conversations) by forking `Sidebar.svelte`'s structure (search, pin, groups, kebab, resize, sheet) instead of extending the Chat-coupled version. Preserve `/` focus-search, `Ctrl+Shift+O`, `Ctrl+Shift+S`.
7. Permissions UI: model it on `ApprovalCard` plus `PermMatrix`/`GrantsEditor` patterns; the persistent mode chip and a confirm dialog for Full Workspace Access.
8. Markdown stays a hardened text renderer. Rich outputs (images, HTML, PDFs, charts) go through typed artifact renderers in the panel, never through `{@html}` of model content.
9. Capture baseline screenshots of Chat at 375/768/1280/1920 in Light/Dark/Graphite and diff the new Work against them; add Work routes to `a11y.spec.ts` and `viewports.spec.ts`; add a Playwright `playwright.work.config.ts` driving `fake_goose.py`/`work-mock` plus a real-engine live spec.
10. Update `DESIGN.md` layout rules (Work place, split panels, dock tabs, agent tree) and re-run the "Design gate" list for Work screens; DESIGN.md currently says "There are no standalone pages for ... Workspaces ... or Code", which must be amended deliberately.

---

## 12. Risks / traps

- **`design-lint.sh` hits:** the script bans the substrings `gradient(`, `glow`, `orb`, `sparkle`, `backdrop-filter` anywhere in `web/src` incl. comments. `Thinking.svelte` uses `linear-gradient` for a mask; check whether lint passes (UNVERIFIED) before copying that trick. Avoid "orbit", "absorb"-style words? The regex uses `\b` word boundaries so only whole words match.
- **Theme token drift:** adding any token requires editing both `backend/semechka/theme/tokens.json` and the web copy (CI compares bytes) and contrast pairs; admin Custom theme validation runs server-side (`theme_svc.py`). Prefer derived CSS variables instead.
- **Admin custom CSS** (`setCustomCss`) applies to all non-account pages; Work DOM class names will be targetable by customers' CSS. Keep scoped selectors and avoid reusing global class names for different semantics.
- **Composer is 56 KB** and entwined with media operations, preset logic, tray, web search; forking it will drift. A slim `WorkComposer` plus shared child components avoids that.
- **`Thread` is chat-specific** (messages tree, branching `parent_id`, siblings, `Msg.kind` text/image/video). Do not stretch it to cover agents; Work uses `fold`. Unifying them is a big refactor with the 77-test net on Chat.
- **Non-resumable Chat stream** (`api.ts stream`) vs resumable Work stream (`followEvents`): mixing them in one view (Chat|Work mirroring: `setMode('chat')` calls `thread.reload()` to show what the agent said) means the Chat thread reads Work output only after reload; the Work transcript is stored separately. A multi-agent orchestrator writing results back into Chat messages needs a defined mirror path (backend; flagged for other investigators).
- **Reasoning persistence differs:** Chat discards reasoning on reload (`thoughts` per tab), Work keeps it in the transcript. Users will notice if a Work-in-Chat view loses it.
- **Both panes stay mounted** (`workSeen` + `.pane.off`): any heavy new pane (terminal, browser, big tree) mounted this way keeps listeners/timers alive. WorkPane has two intervals (1 s tick, event SSE). Pause polling when the pane is hidden or the tab is hidden (`ToolResult` already checks `document.hidden`).
- **`localStorage` usage** is wrapped in try/catch everywhere (`sem.sidebar`, `sem.sidebar.w`, `sem.mode.<id>`, `sem.folders.open`); keep that discipline (private windows, blocked storage). Per-viewer prefs only: Work profiles/projects must be server state.
- **No virtualisation, no xterm, no editor lib:** adding xterm.js/CodeMirror/pdf.js is the first real bundle growth (current runtime deps total six). Lazy-load them behind the panel tabs (`import()`), watch `adapter-static` bundle size; there is a Vite 8 / Svelte 5 toolchain but no bundle-size budget in CI (UNVERIFIED).
- **Phones:** the whole shell reflows to a single column under 900 px with a bottom nav; a multi-panel Work UI must collapse to tabs/sheets and be tested at 375 px (existing `viewports.spec.ts` fails on any element sticking out of the viewport).
- **iframe and image bans** in `renderMarkdown` are deliberate security controls; do not relax them to show artifacts. Use sandboxed `<iframe sandbox srcdoc>` inside a dedicated component with its own CSP considerations (UNVERIFIED how the server sets CSP; not read).
- **Name collisions:** `lib/ws/` = Workspaces/organisation; `lib/work/` = stale `/api/work` types; `lib/workmode/` = current Goose Work; routes `/work`, `/code`, `/workspaces` are redirect stubs. Pick distinct names (e.g. `lib/workbench/`, `components/workbench/`) to avoid confusion.
- **No e2e for Work:** nothing currently proves approval, resume-after-reconnect or file diff flows in a real browser. Do not rely on the mock (`fake_goose.py` says in its docstring that anything seen through it is MOCKED, "never evidence that Work Mode works"), and per the user's rules do not run the suites on the workstation; run them on Aurora or the MacBook.
- **Staging screenshots in `~/.cache` are mock-backed and old**; do not treat them as acceptance evidence. Acceptance for the overhaul must be screenshots from the real running app at real viewports (user rule).
- **a11y obligations are high:** every scrollable region must be keyboard-focusable and named (`Thinking` and `.term` already do this: `tabindex=0 role=region aria-label`); new resizers need `role=separator` + keyboard; status via polite live region once per state change, never per token.

---

## 13. Quick file index

- Tokens/theme: `web/src/app.css`, `web/src/lib/theme/theme.ts`, `web/src/lib/theme/tokens.json`, `DESIGN.md`, `docs/DESIGN_REVIEW.md`, `scripts/design-lint.sh`, `scripts/contrast_check.py`
- Shell: `web/src/routes/+layout.svelte`, `web/src/routes/(app)/+layout.svelte`, `web/src/lib/nav.ts`, `web/src/lib/session.svelte.ts`, `web/src/lib/palette.svelte.ts`, `web/src/lib/toast.svelte.ts`, `web/src/lib/api.ts`
- Chat: `web/src/lib/components/chat/{ChatView,ThreadView,Message,Composer,ModelChooser,Sidebar,AppHeader,Thinking,ModelIcon,MediaCard,WebSearchControl}.svelte`, `web/src/lib/chat/{thread.svelte,store.svelte,websearch.svelte,web}.ts`, `web/src/lib/markdown.ts`, `web/src/lib/components/{Markdown,StreamText,Sources,Icon,Modal,Menu,Palette,Toasts,ContextBar}.svelte`
- Work today: `web/src/lib/components/workmode/*.svelte`, `web/src/lib/workmode/{client,store.svelte,fold,types}.ts`, `web/dev/fake_goose.py`, `web/dev/work-mock/{server,shoot}.mjs`
- Panels/resizers: `web/src/lib/components/chat/Sidebar.svelte` (119-135, 226), `web/src/routes/(app)/editor/+page.svelte` (351-360, 455-486), `web/src/lib/components/imajutsu/PanelRail.svelte`
- Forms for profiles/projects: `web/src/routes/(app)/agents/+page.svelte`, `web/src/routes/(app)/knowledge/+page.svelte`, `web/src/lib/components/admin/{PermMatrix,GrantsEditor,SettingRow}.svelte`
- Tests: `web/e2e/*.spec.ts`, `web/e2e/support/*`, `web/playwright*.ts`, `web/e2e_media/*`
