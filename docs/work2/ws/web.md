# Work 0.22.0, workstream "web" (W6)

Branch `work2/web` (from `feature/work-overhaul`). It contains the new Work screens in the SvelteKit app, built against the
PLAN 5.1 contract (`/api/work/v2`), and a browser test suite. The suite first ran against a mock of the contract; the
integration-web workstream (W7, see `integration.md`) removed the mock and runs it against the real backend.

## What was built

- **Routes** `web/src/routes/(app)/work/`:
  - `/work`: a new conversation, or "Create your first profile" when the person has no profile.
  - `/work/c/[cid]`: a conversation.
  - `/work/p/[pid]`: project settings.
  - `/work/profile/[id]`: profile settings.

  `+layout.svelte` checks the Work gate and shows an honest refusal when Work is off, the person lacks permission, or the
  server is offline. The old `/work` redirect is gone.
- **Sidebar** (`WorkSidebar.svelte`, rendered by the shared `(app)/+layout.svelte` on Work pages), built like Chat's:
  - Width from 220 to 420 px, sharing Chat's stored width. It becomes a sheet below 900 px.
  - A profile switcher: switch, new profile, profile settings.
  - New conversation and search.
  - Projects, which expand to their conversations and have their own "New conversation".
  - Standalone conversations.
  - Kebab menus: rename, delete with confirmation, project settings, archive with confirmation.
  - A running-run mark from `GET /runs?active=1`.
- **Conversation** (`WorkConversation.svelte`, a 768 px column):
  - User messages.
  - The answer, rendered with the shared `Markdown`. Citations `[n]` open the Sources tab at that source.
  - One `RunBlock` per run: a single activity line ("Working 12 s", "Worked for 2 min 22 s", "Stopped after 4 s", and so
    on) with the crew, the active agents, sources and real token counters, plus Pause/Resume and Agents buttons.
  - The activity line opens to the agent tree, the lead's steps, compact tool rows (`ToolRow`), decided approvals,
    notices, and steering messages ("You, while it worked" / "The lead read your message").
  - Pending approvals (`ApprovalCard`: Approve, Deny, Add a note) are always in view.
  - The live lead text uses the shared `StreamText`; reasoning uses the shared collapsible `Thinking`.
  - A plan waiting to start can be started, or have tasks removed.
- **Right panel** (`RightPanel.svelte`):
  - Resizable from 320 to 760 px by drag or keyboard (arrows, Home/End). Collapsible.
  - Width, open state and tab are remembered per user in localStorage, inside try/catch.
  - Tabs show when they have content, as many as fit at their measured width. The open tab is always in the row; the rest
    are under More.
  - Below 900 px the panel is a full-screen sheet.
  - Tabs:
    - **Agents**: the tree (role, objective, model, status, real tokens and time) and the selected agent's detail. Clicking
      an agent focuses it, so its live deltas stream. Running subagents have "Stop this agent". Finished runs fetch the
      transcript.
    - **Files**: a lazy tree; a viewer for text and code (highlight.js), Markdown, CSV tables, images, PDF, and HTML source
      or a sandboxed preview; upload into the last folder opened (the panel says which); download; delete with
      confirmation.
    - **Terminal**: the agents' exec calls with their output, and the person's own commands (POST `workspace/exec`, output
      streamed). It says plainly that it is not an interactive terminal. Command history with the up and down arrow keys;
      "Stop command".
    - **Browser**: sessions from the run's `browser_update` events, or `GET /runs/{rid}/browser`. Shows the address, title,
      latest screenshot and an ordered action log.
    - **Artifacts**: a list; a preview by type (an iframe sandboxed with `sandbox=""` for html and charts, or
      `allow-scripts` only for an artifact marked `interactive`; Markdown rendered; text, images, PDF); download;
      "Show in Files".
    - **Sources**: numbered as cited, with URL, title and retrieved date, plus the project's findings grouped as Verified,
      Conflicting, Assumptions and Open questions.
- **WorkComposer** (new, slim; the 56 KB Chat Composer is untouched):
  - Text, with Enter to send, Shift+Enter for a new line, and Esc to close a menu or leave the field.
  - Attach files to the conversation (the workspace) or to the project or profile knowledge.
  - A model chip showing the effective lead model. It opens the role-to-model picker from `GET /models`, with measured
    capability badges and limitations; unusable models are disabled.
  - A permission chip showing the effective mode (Ask / Automatic / Full Workspace Access). Its tooltip and menu say which
    level caps it. Full needs a confirmation.
  - Send. While a run is live there are Stop and a delivery choice: Send now (`message`), Queue, Interrupt or Redirect.
