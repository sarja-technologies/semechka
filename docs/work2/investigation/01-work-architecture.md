# 01 - Existing Work architecture and technical debt

Scope: worktree `/home/dembele/Documents/GitHub/semechka-work2` (branch `feature/work-overhaul`, HEAD `09913e1`, package version 0.21.0 = what runs on Spark Salted).
Method: read-only source reading, `git log`, and read-only SQLite queries (settings, row counts, role/permission names) on the Spark. No conversation content was read. Anything not checked is marked UNVERIFIED.

---------------------------------------------------------------------------------------------------------

## 0. Executive summary

1. **There are two Work implementations in the tree. Only one is live.**
   - **Live ("Work on Goose")**: `goose_svc.py` (1129 lines), `goose_acp.py` (200), `goose_proxy.py` (239), `goose_runtime.py` (123), `models_goose.py` (46), `routers/work_goose.py` (272), `web/src/lib/workmode/*`, `web/src/lib/components/workmode/*`. Upstream Goose 1.58.1 binary runs as `goose acp` inside one rootless-Docker container per *conversation*; Semechka speaks ACP over `docker exec -i` stdio, persists events, relays approvals.
   - **Dead-in-the-UI ("custom Work Mode")**: `work_svc.py` (1285), `work_tools.py` (550), `work_engine.py` (820), `work_delegate.py` (222), `work_prompt.py` (216), `routers/work.py` session routes, `agent_svc.py` run loop (Work extension), tables `work_sessions/work_messages/work_events/work_artifacts`. Routes are still **mounted** (`app.py:160` registers `work.router`, `work.skills_router`, `work_goose.router`) and startup still runs `work_svc.startup` + `work_svc.sweeper` (`app.py:110-111`), but no web code calls `/api/work/sessions`. It is gated by `work.enabled` (default false); **Salted has it off and 0 rows in all four tables.**
2. **The "3 models" restriction is a file, not code policy**: `goose_svc.verified()` (`goose_svc.py:129-134`) keeps only entries of the operator-maintained `~/spark-llm/models.verified.json` (setting `goose.verified_file`) whose `coding_agent_compatible` is literally `true`. Today that is **4 models** (qwen3-coder-next, qwen3.6-35b-a3b, gpt-oss-120b, qwen3.8-27b); for a non-admin only the ones that are also *enabled in the catalogue* survive (2 on Salted). See section 6.
3. **Salted**: `goose.enabled=true`, `modes.work.enabled=true`, but the permission `mode.work` is held **only by the `platform_admin` role** (migration 11 grants it nowhere else; `member`, `owner`, `org_admin`... do not have it). So today Work is admin-only on Salted. Roasted: nothing set (off). Staging: both old and new switches on.
4. **What the user sees**: a `Chat | Work` radio inside every conversation (`ChatView.svelte:161-166`); Work shows a single-column agent timeline (reasoning, tool cards, approval cards, diff card, files panel), a task box with model select and approval-mode select. No profiles, projects, memory, knowledge, research tools, browser, subagents, background list, or settings screen. Skills have an API (`/api/work/skills*`) but **no web UI at all** and `WorkPane` never passes `skills`.
5. **Fundamental limits of the live design for the overhaul**: one Goose process = one model per session (gateway pins it), one session per conversation, no multi-agent orchestration owned by Semechka (Goose-internal subagent behaviour UNVERIFIED), in-process threads (`Live`), single Semechka worker, durable only to the extent of the event table: a Semechka restart *interrupts* a running turn (it is not resumed), chat context is not given to Work and Work context is only mirrored back as final text.
6. **Reusable for a new orchestrator** (section 9): container lifecycle/volume/file helper (`work_runtime.py`, `goose_runtime.py`), per-session unix-socket model gateway (`goose_proxy.py`), event table with monotonic seq + SSE/long-poll + transcript fold (`models_goose.GooseEvent`, `routers/work_goose.events`, `web/src/lib/workmode/fold.ts`), approvals with timeout, checkpoint/diff (`work-image/goose/ckpt.py`), the durable job queue (`jobs_svc.py`), the hash-chained audit, skills service (`work_skills.py`), engine tools of the dead loop (`work_engine.py` image/video generation with budgets and idempotency).

---------------------------------------------------------------------------------------------------------

## 1. What the user sees today

### 1.1 Entry
- `web/src/lib/components/chat/ChatView.svelte`: line 31 `let mode = $state<'chat'|'work'>('chat')`; 161-166 the radiogroup with `Chat` and `Work` buttons (`data-testid="mode-switch"`); 168-171 `WorkPane` is mounted on first use (`workSeen`) and kept (hidden with class `off`) so a draft/agent survives switching. The mode is remembered per conversation in `localStorage` (`readMode`, line 36). `setMode('chat')` calls `thread.reload()` to pick up the mirrored messages (line 41).
- The Work button is **always rendered**, regardless of permission. A person without `mode.work` clicks it and `WorkPane` shows the 403 text from the server ("Your group has no access to Work Mode." via `unavailableFrom`, `client.ts:36-46`). (The `ui.modes.work` object exists in `services.MODES` but ChatView does not read it for the switch.)
- A conversation must be saved: `workable={!thread.ephemeral}`; no-save conversations show "Work Mode needs a saved conversation" (`ChatView.svelte:45`).
- Old URLs: `routes/(app)/work/+page.svelte` redirects to `/chat?mode=work`; `routes/(app)/workspaces/+page.svelte` redirects to `/chat` (both 7 lines). Commit `5d4fed7` (2026-11-10) removed the standalone pages.

