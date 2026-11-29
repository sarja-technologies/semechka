# Semechka Work — Phase One overhaul: implementation and rollout plan

Branch `feature/work-overhaul` (worktree `~/Documents/GitHub/semechka-work2`), cut from `feature/images-pipeline-separation`
09913e1, which is exactly Semechka 0.21.0 as deployed on staging, Salted and Roasted (verified 2026-11-29).
Target release: **0.22.0**, deployed to **Semechka Salted only** (`192.168.20.193:8788`).
Evidence for every claim below is in `docs/work2/investigation/01..08-*.md` (read-only investigation, 2026-11-30).

---

## 1. Current architecture assessment

| Area | Today (0.21.0) | Consequence |
|---|---|---|
| Work UI | A `Chat | Work` pill inside `ChatView.svelte`; one agent per conversation in the 768 px column; model + approval `<select>` only. `/work` redirects to `/chat?mode=work`. | No profiles, projects, sessions list, panels, agent view, memory. |
| Agent loop | Upstream Goose 1.58.1 in a rootless-Docker container on the Spark, spoken to over ACP (`goose_svc.py`, 1129 lines). | One model per session, 1:1 with a conversation, no real subagents, live state in memory: a restart ends a turn as "interrupted". |
| Old custom Work | `work_svc/work_tools/work_engine/work_delegate/agent_svc` (~6.8k lines), routes still mounted, 0 rows on Salted. | Dead in the UI, but contains the best durable-loop precedents (step journal, deterministic job keys, media tools). |
| Models | Work sees only models flagged `coding_agent_compatible` in the hand-edited `~/spark-llm/models.verified.json` (4 ids; 2 visible to non-admins). Capabilities are a flat string list; only llama.cpp sets `tools`. The chat route ignores `tool_calls`; `openai_compat` does not forward `tools`. | The "three models" limit is a file, not a capability system. Salted per-slot context values are stale by 2-4x. |
| Containers | Spark rootless Docker (`semsbx`), `--network none`, per-session named volume, relay socket. | No web, no installs, no browser, no shared project dirs; competes with GPU inference for unified memory. |
| Retrieval | Two stacks: legacy keyword `kn_*` for Chat, hybrid FTS5+cosine (`contexts_svc`) for cloud agents. | The hybrid stack is reusable; nothing is profile/project scoped. |
| Durability | One uvicorn process, SQLite WAL + process-wide write gate. `jobs_svc` and the film DAG engine resume; Goose does not. Work events persist every token delta (711 rows for one trivial session). | A new orchestrator must own leases, fenced writes and ephemeral deltas. |
| Research | No search provider. `fetch_url` exists only in `agent_svc` (SSRF-checked, no readability, no hashing). | Everything for deep research is new. |
| Gating on Salted | `goose.enabled` and `modes.work.enabled` true; only `platform_admin` holds `mode.work`. | Work stays admin-gated by permission; the overhaul keeps that gate. |

Technical debt to leave in place (Phase Two cleanup, not deleted now so rollback stays trivial): the old custom Work modules,
Goose path (`/api/work/goose/*`, 1 session on Salted), `lib/workmode/*`. The Chat|Work pill is removed from Chat; the existing
Goose session data is untouched.

## 2. Proposed architecture

