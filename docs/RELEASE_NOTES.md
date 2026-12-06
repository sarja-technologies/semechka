# Release notes

## 0.25.0 (Personalisation, Navigation & Interface Refinement)

Additive tables only (`wp_project_meta`, `chat_conversation_projects`, plus `film_nodes` / `film_productions` registered in `migrations.UNVERSIONED_TABLES` alongside `WORK2_TABLES`). Full details: `docs/work2/RELEASE_025.md` and `docs/ICONOGRAPHY.md`.

- **Comprehensive Account Personalisation with Server-Side Policy Enforcement**: Theme, curated/custom accent, bubble/assistant surface appearance, background colour/presets/uploads with scrim, sidebar appearance, density, font size, conversation width, reduced motion, default landing mode (`chat` or `work`), default Chat/Work/subagent models, reasoning, permission mode (bounded by `work2.max_mode`), research depth (bounded by `work2.max_research_depth`), disabled tools unioning, notifications, and keyboard shortcuts (`PATCH /api/me`, `POST /api/me/prefs/reset`, `POST /api/me/backgrounds`). Admin allow-policies (`theme.user_*`, `nav.user_home`, `models.user_defaults`, `work2.user_defaults`) enforce `403` on blocked mutations and dynamically clamp resolved preferences.
- **Universal `Ctrl + Space` Spotlight Command Centre**: Fixed plural `/api/search` category filters, added the `Knowledge` tab, split `Chats` vs `Work`, switched Work search deep-links to `/work/c/<cid>` & `/work/p/<pid>`, and added direct inline setting controls inside Spotlight without full-page redirects.
- **Rebuilt Left Sidebar & Unified Project Workspaces**: Quiet ChatGPT-inspired left rail with `Pinned`, `Projects` (`Show more` + drop targets opening `/work/p/<pid>`), and collapsible `Recents` with filter/compose controls, plain rows, `Move to project` context menus, and drag-and-drop. Both Chat and Work conversations can be created inside, searched inside, or moved into/between/out of projects preserving runs, messages, sources, and artifacts.
- **Simplified Model Chooser, Accessible Menus & Modern Iconography**: Clean inline model & effort pickers with optional toggled details, reusable `Popover` / `Menu` / `Select` primitives, interactive `PluginsPopover` and `FilesMenu`, uniform `24×24` (`1.75` stroke) SVG icons, and resolution of the `test_upgrade_020.py` `film_nodes` / `film_productions` downgrade table regression.

## 0.21.0 (Pictures and videos are separate pipelines)

No schema change. Full description: `docs/IMAGES_PIPELINE.md`.

- **Images no longer carry video machinery.** The Images screen, the chat composer's Picture mode, the editor's image generator and Imajutsu used the video resolution pipeline: a Quality tier
  (default 1080p), an "Enhance to 2K" copy and automatic AI/Lanczos enlargement of the finished picture. All of that is gone for pictures. A picture is stored exactly as the engine returned it.
- **Separate code, not hidden controls.** `MediaStudio` was split into `ImageStudio` and `VideoStudio`; the server has a picture request (`media_image`, `POST /api/media/image-jobs`) that refuses video
  settings and post-processing fields by name; `media_post` takes only video jobs. Videos behave as before.