- **Settings pages**: plain forms saved together, with a sticky Discard / Save changes bar. Each list below the form acts
  immediately.
  - **Profile**:
    - about (name, description, identity, instructions, background);
    - models per role;
    - research and execution preferences;
    - default permission mode;
    - knowledge (files and notes, with indexing status);
    - memory review: proposed and in use, with accept, edit, delete and add;
    - archive or delete.
  - **Project**:
    - brief, objectives and instructions;
    - permission mode (capped by the profile and the administrator);
    - model overrides;
    - knowledge and workspace files;
    - decisions: record, change status, delete;
    - findings, artifacts, memory and task history;
    - archive.
- **Navigation**:
  - Work is added to `nav.ts` and the header, bottom navigation and command palette, but only when
    `GET /api/work/v2/status` says it is enabled for this person. The gate is loaded with `/api/me`, so the navigation
    does not jump.
  - The Chat | Work pill and the embedded WorkPane are removed from `ChatView.svelte`. A `?mode=work` link now goes to
    `/work`. Chat is otherwise unchanged.

## File map

| Path (under `web/`) | Purpose |
|---|---|
| `src/lib/work2/types.ts` | Contract types (PLAN 5.1): `Profile`, `Project`, `Conversation`, `Message`, `RunRec`, `AgentRec`, `WorkEvent`, `Mode`, `MODES`, `MODE_ORDER`, `ROLES`, `Delivery` … |
| `src/lib/work2/client.ts` | Typed REST wrappers over `lib/api.ts` (CSRF header on writes, `{code,message}` errors) |
| `src/lib/work2/frames.ts` | Pure stream parsing: SSE frames, frame to event, backoff, exec frames (unit-tested) |
| `src/lib/work2/sse.ts` | `follow()`: resumable SSE over fetch (`since` and `Last-Event-ID`), backoff, give-up on 4xx |
| `src/lib/work2/fold.ts` | Idempotent run reducer (`apply`, `seed`) and tree helpers |
| `src/lib/work2/store.svelte.ts` | `w2` rune store: models, profiles, projects, conversations, active runs, effective mode, role models |
| `src/lib/work2/gate.svelte.ts` | `gate` store and `loadGate(me)` for `/status` |
| `src/lib/work2/panel.svelte.ts` | Right-panel state and persistence |
| `src/lib/work2/conv.svelte.ts` | `ConvView`: one conversation, its runs, follow, steering and decisions |
| `src/lib/work2/term.svelte.ts` | The person's own workspace commands (exec and stream) |
| `src/lib/work2/handoff.ts` | Hands the first message from `/work` to the new conversation page |
| `src/lib/work2/format.ts` | Formatters (tokens, durations, dates, bytes, file kinds, CSV, status words and shapes, titles) |
| `src/lib/work2/fold.test.ts` | node:test unit tests for fold, frames and format |
| `src/lib/components/work2/*.svelte` | `WorkSidebar`, `WorkConversation`, `RunBlock`, `AgentTree`, `StatusMark`, `ToolRow`, `ApprovalCard`, `WorkComposer`, `ComposerControls`, `ChipMenu`, `ModelPicker`, `ModeMenu`, `RightPanel`, `AgentsPanel`, `FilesPanel`, `FileViewer`, `TerminalPanel`, `BrowserPanel`, `ArtifactsPanel`, `SourcesPanel`, `KnowledgeList`, `MemoryList` |
| `src/routes/(app)/work/**` | `+layout.svelte`, `+page.svelte`, `c/[cid]`, `p/[pid]`, `profile/[id]` |
| `playwright.work2-real.config.ts` (and `playwright.work2.config.ts`, which re-exports it), `e2e_work2/*.spec.ts` | Browser tests against the real backend (`backend/tests/work2_devserver.py --script web`), plus the screenshots |
| `docs/work2/screenshots/integration/*.png` | Screenshots against the real backend (`e2e_work2/shots.spec.ts`), 1440x900 and 390x844, light and dark |
| `docs/work2/screenshots/web/*.png` | The earlier set, taken against the mock |

The edits to shared files are all marked with a `---- work2:web ----` comment:

- `src/lib/nav.ts`: `PrimaryId` gains `'work'`, and the Work entry is shown when `extra.work` is set.
- `src/lib/session.svelte.ts`: `loadMe` awaits `loadGate(me)`.
- `src/lib/components/chat/AppHeader.svelte` and `src/lib/components/BottomNav.svelte`: Work is shown when `gate.enabled`.
- `src/lib/palette.svelte.ts`: Work entries are shown when the gate is open.
- `src/routes/(app)/+layout.svelte`: renders `WorkSidebar`, the sidebar toggle and new-conversation shortcut on Work
  pages, and the header title.
- `src/lib/components/Icon.svelte`: adds `link`, `panel` and `chevleft`.
- `src/lib/components/chat/ChatView.svelte`: the Chat | Work pill and WorkPane are removed.
- `e2e_media/web.spec.ts`: test 11 (the Chat | Work switch) is skipped.
- `package.json`: the `src/lib/work2/*.test.ts` unit tests are added to `test`, and an `e2e:work2` script is added.

## Exported interfaces

```ts
// sse.ts / frames.ts
type Conn = 'off' | 'connecting' | 'live' | 'retrying';
type FollowOpts = { since?: number; query?: Record<string, string | number | undefined>; onState?: (s: Conn) => void;
  onGiveUp?: (e: ApiError) => void; done?: () => boolean; defaultType?: string };
function follow(url: string, onEvent: (e: WorkEvent) => void, o?: FollowOpts): () => void;          // returns stop()
function frames(buf: string): { out: { id?: string; event?: string; data: string }[]; rest: string };
function toEvent(f: { id?: string; event?: string; data: string }, fallback?: string): WorkEvent | null;
const backoff: (fails: number) => number;                                                            // 500 ms … 10 s
function readExecFrame(ev: Record<string, any>): { text: string; exit?: number | null; end: boolean; error?: string; lost?: boolean };

// fold.ts: immutable; apply() returns the same object when nothing changed
function emptyRun(id: string): RunFold;
function seed(f: RunFold, r: RunRec): RunFold;
function apply(f: RunFold, events: WorkEvent[]): RunFold;
function leadId(f: RunFold): string | null;
function tree(f: RunFold): Tree;            // Tree = { a: AgentView; kids: Tree }[]
function crew(f: RunFold): string;          // "Lead, 3 researchers"
function roleLabel(role: string, plural?: boolean): string;
const isDone, agentActive, pendingApprovals, activeAgents, tokens; const OUTPUT_CAP: number;

// conv.svelte.ts
class ConvView {
  cid; conv; messages; phase; error; runs; current; conn; focus; pending; actionError;   // $state
  get live(): RunFold | null; get busy(): boolean;
  open(cid: string): Promise<void>; close(): void; loadRun(rid: string, live?: boolean): Promise<void>; replay(rid: string): void;
  setFocus(aid: string | null): void;
  send(text: string, kind?: Delivery, files?: { file: File; to: 'conversation' | 'knowledge' }[]): Promise<boolean>;
  dismiss(client_msg_id: string): void; stop(); pause(); resume(); approvePlan(rid: string); revisePlan(rid: string, tasks: unknown[]);
  cancelAgent(aid: string); decide(tcid: string, d: 'approve' | 'deny', note?: string): Promise<boolean>;
  update(b: Partial<Pick<Conversation, 'title' | 'permission_mode' | 'model_overrides' | 'archived'>>): Promise<boolean>;
}

// store.svelte.ts
const w2;  const gate;  function ensureWork(): Promise<void>;  function loadTree(): Promise<void>;  function loadActive(): Promise<void>;
function selectProfile(id: string): Promise<void>;  function effectiveMode(p: { profile?: Mode | null; project?: Mode | null; conversation?: Mode | null }): Effective;
function roleModel(role: string, ...levels): { id: string | null; from: string | null };  function modeAllowed(m: Mode): boolean;  function ceiling(): Mode;
// gate.svelte.ts
function loadGate(me: any, force?: boolean): Promise<void>;
// panel.svelte.ts
const panel; function showTab(t: Tab, sel?: Partial<{ agent; source; artifact; file; run }>): void; function closePanel(): void; function loadPanel(): void; function savePanel(): void;
// term.svelte.ts
function runCommand(o: WsOwner, command: string, cwd?: string): Promise<boolean>; function cancelCommand(id: string): Promise<boolean>; function forget(o: WsOwner): void;
```