```
 Browser (SvelteKit SPA, same shell as Chat)
   /work  ── sidebar: Profile ▸ Projects ▸ Conversations ── conversation column ── resizable right panel
            (Agents · Files · Terminal · Browser · Artifacts · Sources)
      │  REST /api/work/v2/*            │  SSE /api/work/v2/runs/{id}/events?since=&focus=
      ▼                                  ▼
 Semechka (Spark, one process, systemd user unit semechka-salted)
   semechka/work/ (new package)
   ├─ profiles.py / knowledge.py / memory.py / context.py   Work Profiles, Projects, knowledge, memory, retrieval (wp_* tables)
   ├─ modelcaps.py / llm.py                                 capability registry + unified streaming ModelClient (native tools / JSON fallback)
   ├─ engine.py (Supervisor) / runner.py (AgentRunner)      durable orchestrator: runs, plans, tasks, agents, steps, tool calls (wk_* tables)
   ├─ policy.py                                             permission modes Ask / Automatic / Full Workspace Access, narrowing only
   ├─ tools/  core.py (files, exec, plan, spawn, wait, memory, artifacts) · research.py (search, fetch, pdf, academic, browser, sources)
   ├─ events.py                                             durable events + in-memory EventHub with ephemeral deltas
   ├─ execution.py                                          ExecBackend: RemoteWorkhost (Aurora) | SparkSandbox (Tier B)
   └─ routers: routers/work_v2.py
      │  model calls: Scheduler.slot -> adapters (llama.cpp router :8080, Yaob, OpenAI-compatible)
      │
      │  HTTPS (pinned self-signed CA) + HMAC-signed requests, Spark -> Aurora :8871 (ufw: from 192.168.20.193 only)
      ▼
 Aurora (x86_64, 8 cores, 31 GB) — semechka-workhost (FastAPI, user unit of locked account `workrun`)
   ├─ rootless Podman 5.7 + crun, graphroot /mnt/storage/semechka-work/containers  (root disk is 98% full: never used)
   ├─ workspaces /mnt/storage/semechka-work/ws/<instance>/<workspace_id>/          (persistent project working copies)
   ├─ session containers  semechka-work:1 (python, node, git, build tools)  ·  semechka-browser:1 (+ Chromium/Playwright)
   ├─ research container  semechka-research:1 (fetch + readability + PDF + rendered fetch)  ·  searxng (metasearch, JSON API)
   ├─ slice ceiling user-<workrun>.slice: MemoryMax 10G, MemoryHigh 8G, CPUQuota 400%, TasksMax 3000, MemorySwapMax 0
   └─ nft table `inet semechka_work`: sockets of uid workrun may not reach RFC1918 / link-local / CGNAT / loopback (except DNS)
```

Decisions (with the reason):
1. **The agent loop runs inside Semechka, tools run in containers.** Models are on the Spark; keeping the loop next to the
   router and the DB gives durable state in one transaction scope. Containers never see a model key.
2. **Aurora hosts general execution** (Tier A). The Spark keeps its existing no-network sandbox as Tier B (code interpreter,
   fallback), admitted by Spark Control. Spark memory is the GPU pool (53 GB available, ComfyUI 38.6 GB + Hsun 23.4 GB resident).
3. **Durable in-process supervisor with DB leases** (`boot_id`, fencing `lease_epoch`), not Goose. A service restart reclaims
   agents; container jobs re-attach by idempotency key. A separate worker unit is Phase Two.
4. **Additive tables, no schema-version bump.** All new tables are listed in `UNVERSIONED_TABLES`, so rollback = reinstall the
   0.21.0 wheel (it ignores the new tables). No ALTER on existing tables.
5. **Ephemeral token deltas**, durable everything else; one SSE stream per tab per run with `focus=` for detail.
6. **Profile isolation at four layers**: `ProfileScope` choke point, SQL filter on `profile_id` before decryption, per-profile
   vault purpose `wp:<profile_id>:content` (wrong-profile ciphertext fails AES-GCM authentication), per-profile index partitions.
7. **Web content is data.** Fetched text is wrapped in an untrusted envelope, never gains tool authority, never becomes memory
   automatically; hostile parsing (HTML/PDF) happens inside the research container on Aurora.
8. **Storage abstraction now, NAS later.** `StorageProvider` (local disk) for Semechka blobs; workspaces addressed by opaque ids
   under one root on Aurora, so Endo NAS = mount the NAS at `/mnt/storage/semechka-work` (or point `WORKHOST_ROOT` at it) in Phase Two.

## 3. Infrastructure allocation

| Component | Host | Account / unit | Resources |
|---|---|---|---|
| Semechka Salted (app + orchestrator) | Spark :8788 | `fylume`, `semechka-salted.service` (unchanged) | +~100-300 MB RSS for the orchestrator |
| LLM inference | Spark router :8080 | `spark-llm.service` (unchanged) | models loaded on demand, `--models-max 3` |
| Workhost API | Aurora :8871 (LAN, TLS) | `workrun` user unit `semechka-workhost.service` | ~150 MB |
| Session containers | Aurora | rootless podman (workrun) | default 2 GiB / 2 CPU each; browser 3 GiB; ceiling 10 GiB total |
| SearXNG + research container | Aurora | rootless podman (workrun), restart by the workhost | ~300 MB + ~600 MB |
| Tier B sandbox | Spark | existing `semsbx` rootless docker via relay | admitted by Spark Control; total cap 4 GiB |
| Workspaces, images | Aurora `/mnt/storage/semechka-work` (3.5 TB free) | workrun | per-workspace quota 5 GiB default |