### 1.2 The Work pane (`lib/components/workmode/WorkPane.svelte`, 174 lines)
- Phases: `loading | unavailable | empty | ready` (`store.svelte.ts:14`). Intro text states "It has no internet" and the approval mode.
- Timeline items (from `fold.ts`): user, assistant (markdown, collapsible reasoning via `Thinking`), `ToolCard` (shell/edit/write/tree/read_image, live output), `ApprovalCard` (allow once / always, deny once / always), `ChangesCard` + `DiffView` (turn-level git-checkpoint diff from `GET .../changes/{turn}`), model-loading lines, notices, errors, turn-end lines.
- Dock: status line (starting / loading model with seconds counter / waiting approval / running), optional `FilesPanel`, textarea (Enter sends, Esc cancels), **Model select** (only `status.models`, i.e. coding-verified), **Approval select** (`ask | smart | auto` from `goose.autonomy_choices`), send/stop button, footer: context usage "used of size", `Files`, `Stop sandbox`.
- Not present: session list / history browser for Work, profiles, projects, memory, knowledge, skills picker, MCP picker (API supports `mcp` and `skills` in `POST session` but UI sends only `model` and `autonomy`, `store.svelte.ts:99`), attachments (the `attachments` field of `prompt` is accepted and ignored, `WORK_MODE_GOOSE.md` reality notes), file upload UI (API `PUT .../files` exists; `uploadFile` is in `client.ts` but nothing in the pane calls it - UNVERIFIED by grep of all svelte, only `FilesPanel` lists/download), background-task view, per-agent view.
- Dead web code: `web/src/lib/work/types.ts` (108 lines, types of the *old* `/api/work/sessions` UI) is unused; `web/src/lib/work/format.ts` is still imported, but only for `formatDuration` by `components/studio/inspector/NodeList.svelte` and `ComfyGraphView.svelte` (misplaced utility).

---------------------------------------------------------------------------------------------------------

## 2. Request / event flow, end to end (live Goose path)

```
Browser (WorkPane / WorkRun store)
  1. GET  /api/work/goose/status                         -> goose_svc.status        (goose_svc.py:1104)
  2. POST /api/work/goose/conversations/{cid}/session    -> ensure_session          (goose_svc.py:210) creates work_goose_sessions row only
  3. GET  .../events?since=N   (fetch+ReadableStream SSE, client.ts followEvents) -> routers/work_goose.events
  4. POST .../prompt {text}                              -> goose_svc.prompt        (goose_svc.py:1013) -> Live.start_turn (788)
        -> returns 202 {turn_id, seq}; everything else is asynchronous
Server thread "goose-turn-<wid>" -> Live._run_turn (863):
  a. _load_model (814): GET router /v1/models; if unloaded POST router /models/load, poll every 2 s up to goose.model_load_timeout_s (420)
  b. ensure_process (572): create/start container gwork-<id> (docker run via relay), docker volume, kill stale goose,
     start per-session unix-socket ModelGateway, write goose custom provider JSON + skills into the volume,
     spawn `docker exec -i -w /work -e ... gwork-<id> /usr/local/bin/goose acp` (AcpPeer), ACP initialize,
     session/load (resume by stored goose_session_id) or session/new, session/set_mode
  c. _checkpoint "a" (shadow git inside the container via /opt/semechka/ckpt.py snap)
  d. ACP session/prompt (blocking, no timeout; a threading.Timer cancels after goose.turn_timeout_s=3600)
       Goose -> LLM: http://127.0.0.1:8081 (llm_forward.py in container) -> /run/llm/llm.sock -> goose_proxy.ModelGateway (in Semechka process)
                  -> router http://127.0.0.1:8080/v1/chat/completions with router key (never inside the container)
       Goose -> Semechka: ACP notifications session/update (agent_message_chunk, agent_thought_chunk, tool_call, tool_call_update[live_output], usage_update, session_info_update)
                          and the request session/request_permission (blocks Goose until answered)
  e. _on_notification (668ff) -> Live.buffer/flush (coalesced ~10/s) -> Live.emit (451) -> INSERT work_goose_events (payload AES-GCM encrypted per org)
  f. _on_request (748): creates Approval, emits approval_request, waits on threading.Event up to goose.approval_timeout_s (900), then replies ACP outcome
  g. after prompt returns: flush, cancel pending approvals, _checkpoint "b", ckpt diff a..b -> files_changed event + encrypted change set file under <data>/work_goose/<wid>/<turn>.enc
  h. _mirror (973): INSERT two ordinary chat Messages (user prompt, concatenated assistant text) with meta {"work": {session, turn}} under conv.active_leaf
  i. emit turn_end{stop_reason, usage}, state idle; clear sessions.current_turn_id
Browser: SSE generator (routers/work_goose.py events) polls the DB every 250 ms per open stream (`asyncio.to_thread(_poll)`; `Manager.cond/notify` exists but SSE does not use it), 15 s ping; client folds events with fold.apply (seq-idempotent), rAF-batched.
Approvals: POST .../approvals/{id} {decision} -> goose_svc.approve (1040) -> Live.resolve -> sets Event -> _on_request returns ACP option id.
Cancel: POST .../cancel -> Live.cancel (953): session/cancel notify; hard-kills the process after 10 s; measured 0.4 s in evidence.
Files: GET/PUT/DELETE .../files* operate directly on the container volume through DockerRuntime helper (work_runtime FS_HELPER).
```
Facts to keep in mind:
- Concurrency inside a turn is plain Python threads; `Live` objects live in `Manager.live` (a dict in the process, `goose_svc.py:347-391`). A second Semechka worker process would not see them (single worker is already a documented constraint, DECISIONS.md D1/D2).
- `Live.emit` opens a new write transaction per event; ~92% of Salted's 711 stored events are `reasoning_delta` rows (666) -> write amplification of reasoning streams.
- Events table id is a global autoincrement, used as per-session `seq` (strictly increasing, not contiguous).

---------------------------------------------------------------------------------------------------------

## 3. Data model