`client.ts` exports one function per PLAN 5.1 route. These include `status`, `models`, the profile, project, knowledge,
memory, decision and conversation CRUD, `sendMessage`, `activeRuns`, `run`, `runEventsUrl`, `transcript`, `cancelRun`,
`pauseRun`, `resumeRun`, `revisePlan`, `approvePlan`, `cancelAgent`, `decide`, `browserSessions`, `screenshotUrl`, the
artifact URLs, `wsTree`, `wsFileUrl`, `wsUpload`, `wsDelete`, `wsText`, `wsExec`, `execStreamUrl` and `cancelExec`, plus
`errMsg(err)` and `unavailable(err)`.

## How to test

Everything runs on Aurora. Never run it on the workstation.

```sh
timeout 120 rsync -a --delete --exclude .git --exclude node_modules --exclude web/build --exclude .ci ./ aurora:/mnt/storage/semechka-work-dev/web/
ssh aurora   # then, in /mnt/storage/semechka-work-dev/web/web with PATH=~/work/node24/bin:$PATH
npx svelte-kit sync && npx svelte-check --tsconfig ./tsconfig.json --threshold error
node --test src/lib/work2/fold.test.ts
npx vite build
bash ../scripts/design-lint.sh
WORK2_E2E_PORT=89xx SEMECHKA_PY=~/work/semechka-h3refs/.venv/bin/python WORK2_SHOTS=<dir> \
  npx playwright test -c playwright.work2-real.config.ts   # system Chrome; starts the real dev server serving build/
```

The config starts `backend/tests/work2_devserver.py --script web` on `WORK2_E2E_PORT` (default 8793) with a fresh data
directory (`WORK2_E2E_DATA`, default `web/.e2e-work2-real`). `WORK2_E2E_SPEED` scales the scripted model's pace.

`node_modules` on Aurora must be a real copy (`cp -a`), not a symlink. Through a symlink, SvelteKit resolves `$lib` from
the generated `node_modules/$app/tsconfig.json` relative to the source checkout, so svelte-check fails on every `$lib`
import.

## Test evidence (Aurora)

Run on Aurora (`/mnt/storage/semechka-work-dev/web`, Node 24.19, system Chrome) at commit 'no repeated Models heading'.
Logs are in `.ci/` there.

| Step | Command | Result |
|---|---|---|
| Type check | `npx svelte-check --threshold error --output machine` | 1162 files, **0 errors, 0 warnings** |
| Unit | `node --test src/lib/work2/fold.test.ts` | **14/14 pass** (fold idempotence and replay, deltas and offsets, approvals, sources and answer, seed, SSE frames, backoff, exec frames, formatters, titles) |
| Build | `npx vite build` | passes; no a11y warnings in work2 files |
| Browser | `npx playwright test -c playwright.work2.config.ts` | **19/19 pass** in about 60 s |
| design-lint | `bash scripts/design-lint.sh` | exit 1 from existing files only; 0 findings in work2 files (see limitations) |
| AntiSlop | `antislop-audit.mjs src/lib/components/work2 src/routes/(app)/work --url /work, /work/c/<id>, /work/p/wpj_heat, /work/profile/wp_northwind` (1440x900 and 390x844) | **0 FAIL**, 176 REVIEW, all AS033 |

The AS033 items are the scanner looking for React `onClick`, while Svelte 5 uses `onclick` with a delegated listener. The
rendered pass confirms the delegated listener. The browser suite clicks every one of these controls.

At that commit the browser suite drove, through the real built app against the mock:

- send in Ask mode:
  - the activity line and a tree of 4 agents;
  - focus a researcher, which shows its detail and objective;
  - approve a file write;
  - deny the exec with a note, after which the lead's notice is shown;
  - the answer table with citations; clicking [3] opens Sources at 3 (6 items);
  - the Browser tab with the address and an ordered action log;
  - Artifacts.
- steering:
  - Send now gives "You, while it worked" and "The lead read your message";
  - Queue gives "Queued: starts when the current run ends", and that message's own run follows;
  - Pause, Resume and Stop, which ends "Stopped".
- Esc and Shift+Enter in the composer; Full Workspace Access with its confirmation; the cap shown on the chip.
- the model picker: a model that calls tools through JSON shows that limitation; an unusable model is disabled.
- the panel:
  - close and reopen;
  - drag-resize by -120 px and keyboard resize;
  - width and closed state kept across reloads.