Concurrency defaults: 6 running agents globally, 3 per run (ceiling 8), LLM calls per model = the router's `parallel` value for
that model, 4 tool calls per run, 6 containers per host.

## 4. Database schema (all additive, SQLAlchemy models in `semechka/work/models_wp.py` and `models_wk.py`)

Content columns (`*_enc`) are encrypted with the org vault (`org:<org_id>:content`) or, for profile-owned knowledge and memory,
`wp:<profile_id>:content`. Ids use `models.uid(prefix)`.

### 4.1 Profiles, projects, knowledge (`wp_*`)
```
wp_profiles        id wp_, org_id, owner_user_id, name, description, identity_enc, instructions_enc, background_enc,
                   model_prefs JSON {orchestrator, subagent, research, coding, review, pool:[model ids], max_models_per_run},
                   research_prefs JSON {depth:'quick'|'standard'|'deep', max_sources, academic:bool, recency_days, languages},
                   exec_prefs JSON {network:'none'|'egress', mem_mb, cpus, browser:bool},
                   tool_prefs JSON {disabled:[tool names]}, permission_mode ('ask'|'auto'|'full'),
                   cross_profile_grants JSON [profile ids explicitly allowed to read this profile], color, archived, created_at, updated_at
                   UNIQUE(owner_user_id, name)
wp_projects        id wpj_, profile_id, org_id, owner_user_id, name, brief_enc, objectives_enc, instructions_enc,
                   permission_mode NULL (inherit), model_prefs JSON NULL, workspace_id (opaque, for the exec host), status
                   ('active'|'archived'), created_at, updated_at   UNIQUE(profile_id, name)
wp_sources         id wps_, profile_id, project_id NULL, kind ('file'|'note'|'url'|'research'), title, filename, mime, size,
                   sha256, blob_ref (StorageProvider key), text_chars, status ('pending'|'indexed'|'failed'), error, created_by, created_at
wp_chunks          id, source_id, profile_id, project_id NULL, n, text_enc, embedding_enc NULL, tokens, created_at   INDEX(profile_id, project_id)
wp_memories        id wpm_, profile_id, project_id NULL, scope ('profile'|'project'), kind ('fact'|'preference'|'context'|'lesson'),
                   text_enc, status ('proposed'|'active'|'rejected'), provenance JSON {run_id, conversation_id, message_id, by:'user'|'agent'},
                   embedding_enc NULL, pinned, created_at, updated_at
wp_decisions       id wpd_, project_id, profile_id, title, decision_enc, rationale_enc, status ('active'|'superseded'), supersedes NULL,
                   provenance JSON, created_at, updated_at
wp_findings        id wpf_, project_id, profile_id, run_id NULL, claim_enc, status ('verified'|'conflicting'|'assumption'|'open'),
                   confidence, source_ids JSON [wk_sources ids], notes_enc, created_at
wp_artifacts       id wpa_, project_id NULL, profile_id, run_id NULL, conversation_id NULL, title, kind ('report'|'document'|'chart'|
                   'code'|'data'|'html'|'image'|'other'), mime, size, sha256, blob_ref, workspace_path NULL, created_at
wp_conversations   id wc_, profile_id, project_id NULL, owner_user_id, org_id, title, permission_mode NULL, model_overrides JSON NULL,
                   last_run_id NULL, archived, created_at, updated_at, last_active_at
wp_messages        id wcm_, conversation_id, role ('user'|'assistant'|'system'), content_enc, run_id NULL, attachments JSON,
                   citations JSON [{n, source_id}], client_msg_id NULL, created_at   UNIQUE(conversation_id, client_msg_id)
wp_pack_log        id, run_id, agent_id, query_hash, items JSON [{kind, id, tokens}], total_tokens, created_at   (what context was injected)
```
### 4.2 Orchestrator (`wk_*`) — design detail in investigation 04 §3
```
wk_runs            id wr_, org_id, user_id, profile_id, project_id NULL, conversation_id, trigger_message_id, idempotency_key,
                   title, goal_enc, mode, status ('planning'|'planned'|'running'|'paused'|'wrapping_up'|'succeeded'|
                   'partial_success'|'failed'|'cancelling'|'cancelled'), plan_version, budget JSON, used_tokens_in, used_tokens_out,
                   used_tool_calls, used_agents, used_wall_ms, max_parallel_agents, cancel_requested, pause_requested,
                   boot_id, lease_until, lease_epoch, last_event_id, result_enc, error, created_at, started_at, finished_at, updated_at
wk_plan_versions   run_id, version, author, plan_enc, created_at                       PK(run_id, version)
wk_tasks           id wt_, run_id, key, parent_task_id, spawned_by_agent_id, depth, title, brief_enc, role, model_pref JSON,
                   tools JSON, budget JSON, depends_on JSON, status, attempt, max_attempts, next_attempt_at, last_error,
                   result_enc, result_summary, result_kind, created_at, started_at, finished_at   UNIQUE(run_id, key)
wk_agents          id wa_, run_id, task_id, parent_agent_id, depth, attempt, role, model_id, model_fallbacks JSON, tools JSON, mode,
                   status ('queued'|'running'|'waiting_approval'|'waiting_children'|'waiting_input'|'paused'|'interrupted'|
                   'succeeded'|'failed'|'cancelling'|'cancelled'), lease_owner, lease_until, lease_epoch, step_n, budget JSON,
                   used_tokens_in, used_tokens_out, used_model_calls, used_tool_calls, used_wall_ms, waiting_on JSON,
                   cancel_requested, result_enc, result_summary, error, crash_count, created_at, started_at, finished_at
wk_steps           agent_id, n, kind ('system'|'user'|'assistant'|'tool'|'inbox'|'summary'), content_enc, reasoning_enc,
                   tool_calls JSON, tokens_in, tokens_out, finish_reason, model_id, seconds, created_at        PK(agent_id, n)
wk_tool_calls      id wc_, agent_id, run_id, step_n, idx, call_id, idempotency_key, tool, args_enc, args_hash, effect, risk,
                   status ('requested'|'awaiting_approval'|'approved'|'running'|'succeeded'|'failed'|'denied'|'interrupted'|'cancelled'),
                   approval_reason, decided_by, decided_at, exec_backend, exec_handle, result_enc, result_summary, error,
                   sources JSON, artifacts JSON, seconds, started_at, finished_at        UNIQUE(agent_id, step_n, idx)
wk_inbox           id wi_, run_id, target_agent_id NULL, sender, kind ('message'|'interrupt'|'redirect'|'queue'), body_enc,
                   client_msg_id, status ('pending'|'delivered'|'dropped'), delivered_agent_id, delivered_step, created_at, delivered_at
wk_events          id INTEGER PK AUTOINCREMENT, run_id, agent_id NULL, task_id NULL, type, payload_enc, created_at   INDEX(run_id, id)
wk_sources         id wks_, run_id, profile_id, project_id NULL, agent_id, url, final_url, title, site, kind ('web'|'pdf'|'academic'|
                   'file'|'browser'), retrieved_at, status_code, content_sha256, snippet_enc, text_ref NULL, meta JSON (doi, authors,
                   published, engine), created_at    INDEX(run_id)
wk_run_cache       run_id, key, value_enc, created_at     PK(run_id, key)   (search/fetch replay determinism)
wk_exec_sessions   id, run_id NULL, project_id NULL, workspace_id, backend ('aurora'|'spark'), remote_id, kind ('work'|'browser'),
                   state, created_at, last_used_at
```