### 3.1 Live path (`backend/semechka/models_goose.py`, tables created by `Base.metadata.create_all`, no migration)
`work_goose_sessions` (class `GooseSession`): `id` (`wg_...`), `conversation_id` (unique, no FK on purpose), `user_id`, `org_id`, `goose_session_id`, `model` (router model id), `autonomy` (ask|smart|auto), `mcp` JSON, `skills` JSON, `title_enc`, `container`, `current_turn_id` (non-null = a turn was running; used for crash detection), `last_error`, `created_at/updated_at/last_active_at/deleted_at`.
`work_goose_events` (`GooseEvent`): `id` autoincrement PK (the `seq`), `session_id` FK cascade, `type` (24), `turn_id`, `payload_enc`, `created_at`; index `(session_id, id)`.
Other state: Goose's own session/DB inside the volume (`/work/.home/goose`), shadow git repo `/work/.home/shadow.git`, change sets under `<data_dir>/work_goose/<wid>/<turn>.enc`, in-memory approvals/process (lost on restart).
Mirroring: `messages` rows with `meta.work = {session, turn}` (only user prompt + final answer text, written once at turn end).
Per-person cap `goose.max_stored_per_user` = 20 sessions (`ensure_session`, `goose_svc.py:210`).

### 3.2 Dead path (`models_work.py`, migration 11, `migrations.py:419-481`)
`work_sessions` (title, objective_enc, state_enc, model_id, agent_id, status, container_name, volume_name, container_state, has_workspace, network none|internet, autonomy contained|ask, skill_ids, limits, active_run_id, timestamps), `work_messages` (session_id, seq, role, content_enc, run_id), `work_events` (kind, run_id, step_n, summary, payload_enc), `work_artifacts` (path, name, mime, size, sha256, stored_asset, library link), `work_skills` (**live and shared**: scope org|user, name, title, description, category, body_enc, files_enc, enabled). Extra columns added by migration 11: `agents.kind` ('cloud'|'work'), `agent_runs.session_id`. Migration 11 also grants `mode.work`, `work.network`, `work.skills.manage` to `platform_admin` (and the latter two to `owner`) and creates one hidden internal workspace + hidden `Agent` per org (`work_svc.ensure_agent`, line 166).
Salted row counts (2026-11-29): `work_sessions` 0, `work_events` 0, `work_messages` 0, `work_artifacts` 0, `agents` 0, `agent_runs` 0, `jobs` 0, `work_skills` 7 (the 7 built-in org skills: coding, research, image-generation, video-production, media-editing, document-creation, data-analysis), `work_goose_sessions` 1, `work_goose_events` 711, `conversations` 142, `messages` 499, `users` 10, `orgs` 1. DB schema version (meta) 13. Staging has 8 Goose sessions.

### 3.3 Cloud agents / "workspaces" (the *other* meaning of the word)
`WORKSPACES.md`: "Workspaces" in current Semechka = **cloud workspaces** (org -> workspace -> files, contexts, agents, knowledge, ACLs, memory, job queue; `models_tenancy.Workspace`, `models_files.File/Job/Context*`, `models_agents.Agent/AgentRun/AgentStep/AgentMemory/AgentVersion`). This is a ready tenancy/permissions/file/search substrate that "Projects inside Work Profiles" could reuse or deliberately avoid; the name collision with "Work Profile / Workspace" in UI copy must be resolved.

---------------------------------------------------------------------------------------------------------

## 4. Backend component inventory (line counts measured, `wc -l`)

| File | Lines | Status | What it is |
|---|---|---|---|
| `goose_svc.py` | 1129 | LIVE | Config (`Cfg`, `cfg` 77), gate (90), model discovery (`router_models` 119, `verified` 129, `allowed_models` 137), session CRUD (210/242/257), `events_since`/`transcript` (270/282), `Approval`, `Manager`, `Live` (process, ACP handlers, turns, mirror), entry points `prompt/cancel/approve/stop/delete/read_changes/status` |
| `goose_acp.py` | 200 | LIVE | `AcpPeer`: newline-JSON-RPC client over a child's stdio (reader+stderr threads, request/response matching, notifications, agent->client requests) |
| `goose_proxy.py` | 239 | LIVE | `ModelGateway`: unix-socket HTTP server; allows only POST `/v1/chat/completions` + GET `/v1/models`; attaches the router key, pins model to allow-list, 16 MB body cap, `MAX_CONCURRENT=4` (line 35) |
| `goose_runtime.py` | 123 | LIVE | `GooseRuntime(DockerRuntime)`: `docker run` flags (see 5.2), `gwork-` names, `goose_argv`, `kill_goose`, `run_in` |
| `work_runtime.py` | 1095 | LIVE (shared base) | `WorkRuntime` ABC, `DockerRuntime`, `LocalDirRuntime` (TEST DOUBLE), and `FS_HELPER` (python program run in the container for list/stat/read/write/delete/search/exec/spawn/jobstat/killall) |
| `sandbox_svc.py` | 249 | LIVE (used by cloud agents `python`/`shell` tools and for `_env(host)`) | One short-lived `--rm` container per call; limits dataclass |
| `work_skills.py` | 517 | LIVE (shared) | Markdown skills service (front matter parser, org/user scope, 7 built-ins `ensure_builtin`, `check_ids`), plus 2 old-loop tools `t_list_skills/t_read_skill` |
| `models_goose.py` | 46 | LIVE | tables above |
| `routers/work_goose.py` | 272 | LIVE | 16 routes under `/api/work/goose` (status, session CRUD/stop, prompt, cancel, approvals, events SSE/long-poll, transcript, changes, files list/content/put/delete) |
| `routers/work.py` | 471 | skills routes LIVE (`skills_router`, gate `skills_gate`: old OR goose gate), session routes DEAD | |
| `work_svc.py` | 1285 | DEAD in function, **still imported by live code** | `enc`, `dec`, `instance_id`, `user_org`, `purge_sessions`, `purge_user` are used by `goose_svc` (line 25, 163-169), `tenant_ops_svc.py:138`, `routers/admin_people.py:268,316`. Importing `work_svc` also registers all old tools (`work_svc.py:1284-1285`) |
| `work_tools.py` | 550 | DEAD except `norm_path`, `guess_mime`, `scrub` (imported by routers) | custom tools: shell, python, read/write/edit/list/search_files, git (whitelist), publish_artifact, note |
| `work_engine.py` | 820 | DEAD | host-side engine tools: `list_models`, `resources`, `generate_image`, `generate_video`, `job_status`, `wait_job`, `cancel_job`, with idempotency key `request_key`/`same_request`, per-run budgets |
| `work_delegate.py` | 222 | DEAD | `delegate(model, task, files)` helper-model call with depth/count/timeouts |
| `work_prompt.py` | 216 | DEAD | system prompt for the JSON-action loop (JSON object per turn, `{"tool":..}` / `{"final":..}`) |
| `agent_svc.py` | 1400 | LIVE for Cloud Agents/Assistants "agents" mode; Work extension DEAD | "Cloud agents": workspace-scoped agents with `AgentAuthz` (user AND agent authority), tool registry `TOOLS` (search/list/read/table/stats/calc/doc/sheet/deck/text/remember/recall/python/shell/fetch), run loop on the job queue (`handle_agent` 1181), approvals, memory. Loop protocol is **JSON-in-text, one tool per step** (`parse_action_ex` 751), not native tool calling; `RunExtension` seam (72) is the only Work coupling |
| `jobs_svc.py` | ~270 | LIVE | durable job queue: `enqueue`, `claim`, lease/heartbeat, `recover_on_start`, `still_authorised`, `HANDLERS`, `CONCURRENCY`; handler kind `work` (`jobs_svc.HANDLERS["work"]`, work_svc.py:1272) |
| `docgen_svc.py` | 115 | LIVE (cloud agents) | docx/xlsx/pptx writers used by agent tools `doc/sheet/deck` |
| `files_svc.py` | 482 | LIVE | cloud-workspace file storage/versioning/trash/search (not used by goose path) |