- every panel tab:
  - Agents detail.
  - Files: CSV as a table; Markdown; download link; upload, view and delete with confirmation.
  - Terminal: `ls` with exit 0, an unknown command with exit 127.
  - Artifacts: a chart in an iframe with `sandbox=""`, the report rendered, download.
  - Sources: retrieved dates and the four finding groups.
  - More.
- profile settings:
  - save, then reload and see the values kept;
  - a knowledge note;
  - memory accept, edit and delete with confirmation.
- project settings:
  - objectives and mode saved and kept;
  - Full disabled above the profile;
  - record a decision and change its status;
  - findings and task history;
  - archive with confirmation.
- sidebar: switch profile, new project, rename and delete a conversation.
- shell:
  - the Work tab is in the navigation;
  - no Chat | Work switch in /chat;
  - `?mode=work` goes to /work;
  - the first-profile flow;
  - a missing conversation.
- phone at 390x844: the sidebar and the panel are sheets (390 px wide, full height); no sideways overflow.
- screenshots at 1440x900 and 390x844, light and dark, checked for sideways overflow and for console or page errors.

Screenshots taken against the mock at the time (`docs/work2/screenshots/web/`), reviewed by eye. The current set, against
the real backend, is `docs/work2/screenshots/integration/` (listed in `integration.md`):

- `new-{1440,390}-{light,dark}.png`
- `run-approval-{1440,390}-{light,dark}.png`
- `run-agents-sheet-390-{light,dark}.png`
- `done-sources-{1440,390}-{light,dark}.png`
- `done-agents-1440-{light,dark}.png`
- `done-top-{1440,390}-{light,dark}.png`
- `profile-{1440,390}-{light,dark}.png`
- `project-{1440,390}-{light,dark}.png`
- `sidebar-sheet-390-{light,dark}.png`
- `first-profile-1440-light.png`, `run-done-1440-light.png`, `panel-artifact-1440-light.png`, `panel-sources-1440-light.png`,
  `profile-settings-1440-light.png`, `project-settings-1440-light.png`

Fixed after looking at them:

- table cells split words ("Finlan d");
- the panel's tab row overflowed and hid the open tab;
- the agent tree appeared twice when the panel showed it;
- the phone composer chips wrapped into three rows;
- titles were cut mid-word;
- the run clock showed 0 s;
- an always-visible disabled save bar;
- a duplicated "Models" heading;
- an effect loop in the file tree that crashed the project page;
- the sidebar search's keyboard focus ring (AntiSlop FAIL).

## Known limitations and things not verified

- (Superseded by W7: the suite now runs against the real backend, and the differences it found are fixed; see
  `integration.md`.) At the time, everything was verified against the mock only. The open shapes were:
  - event payloads may be flat or nested under `payload`;
  - a delta's `offset`, when present, keeps replays idempotent;
  - exec stream frames are read as `event: output {text}` and `event: exit {exit_code}`; `chunk`, `stdout`, `stderr` and
    `data` are also accepted;
  - attachments are sent as `{workspace_path | source_id, title}`;
  - a project is archived with `PATCH {status: 'archived'}`.
- The Terminal tab cannot list the person's own past commands after a reload, because there is no list endpoint. Only
  this tab's commands and the agents' exec tool calls are shown.
- Findings exist only per project (PLAN 5.1), so a standalone conversation shows none.
- Elapsed times of running agents use the browser clock against server `started_at`. A skewed client clock shifts them.
- The shared `scripts/design-lint.sh` fails on the base branch because of existing files (`Thinking.svelte` gradient,
  blur in media and studio components, the "tint" keyword in imajutsu, emoji in the editor `Timeline`). None of its
  findings are in work2 files.
- The pre-existing `e2e_media/web.spec.ts` test 11 (the Chat | Work switch) is skipped, because that switch was removed
  deliberately.

## Integration notes

- The server should close the SSE stream of a finished run. The client also stops following once `run_status` is final.
- A queued message (`kind: 'queue'`) should get its own run soon after the current one ends. After a run ends the client
  polls the conversation up to 6 times (0.5 to 3 s apart) to pick up that run.
- Exec output: `GET /exec/{id}/stream` should send `exit` with `exit_code` at the end, or a frame with `state: 'lost'`.
- The gate: `GET /api/work/v2/status` is asked only by holders of `mode.work` (or `*`). Its `modes[].allowed` gives the
  administrator ceiling used for the effective mode.
- Pass `WORK2_E2E_SPEED` to make the scripted run faster or slower in the tests (the mock's `MOCK_SPEED` is gone).