## 5. API contracts

### 5.1 Semechka -> browser: `/api/work/v2` (cookie session + `X-CSRF-Token`; gate = `modes.work.enabled` + permission `mode.work` + `work2.enabled`)
Errors: `{"detail": {"code", "message"}}`. Everything a person does not own answers 404.
```
GET    /status                                -> {enabled, ready, problems[], exec:{backend, ready, detail}, research:{search, browser, fetch},
                                                  modes:[{id,label,allowed}], limits:{max_parallel_agents, max_depth, ...}}
GET    /models                                -> [{id, label, family, backend, state:'loaded'|'unloaded'|'unavailable', context, tools:'native'|'json'|'none',
                                                  structured, reasoning, vision, streaming, parallel, memory_gib, work_ready, limitations[], evidence{}}]
POST   /models/{id}/probe                     admin only; may load the model -> model record
GET    /profiles                              -> [profile]          POST /profiles {name, description?, identity?, instructions?, background?, ...}
GET    /profiles/{pid}  PATCH  DELETE         (DELETE = archive unless ?purge=1)
GET    /profiles/{pid}/knowledge              POST multipart (file) | json {title, text} ; DELETE /knowledge/{sid}
GET    /profiles/{pid}/memories?project_id=&status=   POST {text, kind, scope, project_id?} ; PATCH /memories/{mid} {text?, status?, pinned?} ; DELETE
GET    /profiles/{pid}/projects               POST {name, brief?, objectives?, instructions?, permission_mode?, model_prefs?}
GET    /projects/{prj}  PATCH  DELETE
GET    /projects/{prj}/knowledge  POST  ; GET /projects/{prj}/search?q=  -> [{kind, id, title, snippet, score}]
GET    /projects/{prj}/decisions  POST  ; PATCH/DELETE /decisions/{id}
GET    /projects/{prj}/findings   ; GET /projects/{prj}/artifacts ; GET /projects/{prj}/sources ; GET /projects/{prj}/runs
GET    /artifacts/{aid}           GET /artifacts/{aid}/content (download)   GET /artifacts/{aid}/preview (sandboxed, CSP no script for html unless 'interactive')
GET    /conversations?profile_id=&project_id=&standalone=1     POST {profile_id, project_id?, title?}
GET    /conversations/{cid}  PATCH {title?, permission_mode?, model_overrides?}  DELETE
GET    /conversations/{cid}/messages
POST   /conversations/{cid}/messages {text, attachments?, kind?:'message'|'queue'|'interrupt'|'redirect', client_msg_id}
                                              -> {message_id, run_id, delivered:'new_run'|'inbox'|'queued'}
GET    /runs?active=1                         -> background runs of this person (sidebar badge)
GET    /runs/{rid}                            -> run + counters + plan + tasks + agents (tree, no transcripts)
GET    /runs/{rid}/events?since=&focus=<agent_id>      SSE; ids = wk_events.id; ephemeral 'delta' frames only for focused agent(s)
GET    /runs/{rid}/agents/{aid}/transcript    -> steps + tool calls
POST   /runs/{rid}/cancel | /pause | /resume   POST /runs/{rid}/plan {tasks} ; POST /runs/{rid}/plan/approve
POST   /agents/{aid}/cancel                   POST /tool_calls/{tcid}/decision {decision:'approve'|'deny', note?}
GET    /tool_calls/{tcid}/result
GET    /projects/{prj}/workspace/tree?path=   GET /projects/{prj}/workspace/file?path=   PUT (upload)   DELETE
POST   /projects/{prj}/workspace/exec {command, cwd?} -> {exec_id}   GET /exec/{exec_id}/stream (SSE)   POST /exec/{exec_id}/cancel
       (conversations without a project use workspace `conv:<cid>` through the same routes under /conversations/{cid}/workspace/*)
GET    /runs/{rid}/browser                    -> [{id, agent_id, url, title, updated_at}]   GET /browser/{bid}/screenshot (png)
```
Event types (SSE `event:` = type, `data:` JSON with `id, run_id, agent_id, task_id, ts`): `run_status`, `plan_updated`,
`task_status`, `agent_started`, `agent_status`, `agent_finished`, `step` (complete assistant message), `tool_call`,
`tool_result`, `approval_request`, `approval_resolved`, `inbox_delivered`, `budget`, `source_added`, `artifact_added`,
`browser_update`, `notice`, `message` (final answer mirrored into the conversation), ephemeral `delta` {agent_id, kind:'text'|'reasoning'|'stdout', text}.