Tests: `backend/tests/test_work*.py` + helpers = 3,464 lines for the dead path (`test_work.py` 1134, `test_work_engine.py` 584, ...). Live path: `tests/test_work_goose.py` 387 lines (16 tests) + `fake_goose.py`.

---------------------------------------------------------------------------------------------------------

## 5. Containers and isolation (as implemented)

### 5.1 Images
- `work-image/Dockerfile` -> `semechka-work:1`: `python:3.12-slim` + git, nodejs, npm, ffmpeg, ripgrep, jq, unzip, zip, build-essential, imagemagick, poppler-utils; pip: numpy, pandas, pillow, matplotlib, requests, pytest, pyyaml, openpyxl, python-docx, opencv-python-headless. `USER 65534`, `CMD sleep infinity`. Built once (`scripts/spark/work_image.sh`), `--pull never`.
- `work-image/goose/Dockerfile` -> `semechka-goose:1` (`FROM semechka-work:1`): upstream `goose` binary at `/usr/local/bin/goose` (1.58.1, confirmed `~/.local/bin/goose --version` on the Spark), `/opt/semechka/llm_forward.py` (loopback 127.0.0.1:8081 -> unix socket), `/opt/semechka/ckpt.py` (shadow git snapshot/diff), `/opt/semechka/mcp/repo_stats.py` (the only MCP server shipped, a demo). Build script `scripts/spark/goose_image.sh build|info|smoke`.
- `sandbox/Dockerfile` + `sandbox/runner.py`: the one-shot code sandbox image `semechka-sandbox:1` for cloud-agent `python`/`shell` tools.
- Image contents mean the agent has **no internet access and cannot install packages** (no pip/npm install at run time). For deep research/browsing/PDF/citations this must change.

### 5.2 Container flags (`goose_runtime.py:40-60`)
`docker run -d --pull never --network none --read-only --tmpfs /tmp:rw,noexec,nosuid,nodev,size=<tmp_mb>m -v <vol>:/work -v <sockdir>:/run/llm --user 65534:65534 --cap-drop ALL --security-opt no-new-privileges:true --pids-limit 512 --memory <4096m> --memory-swap <same> --cpus 2.0 --ulimit nofile=4096:4096 --ulimit core=0 --init --log-driver none --stop-timeout 3`. Labels `semechka.goose=<wid>`, `semechka.goose.instance=<instance>`. **Network is hard-coded `none`** for Goose containers (the old path had an optional `internet` mode which Goose lacks).
Container name `gwork-<id>`; volume name equals it (`work_runtime.ContainerSpec.volume`).

### 5.3 Runtime location
Rootless Docker of the locked account `semsbx` on the Spark, reached through `semechka-sandbox-relay.service` (user unit, socket `/run/user/1000/semechka-sandbox.sock`, setting `goose.docker_host`, Salted value verified). `sandbox/setup/1-root.sh` puts a hard ceiling on the `semsbx` slice (24 GiB memory, 3000 tasks, 800% CPU, no swap - from `sandbox/setup/README.md`). **Whole Work fleet shares that 24 GiB** (models are separate, run by the router). Aurora as an execution backend is not implemented: only `goose.docker_host` (a socket path/URL) is configurable; Docker on Aurora UNVERIFIED (not in my scope to touch).
No reconciler for Goose containers: `goose_svc.startup` only settles turns and starts the idle reaper. `goose_runtime.list_managed` exists but nothing calls it (grep), so orphan `gwork-*` containers/volumes (after a failed delete, or a deleted DB row) are not garbage collected. The old reconciler (`work_svc.reconcile`) filters on the old label and is intentionally blind to them. Orphan clean-up on user purge: `work_svc.purge_user` only handles old-path sessions (UNVERIFIED that goose sessions are purged on user/org deletion; code reading found no goose call in `tenant_ops_svc` or `admin_people`).
Goose socket directory: `goose.sock_root` = `/home/fylume/semechka-deploy/goose-sock` (8 session dirs on the Spark now); documented trap about `PrivateTmp`/`ProtectHome` in `WORK_MODE_GOOSE_SECURITY.md` section 6.