- **Only what the model supports.** Sizes (and the shapes they make) and settings (negative prompt, steps, guidance, scheduler, speed, seed) come from what the engine published for the chosen model.
- **Upscaling is a separate, manual action** on a finished picture (Upscale on the result, or Imajutsu's Upscale). Plain scaling no longer adds a hidden sharpening step; sharpening is its own switch.
- Imajutsu's Generate no longer starts on "1080p, 16:9": it starts on the model's own size; saved projects that carried the old choice still open (the choice is dropped).
- Work Mode's `generate_image` no longer takes `quality`/`aspect`/`enhance_2k`; films, the queue and the chat route use the same picture validator.

## 0.14.0 (OpenJutsu Studio: Generation History, prompt composer, iPhone Photo as a model; a separate Video Editor)

No schema change (11): one new table (`editor_projects`) is created by `create_all`; rolling back is reinstalling the previous wheel (the table is simply unused).

- **OpenJutsu Studio** is the name of the place (navigation, heading, Experiments no longer lists "Video editor"). It has three ways of working in one page: **Pictures**, **Videos**
  (the generation screens, with the model's real limits) and **Replace in a video** (the earlier OpenJutsu flow, unchanged, same project links).
- **Generation History** under the form, from the real `media_jobs` table (`GET /api/history`, paged, newest first, per person): thumbnail, model, prompt preview, size, date, length,
  status; queued/running jobs show progress and refresh; a row opens to the full prompt, settings, references, errors and results, with Download, Open, Cancel, Delete and
  *Use prompt and settings*. Jobs started anywhere (Chat, Images and Videos, Imajutsu, Replace) are listed once; nothing is stored twice and nothing is invented (a no-save job says its
  prompt was not kept). New jobs also record the iPhone Photo preset and the person's own words.
- **Prompt composer**: a large, growing, resizable field with internal scrolling, preserved line breaks and a live word/character count; an expanded editor; the negative prompt is a
  separate "Leave out" field for models that have one; drafts (prompt, negative, model, iPhone Photo options) survive switching models, leaving the page and a reload.
- **iPhone Photo is a model**, listed in the picture-model list (Images page, OpenJutsu Studio and Chat), not a switch. Choosing it applies the existing preset on the model of the chosen
  quality (Fast, Best realism, Polished); the job, the history and drafts keep the iPhone Photo identity and the real model it ran on.
- **Video Editor** (`/editor`, `docs/VIDEO_EDITOR.md`): a timeline for any video in the Library (upload, drop, or pick from the Library, including generated results). Split, trim, join,
  reorder (drag or buttons), duplicate, remove; per-clip volume, mute, turn, mirror and crop; project shape (aspect, fit, frame rate) and volume; undo/redo; autosave with conflict
  detection; export to MP4 (H.264/AAC) or WebM (VP9/Opus) at a chosen size, quality and frame rate with ffmpeg on the server. The result is a normal Library video.

## 0.13.2 (MiniMax H3 reference pictures; OpenJutsu "target is too long" fixed)

No schema change (11). Needs the media engine that publishes `references: 9` and `mode_pictures.r2v: 9` for `minimax-h3`; against the earlier engine (two pictures) the same code
asks for no more than that engine says. Full description: `docs/H3_MULTI_REFERENCE.md`.

- **`'target' is too long.` fixed.** The Studio wrote the one "describe the subject" text into every engine input of the operation (`target`, which the engine limits to 120
  characters because it is what the tracker looks for, and `prompt`), and the engine's limit surfaced as the bare input name. Now the engine's own limit (published per
  operation) is shown beside the box with a live count, a description that is too long is stopped with a sentence naming the field, the length and the limit
  (in the Studio, the message box and the API), nothing is cut, and the advanced-swap `roles` text is refused instead of silently shortened.
- **Up to nine reference pictures for MiniMax H3.** In the one composer, a video model that takes references shows them as Image 1 ... Image 9 in the order shown: pick or drop
  many at once, add singly, reorder, remove, replace; small "Image N" chips write `<Picture N>` in the prompt. One picture is still a first frame unless marked a
  reference. The tenth picture is refused when added. Nothing is dropped silently any more (the conversation path used to send only the first picture of a video).
- **Studio: pictures to video.** "Make a video from up to nine pictures" starts a project with no source video (the engine's reference profile needs none); the Studio
  and the message box now use the engine's real count of nine for it (not the 64 it merely accepts).
- Work Mode: `generate_video` takes `inputs.reference_images` (1 to 9 files); the media API takes `references`; finished videos show which picture was Image N.
- Not wired: reference videos and reference audio (the model supports 3 + 3; the engine does not offer them yet).
- Rollback: reinstall the 0.13.1 wheel (no migration).

## 0.13.1 (one conversation, one composer; Experiments)

Web interface only. No backend, schema (11) or API change; the media, Work Mode, Imajutsu, OpenJutsu and Recon3D services are untouched.

- **One composer.** Chat is the only conversation page and has the only composer: text, attachments (pictures, videos, files, the Library), making
  pictures, editing a picture, and making videos, with the existing quality, aspect ratio, Enhance to 2K, length and model controls. Pictures and videos
  appear in the same thread with their progress, preview and downloads. This is the composer that the "Conversation studio" under Experimental had; it
  is back where it belongs, and `/experimental/studio` now opens the same conversation in Chat.
- **Work Mode at the top.** The Chat | Work switch above every conversation is unchanged, but the two sides now stay mounted: switching no longer drops a
  half-written message, an attached file, a reply that is being written, or a running agent.
- **Experiments.** The main navigation is Chat and Experiments. Experiments lists the advanced tools and the two full-screen pages (Images, Videos), which
  work as before. A picture chosen in the Library now opens in the Chat composer as the source of the next picture or video.
- **Reasoning, inline.** When a model exposes its reasoning, it appears above the answer as it is written: italic, muted, newest lines in view, no
  "Thinking" label, arrow or card. Only the latest few lines show; **Read more** opens everything the provider exposed, **Show less** goes back. A model
  that exposes nothing shows nothing (never an empty section). The text is exactly what the provider streamed; a provider that sends only a summary shows
  that summary. Reasoning is **not stored** (as before): it stays while the tab holds the conversation and is gone after a reload. The Work Mode timeline
  uses the same presentation.
- Rollback: reinstall the 0.13.0 wheel (no migration). `docs/UNIFIED_COMPOSER.md` has the details and the verification record.

## 0.8.0 (media composer: drag and drop, previews, trim and crop, OpenJutsu references in the composer)

Schema unchanged (11). New setting `media.upload_max_mb` (default 512). Needs `ffmpeg` and `ffprobe` on the server for videos. Full description,
routes, limits and rollback: `docs/MEDIA_COMPOSER.md`.

- **Attach anything visual.** Drag and drop (anywhere in the app), paste, the attach button, or the Library; several files at once; real progress,
  cancel and retry; large videos stream to disk (never held in memory) and are stored in a chunked encrypted format that supports byte ranges.
- **Cards, not file names.** Real thumbnails; videos show duration, resolution and size and play inside the card; a full viewer (zoom and pan, or a
  full player with scrubber, volume, speed, full screen, frame stepping, shortcuts) opens from the composer, the Library, results and sent messages.
- **OpenJutsu references stay in the composer.** One compact tray above the prompt holds the source video and reference pictures with their roles
  (from the engine's own schema), reorderable, with play / replace / edit / remove. Changing the operation keeps every file; unused ones are marked;
  impossible combinations are explained. Files go to the engine's real parameters (`video`, `refs`, in order).
- **Real trimming and cropping.** Timeline with frame thumbnails and draggable handles, exact times, crop presets (Original, 1:1, 16:9, 9:16, 4:3,
  Free) over the real video, preview, rotate and mirror for pictures. ffmpeg writes a new file; the original is untouched; "Use as source" puts the
  edited file into the same place, and that exact file is what the engine receives (byte for byte, tested).
- **Library.** Generated, uploaded and edited items together with thumbnails, filters, "Use in a new message", edit, download, delete; drop files on it.
- **Drafts survive.** Tray, roles, operation, model and text are kept per conversation across navigation and reloads.
- Fixes found while testing: an editing profile's settings now show only what the chosen operation uses (and switches are checkboxes); the words in
  the message box go to the operation's main text input (swap: "who is replaced"); older servers' profiles without `family` are recognised as OpenJutsu;
  the welcome text is no longer hidden behind a tall composer.

## 0.7.0 (Work Mode: engine tools, delegation, skills; UI integrated)

Merges the Work Mode backend (0.6.0) with its web UI and adds the second phase. Schema unchanged (11). Off until an administrator switches on
`work.enabled` and `modes.work.enabled`. Design, contract and implementation notes: `docs/WORK_MODE.md` (sections 9.8 to 9.10).

- **Engine tools for the agent.** `list_models` (only models the person may use, with the engine registry's readiness, loaded state, memory and
  capabilities; profiles such as OpenJutsu with their inputs), `resources` (free unified memory, loaded models, ledger holders, the person's own jobs and
  limits; cached for at most 5 s, no hardware audit), `generate_image`, `generate_video` (plain models and profiles; profile file inputs are workspace
  paths), `job_status`, `wait_job`, `cancel_job`. They use the same machinery and limits as the Image and Video modes: one admission gate
  (concurrency, daily limit, Library size, retention), the same jobs and encrypted assets, so results also appear in the Library. A generation tool
  reports success only after the engine job completed and the file is in the workspace and listed as an artifact; the engine's refusals and
  failures reach the agent in its own words. The timeline shows the engine's real progress and phase.
- **Delegation.** `delegate(model, task, files?)` gives a bounded sub-task to another model the person may use, through the same chat path as
  everything else (the engine decides which chat model is loaded). Depth (`work.delegation_max_depth`, 2), count per run
  (`work.delegation_max_count`, 8), a time limit (`work.delegate_timeout_s`) and a token cap (`work.delegate_max_tokens`); waiting-for-memory and
  refusal texts are shown. Reasoning models are asked not to think unless the agent says so.
- **Markdown skills.** `/api/work/skills` (list, create, read, update, delete, import, enable, disable), personal and organisation scope (organisation
  skills need `work.skills.manage`), name unique per scope, body up to 64 KB, text files up to 1 MB, encrypted. Front matter is read for four keys
  only; a skill can never change tools, network, approvals or limits. Sessions carry `skill_ids`; the prompt holds only each skill's name and
  description; `list_skills` and `read_skill` (which also copies the skill's files to `/work/.skills/<name>/`).
- **Seeded data (disclosed).** The first time an organisation lists skills after this upgrade, seven organisation skills are created: `coding`,
  `research`, `image-generation`, `video-production` (including how to call OpenJutsu and the MiniMax H3 territory note), `media-editing`,
  `document-creation`, `data-analysis`. Administrators can edit, switch off or delete them; deleted ones are not recreated. `semechka migrate --to 10`
  removes them with the skills table.
- **API now matches the UI.** Events are `{id, kind, run_id, step_n, summary, created_at, data}` with per-kind `data`; tool calls and results join by
  `call_id`; an answered approval appends a new approval event for the same step; `/state` has `jobs`, `active_run`, `usage`; `/files` is one level; times
  are ISO 8601; `/api/me` has `ui.operations.work`. A cancelled session accepts new messages. Full list of changes: `docs/WORK_MODE.md` 9.9.
- **UI.** Work screens (sessions, live timeline, files, artifacts, jobs, skills editor). Two fixes: approvals of different runs no longer merge, and a
  delegation shows why it is waiting.
- **Settings.** `work.delegate_timeout_s`, `work.delegate_max_tokens`, `work.engine_wait_s`. Work-only tools cannot be given to an assistant.

What is verified and what is not is stated in `docs/WORK_MODE.md` 9.10 (backend tests, and real runs on the Spark staging instance with real engine
models). The Work UI itself was exercised against a mock and in the mock screenshots; it has not been used by a person on staging.

## 0.6.0 (Work Mode: backend core)

Backend only (no UI yet); schema 10 -> 11, additive. Off until an administrator switches on `work.enabled` and `modes.work.enabled`.
Design and contract: `docs/WORK_MODE.md` (implementation notes in section 9).

- **Sessions with their own container.** Each Work session owns one locked-down container (no network, read-only root, `/tmp` tmpfs, user 65534,
  no capabilities, pids/memory/CPU limits) and a persistent named volume at `/work`. Created lazily, stopped when idle, adopted at start-up,
  removed with the session. Image `semechka-work:1` (`work-image/`, built by `scripts/spark/work_image.sh`).
- **Real tools, host-side.** `work_shell`, `work_python`, `work_read_file`, `work_write_file`, `work_edit_file`, `work_list_dir`,
  `work_search_files`, `work_git`, `work_publish_artifact`, `work_note`. Every path is resolved inside the container and must stay under `/work`
  (symlink escapes are refused); output is capped with head and tail kept; the workspace has a size quota that is checked before writes and
  commands and enforced while a command runs.
- **Runs on the existing loop.** A message becomes an agent run (job kind `work`), with the conversation so far and a bounded durable state
  block. Pause, resume, cancel, approvals (`contained` or `ask` autonomy), a timeline of events with long-poll, and recovery after a restart.
- **API.** `/api/work/...` (options, sessions, messages, pause/resume/cancel, events, state, approvals, files, artifacts, save-to-library).
  Owner-only, mode-gated, CSRF-protected.
- **Permissions and settings.** `mode.work`, `work.network` (by name, administrators), `work.skills.manage`; mode `work`; `work.*` settings.
  Upgrading grants the new permissions to administrators only; nobody else gains anything.
- **Schema.** `work_sessions`, `work_messages`, `work_events`, `work_artifacts`, `work_skills`; `agents.kind`; `agent_runs.session_id`.
  `semechka migrate --to 10` removes them (workspace volumes must be removed from the container runtime, see `docs/WORK_MODE.md`, 9.7).

## 0.5.12 (editing profiles: OpenJutsu and similar)

Backend and UI; no schema change. Needs a Sarness engine that provides `/v1/registry` and `/v1/profiles/{id}/jobs`; on an older engine nothing changes.

- **Profiles appear as video models.** A composite capability the engine publishes (for example "OpenJutsu - MiniMax H3") is offered in Video with the
  engine's own readiness. One the engine reports not ready cannot be started, and the reason it gives is shown.
- **A form from the engine's schema.** Choosing a profile replaces the picture/video settings with a form built from the `inputs_schema` the engine publishes:
  source video, reference pictures, numbers and choices. Send stays off, with a plain reason, until required inputs are present.
- **`POST /api/media/profile-jobs`** (multipart: `model_id`, `inputs` JSON, `file:<input>` parts). Inputs are validated against the engine's schema and
  `media.profile_upload_max_mb` (default 512), the files go to the engine, and an ordinary durable job runs; the result is collected and stored (encrypted)
  like any generation and appears in the Library. The plain `/api/media/jobs` refuses profiles.
- Model licences travel with the profile (OpenJutsu uses MiniMax H3, whose licence excludes the EU, UK, South Korea and the USA).

## 0.5.11 (embedding: inputs over the model's token limit)

Backend only; no schema change. A single input longer than the embedding server's per-slot context (for example 6000 characters of digits or
CJK) used to make the server refuse the whole batch, so all 16 vectors were lost and search fell back to keyword.

- **Isolation.** Only an HTTP 400/413/422 on a batch triggers recovery; the items are retried one at a time so good inputs keep exactly their
  vectors. Ordinary batches are unchanged: same requests, bit-identical vectors, no extra round trips.
- **Splitting.** An input the server still refuses is counted with the server's `/tokenize`, cut into overlapping token windows that fit the
  limit read from `/props` (per slot), embedded, and combined (mean, re-normalised) into one vector, so `embed()` still returns one vector per
  input. At most 8 windows; a longer tail is dropped with a warning and a `truncated` report. Failures name the input and are raised only after the
  others were attempted. `embed_with_report()` and `STATS` expose what happened; logs never contain text.

## 0.5.10 (model access labels, neutral product naming)

Backend and UI only; the database schema is unchanged.

- **Model badges describe access, not the model.** The picker's single "Restricted" tag was shown whenever someone reached a model
  only through `models.use_all`, which includes every newly discovered model (discovery inserts them disabled) and every model
  without a grant for the viewer's role. It never looked at what the model is, so abliterated, uncensored, fine-tuned and locally hosted
  models were affected only when an administrator had not enabled or granted them. Catalog rows now carry `access`
  (`offered`, `not_enabled`, `access_restricted`, `unavailable`), `access_label` and `access_note` that name the real cause. `restricted`
  stays in the response for older clients with the same meaning. Whether a model is loaded, loading or runnable is unchanged and comes from
  the engine's `state`. Access rules themselves are untouched.
- User-facing messages no longer name the framework ("Cannot reach the server."); the product name comes from `brand.*` settings.
- `scripts/spark/brand_rename.py`: operator-side, audited update of the product name on one instance.

## 0.5.9 (Schemra integration)

Adds the authenticated `/schemra/` route to Schemra, the separate local AI training lab, and brings the earlier proxy branch onto the
0.5.8 line. **Off by default**: `schemra.enabled` is false (every `/schemra/...` answers 404), and no existing role gains a permission
on upgrade. The database schema is unchanged. Guide: [SCHEMRA_INTEGRATION.md](SCHEMRA_INTEGRATION.md).

- **Same-origin reverse proxy at `/schemra/`** to a Schemra on this machine (loopback only), streaming bodies and event streams, with
  HMAC-signed identity headers (user, role, time, nonce) that Schemra verifies; Semechka's session, CSRF/same-origin rule, rate limit
  and hash-chained audit apply; cookies and browser-supplied identity headers never reach Schemra.
- **Permissions** `schemra.view` (read-only), `schemra.operate` (chat, boards, agents, training), `schemra.admin`; the strongest one
  held decides the role sent. Schemra enforces the role per route on its side, including direct API routes.
- Settings `schemra.enabled`, `schemra.upstream`, upload/rate/timeout/audit/CSRF options; the shared secret is a file
  (`SEMECHKA_SCHEMRA_SECRET_FILE`, default `<data dir>/schemra-proxy.secret`, mode 0600), never a setting.
- Sign-in with `?next=/schemra/...` loads the lab after login instead of routing to it inside the app.

## 0.5.8 (Trinodal AI integration)

Adds the Semechka side of Trinodal AI, a separate modular AI system. Everything is inert until an administrator configures it:
`trinodal.url` is empty by default, no existing role gains a permission, and the database schema is unchanged (10).
Guide: [TRINODAL.md](TRINODAL.md).

- **Same-origin management UI at `/trinodal/`.** A streaming reverse proxy serves Trinodal's single-page UI, JSON API and
  event streams on Semechka's origin. Permissions are checked in the backend per request class (`trinodal.view` reads,
  `trinodal.train` changes, `trinodal.admin` for `/api/admin/*`); changes need the CSRF token and a same-origin request; the
  service token lives in a file on the server and is never exposed; headers are allow-listed in both directions so Semechka's CSP
  stays unchanged; limits, rate limits and audit events (no bodies) apply.
- **Three new sensitive permissions**: `trinodal.view`, `trinodal.train`, `trinodal.admin`. No wildcard grants them. New
  installs give Owner all three and Platform Admin view and train. **Existing instances are not changed on upgrade**: an owner
  grants them through the ordinary, audited role edit (TRINODAL.md).
- **Trinodal as a local chat model.** The Sarness backend option `local_endpoints` (for example `["trinodal"]`) marks the models
  of those engine endpoints as not external, so the egress policy and the "external service" notices no longer apply to a service
  on this machine. Other endpoints of the same engine stay external. Editable in Administration → Backends.
- **Node path in the technical details.** A Trinodal reply's run record (nodes, route, trace id, language core, timings) is kept
  with the message and shown only to people holding `tech.node.name`, `tech.job.trace`, `tech.runtime.name` or
  `tech.perf.duration` for the matching part, as "Path: conversation → mathematics → conversation" and rows, in the live reply,
  the saved thread and exports.
- **Navigation**: a "Trinodal" entry (Dashboard, Network Explorer, Training Studio, Training Jobs, Evaluations; training links only
  with `trinodal.train`) for people with `trinodal.view`, in the conversation sidebar and the account menu, and in the command
  palette.
- New settings `trinodal.url`, `trinodal.max_upload_mb`, `trinodal.max_download_mb` (edit permission `trinodal.admin`), and the
  environment variables `SEMECHKA_TRINODAL_TOKEN_FILE` and `SEMECHKA_INSTANCE_NAME`.
- New models named like their endpoint (`endpoint:trinodal:trinodal`) are called `trinodal`, and the developer "Trinodal AI" is
  recognised (lettermark).

Not verified: the real Trinodal service, UI and engine registration (test doubles only; see KNOWN_LIMITATIONS.md).

## 0.4.0 (2026-10-25)

Semechka 0.4.0 is a self-hosted, single-organisation release. It has had no independent security review. Read
[KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md) before deploying. This is the first tagged release, and it also contains
everything built for 0.3.0, which was never merged or tagged separately.

### New since 0.3.0
- **Deployment presets:** Personal, Business and Managed Private Hosting, plus Custom, where the owner chooses
  each value in the first-run wizard.
- **Interface:** neutral Light and Dark themes (plus Graphite and Custom). A redesigned chat layout with a compact
  composer. Enter or Ctrl+Enter sends, as configured. Prompt history is optional (Alt+Up/Down).
- **Model picker** built only on what the engine reports: search, sections, favourites, administrator-controlled
  names, groups, order, pins, hidden and restricted models. Nothing is ranked. Developer logos appear only where
  their owners allow it; other developers get lettermarks.
- **Engine panel (Running tab):** live memory, the chat model the engine holds, the picture/video worker, and the
  engine's job queue. Other clients' jobs show their kind and status only. Administrators can unload a model
  (refused while a reply is being written) and stop the picture/video worker to get its memory back (refused while
  it works or jobs wait).
- **Model permissions split:** `models.view_all`, `models.use_all`, `models.status.view`, `ops.model.load`,
  `ops.queue.view`. All enforced on the server and audited.
- A real "Page not found" page. People can go back to the organisation's default theme.

### Release hardening
- **Replies are protected from model switches as far as the engine allows.** Engine 0.4.0 holds one chat model for
  every client and switches it on any request for another model, even mid-reply, with no way to reserve it. So:
  - Loading a chat model ahead of time is turned off for the Sarness Engine.
  - The queue never runs replies on two different chat models at once.
  - Before a reply that would make the engine switch, Semechka waits until no client is mid-reply. If that takes
    longer than the queue's wait limit, it gives up without switching.

  This narrows the window but does not close it; see "Known limitations" below.
- **Sign-in could answer before its session was stored.** With FastAPI 0.118 and later, changes were committed after
  the response was sent, so a client that called the API at once could get 401. A failed commit also answered 200.
  Every change is now committed before the answer. FastAPI 0.121 or later is required.
- **The setup token is no longer written to service logs.** It is shown only in a terminal; otherwise the server
  names the owner-only file that holds it.
- **Deployment verification removes what it creates.** It deletes only its own test conversation, by its id, and
  checks the list is unchanged.
- **Firefox:** the whole browser suite, including accessibility checks, passes in Firefox 158 as well as Chrome.

### Upgrading
- Database schema 5 → 6, migrated on first start. A program older than its data refuses to start.
- The installer keeps a snapshot of the data before every update. To roll back:
  - `./install.sh --rollback --restore-data` goes back to 0.3.0 together with its data.
  - `--restore-data` on its own is for a program that was already rolled back and refuses to start.

  Rehearsed three times on a copy of a production instance (DEPLOYMENT_EVIDENCE.md).
- Roles that managed models receive the new model permissions; other roles receive none.

### Known limitations (summary)
- **Engine-level limitation: cross-client scheduling is not completely safe.** The engine's status and the request
  that makes it switch are two calls, so a reply another program starts between them can still be cut off. Clients
  that do not run Semechka do not wait. A GPU-layer difference the engine does not report is not predicted. Only an
  engine-side lease or reservation would close this.
- **Large models are untested through Semechka:** Qwen3 Coder Next (about 55 GB by the engine's estimate),
  gpt-oss-120b, Hermes 4 70B, and the 50–126 GB video models.
- **The picture/video worker keeps memory** after its models are freed, until an administrator stops it. The next
  picture or video then starts it again, more slowly.
- **Not tested:** screen readers, Safari, phones measured directly, PostgreSQL, Docker packaging, the CI workflow.
  There is no load progress, because the engine reports none.
- **Setup tokens in old service logs:** journals of installs made before 0.4.0 can still contain previously printed
  setup tokens. Each stops working once the wizard is completed or the server restarts.
- **Superseded commit subject:** one development commit is titled "model load/unload that never cuts off a reply".
  That claim was withdrawn in the hardening pass above.

### Verification
- Backend: 296 passed, 8 skipped (opt-in real-backend tests).
- Playwright: 78 passed in Chrome and 78 passed in Firefox 158.
- Design lint and contrast check: pass.
- Deployed to a DGX Spark (two instances, one shared Sarness Engine 0.4.0). `verify_deployment.py`: 35 passed;
  `spark_salted_check.py`: 14 passed.

Details: DEPLOYMENT_EVIDENCE.md, REQUIREMENTS_TRACEABILITY.md.