**Additive changes by workstream "engine" (all backward compatible; nothing above was removed or renamed):**
- `POST /conversations/{cid}/messages` body also takes `agent_id?` (address one agent of the active run) and
  `strategy?: 'auto'|'single_agent'|'deep'` (for a new run; default from the profile's research depth). A repeated
  `client_msg_id` returns the first answer again.
- `GET /status` also returns `models_ready` (work-ready models for the caller), `orchestrator: {running, agents_running_here}`
  and `tools_unavailable: [{name, reason}]` (tools not offered because a capability is missing).
- `GET /runs/{rid}` also returns `pending_approvals` (count) and `approvals: [tool call]` (the calls waiting for a decision).
- `POST /runs/{rid}/plan` takes `{tasks, notes?}`; `POST /runs/{rid}/pause` also returns `still_running: [agent id]` (they stop
  at their next step). New runs start in status `running`; `planned` only when the plan needs approval (Ask mode + deep work).
- Workspace: `tree` takes `depth` (1-6); `PUT file` accepts the raw body or a multipart field `file`; `exec` takes
  `network?` (only when the host offers it) and `timeout_s?`; `GET /exec/{exec_id}/stream` sends `stdout` frames `{text}`
  (SSE id = output offset, so Last-Event-ID resumes) and one final `exit` frame `{state, exit_code, seconds}`.
- `POST /models/{id}/probe?allow_load=1`; `GET /browser/{bid}/screenshot?live=1` (default: the newest stored screenshot).
- SSE: a stream ends with the comment `: end` once the run is terminal and everything was sent; after too many dropped deltas
  it sends `event: resync` and ends (reload the transcript, reconnect with `since`). `notice` events carry a `kind`
  (`service_restarted`, `message_received`, `model_fallback`, `waiting_engine`, `agent_setup`, `follow_up`, `queue_dropped`,
  `follow_up_failed`, `agent_message`).
- `wk_exec_sessions.kind` also uses `work_net` (an agent session with egress); no schema change.

### 5.2 Semechka -> Aurora workhost `https://<aurora>:8871/v1` (contract in `workhost/API.md`)
Auth: TLS with a pinned self-signed CA; each request signed `X-WH-Key`, `X-WH-Ts`, `X-WH-Nonce`,
`X-WH-Sig = hex(HMAC-SHA256(key, METHOD \n PATH \n QUERY \n TS \n NONCE \n sha256(body)))`, ±120 s, nonce replay cache.
The service accepts no image names, mounts, flags, capabilities or networks from the caller: only named templates.
```
GET  /health (unsigned, minimal)                GET /capacity -> {mem_limit_mb, mem_used_mb, running, max_running, templates, search, browser}
PUT  /workspaces/{ws} {instance, quota_mb}      DELETE /workspaces/{ws}
GET  /workspaces/{ws}/tree?path=&depth=         GET/PUT/DELETE /workspaces/{ws}/file?path=      POST /workspaces/{ws}/move {from,to}
POST /sessions {workspace, template:'work'|'browser', network:'none'|'egress', mem_mb, cpus, ttl_s, labels} -> {id, state}
GET  /sessions/{id}   DELETE /sessions/{id}   GET /sessions?label=k=v
POST /sessions/{id}/exec {argv?|shell?, cwd, env, timeout_s, idempotency_key} -> {exec_id, existing}
GET  /exec/{id} -> {state:'running'|'done'|'lost', exit_code, stdout_tail, stderr_tail, truncated, started, ended}
GET  /exec/{id}/stream?offset=  (SSE output chunks)        POST /exec/{id}/cancel  (process-group TERM, KILL after 10 s)
POST /sessions/{id}/browser {action:'goto'|'click'|'type'|'press'|'scroll'|'back'|'screenshot'|'extract'|'wait', ...}
     -> {url, title, text?, links?, screenshot_b64?}
POST /search {q, categories?, time_range?, language?, page?} -> {results:[{url,title,snippet,engine,published}], engines_failed[]}
POST /fetch {url, max_bytes?, render?:bool} -> {final_url, status, content_type, title, text, byline, published, links[],
     bytes_sha256, text_sha256, retrieved_at, pdf?:{pages, page_texts[]}, truncated}
```

### 5.3 Internal Python contracts
`semechka/work/contracts.py` (committed before the workstreams start) defines `LLMEvent`, `ModelClient`, `ModelInfo`,
`ToolSpec`, `ToolCtx`, `ToolResult`, `ExecBackend`, `ResearchClient`, `ContextPack`, `ContextBuilder`, `PolicyDecision`.
Every workstream codes against it; changes after the first commit are additive.

## 6. Security model

| Boundary | Control |
|---|---|
| Person -> data | Existing session + CSRF; ownership by `owner_user_id`; 404 for others; `mode.work` permission + `work2.enabled`. |
| Profile -> profile | `ProfileScope` choke point; SQL filter before decrypt; per-profile vault purpose; cross-profile read only via `cross_profile_grants` set by the owner, audited. |
| Agent -> tools | Tool effect classes + permission mode decide `auto | ask | deny` (§7). Subagent mode = min(parent, requested). Tools intersected with the parent's. Depth/agent/budget caps on the run row (atomic counters). |
| Agent -> host | Containers: rootless podman as `workrun` (no sudo, no login, not in kvm/libvirt/docker), `--cap-drop ALL`, `no-new-privileges`, read-only root, tmpfs /tmp, uid 65534 inside, pids/mem/cpu limits, only the workspace dir bind-mounted, no sockets mounted, no host paths. |
| Container -> network | Default `--network none`. `egress` template: pasta with `--no-map-gw`; nft drops every connection from uid `workrun` to 10/8, 172.16/12, 192.168/16, 100.64/10, 169.254/16, 127/8 (DNS to 127.0.0.53:53 allowed), fd00::/8, fe80::/10, ::1. The libvirt bridges and the Spark are therefore unreachable. |
| Semechka -> workhost | TLS + pinned CA + HMAC request signing + nonce cache; ufw allows 8871 from 192.168.20.193 only. Key files 0600, never printed, never in containers. |
| Web content -> agent | Untrusted envelope (`<untrusted source=...>`), instruction-like content flagged, no tool authority; memories never auto-written from tool output (proposed only from user turns/final answers). |
| Credentials | No router key, Semechka key or host credential ever enters a container. Agents cannot read Semechka settings. |
| Spark workloads | Tier B containers admitted through Spark Control (`spark-run` semantics: refuse < 16 GB headroom, exit 75/77 final). Model loading only through the router; Work never loads a model on a probe unless an admin asks. |

Honest boundary: both container hosts share a kernel with the agents (no gVisor/VM yet). Full Workspace Access for people who
are not administrators needs gVisor or a VM tier (Phase Two); Phase One keeps Work behind `mode.work` (platform admins on Salted).

## 7. Permission modes

Effective mode = min(global ceiling `work2.max_mode`, profile, project, conversation choice); every level can only narrow.

| Effect class | Ask | Automatic | Full Workspace Access |
|---|---|---|---|
| read (files, knowledge, search, fetch, read PDF, list) | auto | auto | auto |
| orchestrate (plan, spawn, wait, message) | auto | auto | auto |
| memory.propose / decision.propose | auto (proposed, user reviews) | auto | auto |
| write (create/edit workspace files) | ask | auto | auto |
| exec (run code/commands, no network) | ask | auto | auto |
| install / exec with network | ask | ask if elevated, else auto | auto |
| browser read (goto, screenshot, extract) | ask | auto | auto |
| browser act (click, type, submit) | ask | ask if elevated (forms with password/payment fields, submit) | auto |
| delete project files, overwrite many files | ask | ask | auto |
| memory.write active / decision.record | ask | ask | auto |
| external (any effect outside the workspace) | ask | ask | ask |
| host / credentials / other profiles | deny | deny | deny |

"Elevated" = deterministic risk rules (`policy.risk()`): `curl|wget ... | sh`, `git push`, `ssh`, `scp`, `nc`, writes outside
`/work`, `rm -rf` on the project root, package installs from URLs, browser typing into `type=password` fields, form submits.

## 8. Implementation workstreams and dependencies

```
 W0 contracts + package skeleton (orchestrator, before everything)
   ├─► W1 workhost (Aurora service, images, setup, deploy)        ──┐
   ├─► W2 models (capability registry, ModelClient, adapters)      ──┤
   ├─► W3 profiles/projects/knowledge/memory/context               ──┼─► W5 engine (supervisor, runner, policy, events, core tools, router)
   ├─► W4 research tools (search/fetch/pdf/academic/browser/sources)┘        │
   └─► W6 web UI (against the contract + mock)  ───────────────────────────┴─► W7 integration, throwaway instance on the Spark,
                                                                               real e2e, browser usability pass ─► W8 Salted deploy + verification
```
Each workstream runs in its own worktree/branch off `feature/work-overhaul` and owns disjoint files. Heavy work (pytest
beyond one file, vite builds, Playwright, image builds) runs on Aurora only, under `/mnt/storage/semechka-work-dev/`.

## 9. Acceptance criteria (Phase One is done only when all hold, verified on Salted unless noted)

1. Two profiles with different instructions and knowledge: a question answerable only from profile A's knowledge is answered
   in A and refused/not found in B; profile B's memory never appears in A's context log (`wp_pack_log`).
2. One project, two conversations: a decision and a brief recorded in conversation 1 are used correctly in conversation 2.
3. Runs succeed on at least three model families (Qwen MoE, Gemma 4, gpt-oss; plus a JSON-fallback model) with a matrix of
   measured capabilities.
4. A run with >= 3 subagents executing concurrently (overlapping `started_at`/`finished_at`), including a dynamically spawned
   follow-up agent created after a discovery, and a research-planning agent that itself delegates (depth 2).
5. A deep research run: >= 30 distinct sources with URL, retrieval time and hash; final report cites sources [n] that resolve;
   verified / conflicting / assumption / open sections; a code-based analysis step run in a container; report saved as artifact.
6. Real containers on Aurora: created, exec streamed, cancelled (process gone), cleaned up after TTL; browser session with
   screenshots; egress probes to the LAN, the Spark and 169.254.169.254 fail; internet succeeds.
7. Persistent project files survive container removal and a workhost restart; artifacts download from Semechka.
8. Ask parks write/exec; Automatic runs them and parks elevated ones; Full runs without prompts; a subagent cannot exceed its
   parent's mode (unit + live).
9. Closing the browser tab does not stop a run; reopening shows progress. Restarting `semechka-salted` during a run resumes it
   (agents re-queued, container jobs re-attached), with the restart visible in the timeline.
10. Browser usability pass at 1440 and 390 widths in the real deployed app, screenshots reviewed with AntiSlop; no FAIL.
11. No regressions: Chat streaming, Images/Videos pages, a media job submission still work on Salted; Spark Control shows no new
    unaccounted workload; video/Hsun services untouched.

## 10. Rollout sequence

1. W0 contracts committed. 2. W1-W4 and W6 in parallel; W1 includes the one-time privileged Aurora setup (reviewed scripts in
`workhost/setup/`, run via sudo over stdin, never printing the password). 3. W5 engine on top of W2-W4 contracts.
4. Merge all branches into `feature/work-overhaul`; full backend suite + web check + Playwright on Aurora; compare with the
0.21.0 baseline (10 known failures). 5. Throwaway instance on the Spark (fresh data dir, temporary port, removed after) for
real-model integration tests. 6. Build wheel 0.22.0 on Aurora. 7. Salted: verify idle (no running media jobs/turns), back up
DB + data + unit drop-ins (`backup_instance.sh` plus `workspaces/`, `work_artifacts/`, `work_goose/`), install wheel, add drop-in
with the workhost settings, restart, verify. 8. Real e2e + research demonstration on Salted with throwaway test accounts and a
test org/profile; clean up test data. 9. Final report.

## 11. Rollback

| Layer | Rollback |
|---|---|
| Salted app | `pip install --force-reinstall --no-deps ~/semechka-deploy/releases/semechka-0.21.0-py3-none-any.whl` in `salted/app/venv`, remove the `work2.conf` drop-in, `systemctl --user restart semechka-salted`. New tables are ignored by 0.21.0 (unversioned). Full restore: the pre-deploy backup (DB + data dir). |
| Settings | `work2.*` keys are new; 0.21.0 ignores them. |
| Aurora workhost | `sudo -u workrun systemctl --user disable --now semechka-workhost`; `workhost/setup/99-uninstall.sh` removes the nft table, ufw rule, slice drop-in, account and `/mnt/storage/semechka-work` (only on explicit request: it deletes workspaces). |
| Spark | No unit changes except the Salted drop-in. |