### 5.4 Approvals / autonomy
`goose.autonomy_choices` default list; mapping `AUTONOMY_MODE = {ask: approve, smart: smart_approve, auto: auto}` (`goose_svc.py:36`). Approvals are Goose permission requests relayed through Semechka; they are a consent UX, not the boundary (container is). `allow_always/deny_always` are Goose's own persistent per-tool permission levels stored in the volume, **not a Semechka policy** - a future three-mode permission model (Ask / Automatic / Full Workspace Access) cannot rely on them as policy. Approval timeout 900 s = deny. Pending approvals are in memory: lost on restart (`startup` writes `approval_resolved{by: restart}`).

---------------------------------------------------------------------------------------------------------

## 6. Where the "~3 models" restriction comes from (exact chain)

Code: `goose_svc.allowed_models` (`goose_svc.py:137-160`), called from `status`, `_check_choices`, `ensure_session`.
1. **Source of truth = `models.verified.json`** at path `goose.verified_file` (Salted: `/home/fylume/spark-llm/models.verified.json`). `verified(c)` (129) drops every model whose `coding_agent_compatible` is not exactly `True`. The setting text (`settings_reg.py:849`) says "Only models marked coding_agent_compatible can be used for Work."
   Measured content on the Spark (16 model entries, key `models`): `coding_agent_compatible: true` -> **qwen3-coder-next, qwen3.6-35b-a3b, gpt-oss-120b, qwen3.8-27b** (4). `false` -> qwen3-4b-instruct-2507, qwen3.5-0.8b (fails multi-turn context check), hermes-4-70b, dolphin3.0-r1-mistral-24b (never emitted a tool call), huihui-qwen3.8-27b-abliterated, huihui-qwen3.5-27b-abliterated, qwen3.8-27b-uncensored-hauhaucs, qwen3.8-flash-next and huihui-qwen3.8-flash-next-abliterated (note: ~93 GB, effectively exclusive). `null` (never run through a coding agent) -> 3dcodeverse-27b, gemma-4-26b-a4b, qwen3-vl-32b-thinking. All 16 report `tool_roundtrip: true` except dolphin; none has `context_limit` (-> code default 65536, `goose_svc.py:155`).
   The flag is hand-set by an operator test ("verified by running Goose directly"), not computed from capabilities. The adapter `adapters/llamacpp.py` (lines 169, 250) copies the same flag into `Model.meta["coding_agent_compatible"]`, but `goose_svc` reads the **file**, not the catalogue.
2. Optional narrowing `goose.models` (empty on Salted: no narrowing).
3. **Catalogue gate**: models known to the catalogue (`Model.real_id`) are kept only if the person can access them in mode `chat` (`services.accessible_models`, `services.py:130`). Disabled models (`models.enabled=0`) are accessible only to people with `models.use_all` (platform_admin). On Salted `enabled=1` among the verified-true four: **gpt-oss-120b, qwen3-coder-next**; `qwen3.6-35b-a3b` and `qwen3.8-27b` exist but `enabled=0`. So: admins see 4, an ordinary user would see 2. Models not in the catalogue at all are shown only to `models.use_all`.
4. **Router presence**: `states = router_models(c)` (router `/v1/models`); models the router does not serve are dropped. Profile variants in `~/spark-llm/models.ini` (e.g. `qwen3.8-27b-agent`, `qwen3-coder-next--long`, `qwen3.6-35b-a3b--max` with ctx up to 1,010,000) are separate router ids, **not in the verified file**, so they never qualify; the 128K "agent alias" used elsewhere (Hermes) is therefore invisible to Work.
5. Sort: `goose.default_model` first (Salted `qwen3.6-35b-a3b`), then loaded before unloaded, then id.
6. The model is **chosen per session** and **pinned** by the gateway (`GatewayConfig.allowed_models` lambda uses `Live.proc_model`); changing model restarts the Goose process (`ensure_process` key comparison, `goose_svc.py:572`), forbidden while a turn runs.
Router facts: `llama-server --models-preset models.ini --models-max 3` (unit `spark-llm.service`), 25+ presets; ctx-size 131072 with `parallel 2` -> 65,536 per slot, which is why 65536 is the Goose context limit assumption. Memory: loaded measured sizes 25-65 GB for the four verified models; 121 GB total unified memory, 68 GB used, 53 GB available at query time (2026-11-30). A Work session therefore competes with chat, Hermes and media on one pool; there is no Spark Control (`:8830`) or `spark-run` integration in the Work code (grep: only `yaob_adapter` reads Spark Control policy). The model load goes straight to the router `POST /models/load`.

Router key: `goose.router_key_file` = `/home/fylume/spark-llm/work.key` (name only; separate key for Work, as recommended in the security doc).

---------------------------------------------------------------------------------------------------------

## 7. How Work is gated (settings, permissions, roles)

Live path gate, `goose_svc.gate` (`goose_svc.py:90-99`): all three must hold
1. `modes.work.enabled` effective for the principal (`st.settings.value_for`), 
2. permission `mode.work` (`perms.py:39`),
3. `goose.enabled` (deployment setting).
Note it does **not** require the old `work.enabled`, and does **not** check `services.mode_state` (no "model available to you" check beyond `allowed_models`). The old gate (`services.mode_state`, `services.py:189-212`) requires `modes.work.enabled` + `mode.work` + `work.enabled` + at least one accessible chat model.
Skills routes accept either gate (`routers/work.py skills_gate`).
Permissions (`perms.py`): `mode.work`, `work.network` (old path only), `work.skills.manage`. Default grants: `platform_admin` has `mode.work` (m11), `owner` only the two others. Salted role check: `platform_admin` contains `mode.work`; `owner, org_admin, model_operator, queue_operator, compliance_reviewer, team_manager, member, guest, analyst` do **not**. Org-level roles (`org_roles`: org_owner, org_admin, dept_admin, member, ws_admin, editor, contributor, viewer) have no `mode.work`. Therefore the people who can use Work on Salted are exactly the 10-user table filtered to `platform_admin` holders (count of platform_admin users not queried).
Settings (`settings_reg.py`): old `work.*` (30 settings, lines 578-661), `sandbox.*` (555-575), Goose `goose.*` (834-893): `enabled, docker_host, image, router_url, router_key_file, verified_file, models, default_model, autonomy_choices, autonomy_default, mcp_servers, memory_mb (4096), cpus (2), pids (512), workspace_max_mb (2048, informational only), upload_max_mb (100), max_running_total (4), max_stored_per_user (20), idle_stop_minutes, approval_timeout_s (900), max_turns (60), turn_timeout_s (3600), model_load_timeout_s (420), sock_root, mirror_to_conversation`.
Enforcement caveat: `goose.workspace_max_mb` text says "enforced by the volume checks", but `goose_svc` contains no quota check (the old `work_tools.check_quota` is the only enforcement and is not on this path). UNVERIFIED at runtime; by code reading the Goose path does not enforce workspace size.

### What is enabled where (read-only DB queries, 2026-11-30)
| Instance | `modes.work.enabled` | `goose.enabled` | `work.enabled` (old) | Goose sessions | Notes |
|---|---|---|---|---|---|
| Salted (`~/semechka-deploy/salted/data/semechka.db`, 0.21.0, schema 13) | true (set 2026-11-10) | true | not set (default false) | 1 session (model qwen3.8-27b, autonomy auto, no mcp/skills, created 2026-11-22), 2 turns, 711 events | settings set: router_url, router_key_file, verified_file, docker_host, default_model qwen3.6-35b-a3b, sock_root |
| Roasted | not set (default false) | not set | not set | 0 | matches `WORK_MODE_ROLLOUT.md`: off for staff |
| Staging | true | true | true | 8 | all three on |
`modes.work.enabled` default: false (per rollout doc and absence of row on Roasted). Salted `modes.*` rows exist for chat, code, image, video, knowledge, agents (all true) and work (true).

---------------------------------------------------------------------------------------------------------

## 8. Documentation and decision history

- `docs/DECISIONS.md` (44 lines, D1-D8, 24 Oct) contains **no Work decisions**. Work decisions live in `docs/WORK_MODE.md` (sections 9.2 deviations, 10 UI notes, reconciliation), `WORK_MODE_GOOSE.md` (contract v1 + dated "Reality notes"), `WORK_MODE_GOOSE_SECURITY.md` (feasibility verdict, isolation design, deployment checklist, section 7 "what remains, what to remove"), `WORK_MODE_GOOSE_EVIDENCE.md` + `docs/evidence/work-goose/*`, `WORK_MODE_ROLLOUT.md`.
- Timeline (`git log`, 305 commits): 2026-11-04 custom Work Mode built in phases (design `3318763`, schema `cb93395`, runtime `0ab1086`, core `f28859b`, phase B engine/delegate/skills `c6958cb`, web UI `ccc904a`, 0.6.0 `38ff602`, 0.7.0 `ac424b5`; long-running commands `e8f170e`, tool budgets `bd764e1`). 2026-11-10 pivot to upstream Goose (`f2f63ad` contract, `da50819` implementation, `5b0a302` Spark evidence), simplified UI with "Chat | Work inside every conversation" (`aa5ca77`, `feaf1ea`), removal of standalone Work/Workspaces pages (`5d4fed7`), consolidated 0.12.0 (`46052d2`); rollout plan for Roasted `e574403` (2026-11-11, not executed). 2026-11-17 unified composer 0.13.1 (`0c9b827`); 2026-11-23 0.20.0 film orchestrator + MCP (`58982e3`). Note the "H3 reference pictures through chat, media API and Work" commit `1c6b69c` (Work there means the dead custom path's tools: UNVERIFIED if the Goose path has any media tooling - it does not; the Goose container has no route to the media engine).
- Decisive reasons recorded for Goose (security doc section 2): it is the maintained agent loop, ACP is documented; `goose serve` rejected because one server process can't isolate per-user; per-conversation container chosen. Reasons the old loop was dropped: "inferior-harness", depends on the Sarness Engine being retired.
- The same document (section 7) already contains a removal table for the old code (sizes and "keep/remove" per module), which this report confirms with the import graph in section 4.

---------------------------------------------------------------------------------------------------------

## 9. What can be reused vs must be replaced

### Reuse as-is (or with small extensions)
| Asset | Where | Why / extension needed |
|---|---|---|
| Event log with monotonic seq, encrypted payload, SSE with `Last-Event-ID`, long-poll fallback, transcript fold | `models_goose.GooseEvent`, `routers/work_goose.events`, `goose_svc.transcript`, `web/src/lib/workmode/{client,fold,store}` | Keep concept. Needs: per-run/agent id fields (parent_agent, depth, task id), event push instead of 250 ms DB polling (use `Manager.cond` or an in-process broadcaster), retention/compaction for `reasoning_delta` (666/711 rows), an index on `(session_id, type)` for the activity view, and a stable event schema version. |
| Approvals pipeline (request -> wait -> resolve, timeouts, multi-pending, audit) | `goose_svc.Approval`, `_on_request`, `resolve`, UI `ApprovalCard` | Maps to Ask mode. Needs persistence of pending approvals across restarts (today in memory) and policy layer (Automatic / Full Workspace Access are not Goose modes in a Semechka-owned sense). |
| Transcript mirroring into chat messages | `Live._mirror` (973) | Reuse idea; today only final text, only at turn end, parent = `active_leaf`, failures swallowed (`except Exception: log`), no tool/citation structure. |
| Container lifecycle: create/start/stop/remove, volumes, labels, idle reaper, file helper (list/read/write/search/exec/spawn detached jobs), `PathRefused` realpath safety | `work_runtime.DockerRuntime`, `FS_HELPER`, `goose_runtime`, `Manager._reap_loop` | Good base for an Aurora/Spark executor abstraction (`WorkRuntime` ABC already exists; only Docker + test double). Needs a reconciler for `gwork-*` (missing), workspace quota (missing on this path), an optional networked profile with an egress proxy for browsing/web search, multiple containers per session (per subagent). |
| Per-session unix-socket model gateway | `goose_proxy.ModelGateway` | Right pattern to give sandboxes model access without a key or network. Needs: model allow-list per request (not one pinned model), usage metering per agent/budget, tool-call passthrough is already transparent (streams forwarded), concurrency cap (4) revisit. |
| Checkpoint/diff of the workspace | `work-image/goose/ckpt.py`, `_checkpoint/_diff/_save_changes` | Reusable for any agent that writes files. |
| Durable job queue with lease/heartbeat/recovery, concurrency map, `still_authorised` | `jobs_svc.py`, `agent_svc.handle_agent`/`RunExtension` | The only existing mechanism that already resumes after restart (a tool step mid-flight is resumed or marked interrupted, `agent_svc._prepare_turn` 860-928). This is the natural durability layer for a Semechka-owned orchestrator: today Goose turns are *not* on it. |
| Skills service (Markdown + front matter, org/user scope, built-ins, export to Goose) | `work_skills.py`, `routers/work.py skills_router`, `WorkSkill` | Keep; add web UI. |
| Model/engine tools with idempotency + budgets (image/video generation through the media engine, job wait/cancel, `list_models`, `resources`) | `work_engine.py` (820), `request_key`/`same_request` | Valuable logic although in the dead JSON-loop. Port into tools the new orchestrator exposes (native tool calling, not JSON-in-text). Depends on `Wk` context and the Sarness-era bridging (`work_engine.bridge`). |
| Delegation helper with depth/count/timeouts | `work_delegate.py` | Reference for subagent budgets; to be re-done around real agents. |
| Cloud-agent memory/knowledge/contexts/authz (`AgentAuthz` = user AND agent authority), file search, doc generation | `agent_svc.py`, `contexts_svc.py`, `files_svc.py`, `docgen_svc.py`, `knowledge_svc.py` | Candidate substrate for Project knowledge, memory and file outputs. Note `AgentMemory` and `t_remember/t_recall` already exist (agent-scoped). |
| Audit (hash-chained) | `audit.record` | Reuse for all orchestrator actions. |
| Encryption per org | `work_svc.enc/dec` -> `st.vault.encrypt(text, f"org:{org}:content")` | Move to a neutral module before deleting `work_svc`. |
| Admin settings framework, perms registry | `settings_reg.py`, `perms.py` | Add profile/project/permission-mode settings. |

### Must be replaced / removed
- **The loop itself.** Goose is a coding-agent loop (shell/edit/write/tree, MCP, skills); it has no notion of profiles, projects, memory, research tools, citations/provenance, budgets across subagents, or Semechka-level delegation. Whether Goose's own subagents work with `goose acp` in this setup is UNVERIFIED; the gateway pins one model per session anyway. A Semechka-owned orchestrator (native tool calling, subagents as sessions/runs with budgets) replaces the "agent loop" role; Goose can remain as one *tool/executor* for coding tasks (an option, not a necessity).
- **One session = one conversation (1:1, unique `conversation_id`)** and `Chat|Work` as a mode of a conversation. Profiles/projects need their own entities with many conversations/runs; Work UI needs its own page(s) (the old `/work` route was deliberately turned into a redirect).
- **Model eligibility based on a hand-edited file** and `chat` access (see section 6). Needs capability-based discovery (tool calling, structured output, reasoning, streaming, context, multimodal) from adapter metadata (`adapters/llamacpp.describe` already derives `tools` capability from `tool_roundtrip`, `vision`, `reasoning`, `context`) and per-agent-role model prefs.
- **Hard-coded no-network containers.** Research, browsing, browser automation, PDF download need a controlled egress path (rootless Docker cannot restrict a networked container to a destination, per the security doc) or host-side tools (like `agent_svc.t_fetch` with `_validate_url`/`_public_ip`, which exists for cloud agents, 1332-1400).
- **In-memory live state** (`Live`, approvals, process handle, buffers) -> state in DB/queue so tab close and Semechka restart do not interrupt work (today restart => `turn_end{interrupted}`; `ensure_process` then resumes the Goose session on the next prompt).
- **Dead code** (see 4 and security doc section 7): after relocating `enc/dec/user_org/instance_id/purge_*` and `norm_path/guess_mime/scrub`, remove `work_svc`, `work_tools` (rest), `work_engine`/`work_delegate`/`work_prompt` (after porting needed logic), `routers/work.py` session routes, startup `work_svc.startup` + sweeper, old `work.*` settings, `agent_svc` Work hook (`RunExtension`/`EXTENSIONS["work"]`), 3,464 lines of old tests, `web/src/lib/work/types.ts`. Keep tables for data safety (Salted has 0 rows; staging not queried for old tables).

---------------------------------------------------------------------------------------------------------

## 10. Recommendations for the overhaul

1. **Do the housekeeping first, in its own commit**: extract `enc/dec/instance_id/user_org` to a neutral module (e.g. `work_common.py`), move `norm_path/guess_mime/scrub`, delete the dead custom Work path as listed in section 9 (the existing security doc already approved this plan). It removes ~6,800 backend lines and 3,464 test lines, and stops `work_svc.startup/sweeper` running for nothing. Check `tenant_ops_svc.purge_org` and `admin_people` purge hooks and add Goose/new-session purging at the same time (currently missing for Goose rows/containers).
2. **Introduce a Semechka-owned run layer on the existing job queue** (`jobs_svc` + a new `RunExtension`-like seam, or a new run table): run -> steps (model call / tool call) -> events (reuse `GooseEvent` shape plus `run_id`, `agent_id`, `parent_id`, `depth`). Use native OpenAI tool calling through the router (the router already passes `tool_calls`; `adapters/llamacpp.py` passes tools only to models with `tool_roundtrip`), not the JSON-in-text protocol of `agent_svc`.
3. **Treat Goose as an executor behind that layer, not as the orchestrator**: coding tasks can still be delegated to `goose acp` in a container (keeping ACP client, gateway, checkpoints), while research/orchestration/memory tools are host-side. This preserves all existing evidence and security work and lets the "3 models" rule apply only to the Goose executor.
4. **Replace `models.verified.json` as the only gate** with capability discovery plus an operator "recommended for Work" tag; keep the verified file as input evidence (tool_roundtrip, context_retention, loaded_memory_mib). Show the reason a model is not eligible (the data already has `note`). Resolve the "disabled in catalogue => admin-only" coupling (ordinary users currently see only 2 of 4).
5. **Session model**: Profile (`work_profiles`) -> Project -> Conversation/Run. Do not reuse the unique `conversation_id` key; do not reuse the word "workspace" (already taken by cloud workspaces in `WORKSPACES.md`, nav and code). Consider reusing cloud `Workspace` as the Project container only if its ACL/role model is wanted (it brings files, versions, contexts, trash, org policy); otherwise new tables with `org_id/user_id` ownership and the same encryption helper.
6. **Durability**: persist pending approvals and run state; on restart, resume the run from the job queue rather than marking `interrupted`. The `agent_svc._prepare_turn` resume bookkeeping (steps `running`/`approved`/`awaiting_approval`) is the model to follow.
7. **Execution backend abstraction**: implement a second `WorkRuntime` for Aurora (KVM/containers) or an Aurora-hosted Docker only after verifying Docker there (UNVERIFIED); introduce a placement/limits layer integrated with Spark Control (`spark-run`/policy) because models and Work containers share the GB10 pool (121 GB; 68 GB used when queried). Today the memory guard is only the router's own `--models-max 3` and the `semsbx` slice ceiling of 24 GiB.
8. **Three permission modes** map onto existing knobs: Ask = current `ask`/`approve`; Automatic = `smart`; Full Workspace Access = `auto` plus broader mounts/egress. Implement them in Semechka policy (tool classes and path scopes decided by Semechka before execution), not only via Goose permission levels (`allow_always` is persisted inside the user-writable volume and is not an audit-grade policy).
9. **UI**: give Work its own route (profile switcher, project list, run timeline, background tasks list, file/artifact browser, memory/knowledge panels, skills manager, model/capability picker). Reuse `fold.ts`/`store.svelte.ts`/`ToolCard`/`ApprovalCard`/`ChangesCard` as-is for the timeline. Keep a lightweight "Open in Work" bridge from Chat. Make the Work button honest: hide or explain it per `ui.modes.work` instead of always showing it.
10. **Events**: switch SSE from 250 ms DB polling to in-process fan-out with DB as the replay source; batch `reasoning_delta` into fewer rows (or store reasoning in a side table with TTL); add paging to `transcript` (it folds `events_since(..., 100000)` into memory per request).
11. **Fix before building on it**: workspace quota enforcement on the Goose path; GC/reconcile of `gwork-*` containers and volumes; purge Goose sessions on user/org deletion; `status()` hardcodes `goose_version: "1.58.1"` (`goose_svc.py:1104+`); `attachments` ignored; the `_load_model` loop has a no-op branch (`now_state == "unloaded" and ... continue`) that makes a router-evicted model wait the whole `model_load_timeout_s`.

---------------------------------------------------------------------------------------------------------

## 11. Risks / traps

- **Import coupling hides in plain sight**: `import goose_svc` -> `import work_svc` -> registers all old tools and extension (`work_svc.py:1271-1285`). Deleting `work_svc` before extracting helpers breaks startup, `tenant_ops_svc`, `admin_people`.
- **`work.enabled` and `goose.enabled` are different switches with different gates** (section 7). A deployment can show the old API as enabled while the UI uses Goose. Staging has all on; do not assume staging mirrors Salted.
- **Only `platform_admin` has `mode.work`** (Salted). Any "Work is available to staff" claim needs an explicit role grant; the Work button still shows for everyone.
- **Catalogue vs file mismatch**: a model flagged verified but `enabled=0` is admin-only; a model enabled but unverified is invisible to Work. Operators edit `models.verified.json` by hand on the Spark; the Semechka deploy and that file are not versioned together.
- **Memory**: Work models are 25-65 GB resident; 4 concurrent Goose sessions are allowed (`goose.max_running_total`) but there is no admission control with chat/Hermes/media; `--models-max 3` evicts an idle model that a Work session still pins (the session then triggers a reload with `loading_model`; documented as unverified in evidence). Flash-Next models (93 GB) are exclusive.
- **Single process**: `Live`/approvals/gateway sockets/ACP pipes are process-local; restart kills running turns (`turn_end interrupted`), a second worker would split state. Goose stdio pipe ends with the service (`app.py:118 close_all`).
- **`semsbx` 24 GiB slice**: Work containers (4 GiB each by default) plus sandbox calls share it; exceeding gives OOM kills (`container_oom` event code exists in the contract).
- **Network is impossible by design in Goose containers**; the old `work.network_*` settings and `work.network` permission are meaningless for the live path yet still shown in admin settings.
- **Mirroring is lossy and one-directional**: chat -> Work sends nothing of the conversation history (only the typed prompt; verified in `goose_svc.prompt` and `_run_turn`: `session/prompt` gets `[{"type":"text","text": text}]`); Work -> chat gets only the concatenated final assistant text.
- **Docs drift**: `WORK_MODE.md` still describes the dead design as the contract ("Status: implemented"); `WORK_MODE_GOOSE.md` section 9 says the old endpoints are "unrelated". UI copy in `WorkPane` ("It has no internet") must change when egress arrives.
- **Evidence gaps** (from `WORK_MODE_GOOSE_EVIDENCE.md` "Not verified"): browser UI was not tested with the real API at the time; hard `kill -9` during a prompt not run live; multi-user/multi-model concurrency and LRU eviction during a prompt untested; only `qwen3.6-35b-a3b` was run through Semechka (others verified with Goose directly).
- **Large evidence in git**: `docs/evidence/work-goose/events-*.jsonl` are published copies with host details replaced; do not add real conversation content there.
- **Not inspected by me**: Aurora (no ssh), live `docker ps` for `gwork-*` containers (rootless daemon belongs to `semsbx`; my account cannot reach it: "permission denied ... docker.sock"), actual UI behaviour in a browser, `platform_admin` user count, Roasted old-table row counts (only `work_goose_sessions`=0 checked).
