# 04 - Orchestration engine design, background execution and recovery

Scope: how Semechka 0.21.0 (worktree `semechka-work2`, branch `feature/work-overhaul`, HEAD `09913e1`) runs things in the background today,
what survives a restart, and a concrete design for a durable multi-agent Work orchestrator.
All paths are relative to `backend/semechka/` unless they start with `web/` or `docs/`. Read-only investigation; nothing was run, built or changed.
Measured/observed facts are marked (OBS) with their source; things not verified are marked UNVERIFIED.

---------------------------------------------------------------------------------------------------------------------------------------

## 1. What exists today

### 1.1 Process model (one process, one event loop, many threads)

* `cli.py:90` `uvicorn.run(app, host, port, log_level="warning", proxy_headers=False)`: **one uvicorn process, one worker, no `--workers`**.
  Prod units (`deploy/spark/units`, OBS `systemctl --user cat semechka-salted`): `ExecStart=.../venv/bin/semechka serve`, `Restart=on-failure`,
  `TimeoutStopUSec=1min 30s`, `KillMode=control-group`, `ProtectSystem=strict`, `ReadWritePaths` = data dir (+ goose-sock). Salted MainPID 4540, 246 MB RSS, 31 tasks, NRestarts 0.
* Everything in-memory is therefore **per process and single-writer by construction**: `Scheduler` (`scheduler.py`), `jobs_svc._running`/`_lock` (`jobs_svc.py:26-27`),
  `Database._gate` (`db.py:20`), film/media wake events (`st.__dict__["film_engine_event"]`, `media_queue_event`, `media_queue_lock`), Goose `Manager.live`. Adding a second worker
  process would silently break all of these. The orchestrator must either keep the invariant "exactly one supervisor process" or be designed with DB-level leases (section 3.4).
* Startup/shutdown = FastAPI `lifespan` (`app.py:89-119`). Order (only when `cfg.background`, `config.py:37`):
  `_sweeper` task (retention, 300 s) -> `media_queue.recover_on_startup` -> `film_engine.recover_on_startup` -> `media_svc.pump` task -> `film_engine.pump` task ->
  `jobs_svc.recover_on_start` (requeues jobs left `running`) -> `goose_svc.startup` (settles interrupted turns, starts reaper thread) -> `work_svc.startup` (settle sessions, adopt/clean containers)
  -> `work_svc.sweeper` task -> `jobs_svc.pump` task -> `_seen_flusher` task.
  Shutdown (`app.py:114-119`): just `t.cancel()` on the tasks (not awaited), `goose_svc._mgr(st).close_all` (Goose processes end with the service), `flush_seen`. **There is no drain**:
  in-flight model calls/tools are abandoned and nothing is marked on the way out; recovery is entirely "next start finds the leftovers".

### 1.2 Database (SQLite, WAL, one in-process write gate)

`db.py` (84 lines) is the whole story:
* `create_engine(url, pool_pre_ping=True, connect_args={"check_same_thread": False, "timeout": 30})` (`db.py:19`); no `pool_size`/`max_overflow` passed, so SQLAlchemy's default pool applies (UNVERIFIED: QueuePool 5+10 on SQLAlchemy 2.x file SQLite).
* On connect: `PRAGMA journal_mode=WAL; foreign_keys=ON; synchronous=NORMAL` (`db.py:27-29`); `isolation_level=None` and a `begin` listener emits `BEGIN IMMEDIATE` when the connection has execution option `immediate` (`db.py:36`).
  OBS staging DB: `journal_mode=wal`, page_count 11352 (~46 MB), busy_timeout 5000 ms as seen from a fresh sqlite3 client (the app itself uses 30 s).
* `Database.writer()` / `upgrade()` (`db.py:39-62`): **a process-wide `threading.Lock` (`_gate`) is taken (30 s timeout) before `BEGIN IMMEDIATE`**, released on transaction end. Writers queue on the gate holding no pooled
  connection (the comment explains a pool-exhaustion deadlock this avoids). Effect: *all writes in the process are serialized in Python*, and SQLite's own lock never contends within the process (only with external tools such as a `sqlite3` CLI or a backup).
  Failure mode: gate not acquired within 30 s -> `OperationalError("database is locked (write queue timed out)")` -> HTTP 500 / a failed background tick.
* `db.session(write=True)` is the context manager used by every background component; `Session()` alone is a deferred read transaction.
* FastAPI side: `deps.get_db` (`deps.py:34-56`) starts GET and coroutine/`@slow_db` handlers as readers and other sync handlers as writers; `abegin_write(ctx)` (`deps.py:82-86`) = `to_thread(begin_write)` so a coroutine handler waits for the write gate on a worker thread, not on the loop.
  Known idiom for handlers that keep running after the response: `ctx.s.commit()` first ("a long poll must not hold a connection", `routers/work.py:218`, `routers/work_goose.py:131`).
* Retry idiom: `jobs_svc.run_job` retries a sync handler up to 4 times on `OperationalError` containing "locked" with 0.4*(n+1) s sleep (`jobs_svc.py:160-168`); `deps.flush_seen` swallows `OperationalError` (best effort); `work_engine.refresh_job` also catches it (`work_engine.py:362-367`).
* Sizes (OBS staging, row counts only): `jobs` 1155, `agent_runs` 28, `agent_steps` 204, `work_sessions` 0, `work_goose_sessions` 8, `work_goose_events` 355, `film_productions` 1, `film_nodes` 8, `media_jobs` 130. OBS salted: `work_goose_events` 711, everything else 0.
  The write load of Work today is tiny; the design question is what 8 parallel agents with streamed events will do to it (section 5).
* Non-SQLite: `db.py` branches on `url.startswith("sqlite")`, so a Postgres URL (`cfg.db_url`) is structurally supported; UNVERIFIED that the schema/migrations (`migrations.py`) are exercised on it.

### 1.3 Existing background machinery, component by component

| Component | File | Persistence | Restart behaviour | Concurrency control |
|---|---|---|---|---|
| Durable jobs (`jobs` table) | `jobs_svc.py`, `models_files.py:123` | row: status, payload JSON (ids only), result, `attempts`, `lease_until`, `cancel_requested`, progress | `recover_on_start` (`:83`) requeues every `running` job at boot (fails it if `attempts >= 3`); `recover_stale` (`:70`) requeues expired leases every pump cycle | `CONCURRENCY` per kind, in-memory counter `_running` (`:25-27`); kind `work` = callable reading `work.max_running_total` (`work_svc.py:1274`) |
| Agent run loop | `agent_svc.py` (`handle_agent` `:1181`, `_handle_agent` `:1204`) | `agent_runs` + `agent_steps` (unique `run_id,n`), step journal, usage counters in `run.usage` JSON | resumes by re-reading steps; a tool step `running`+`started` at death -> `interrupted` ("never replayed") unless extension `can_resume` | job lease (`LEASE_SECONDS=300`), heartbeat task every 75 s (`:928`), model calls through `Scheduler.slot` rank 400 |
| Work Mode (older, container-backed) | `work_svc.py`, `work_tools.py`, `work_runtime.py`, `work_engine.py`, `work_delegate.py` | `work_sessions`, `work_messages`, `work_events` (+ `agent_runs/steps`) | **resumes**: job requeued, step journal replayed, detached command re-attached by deterministic job key | per-user/total run limits, delegation depth/count settings |
| Work on Goose (what the web UI uses) | `goose_svc.py`, `goose_acp.py`, `goose_proxy.py`, `routers/work_goose.py` | `work_goose_sessions`, `work_goose_events` (seq = autoincrement id) | **does not resume**: `startup()` emits `turn_end: interrupted` + notice "Send your next message to continue" (`goose_svc.py:393-402`) | `Live.turn` single turn per session; `Manager.running_count() >= max_running`; threads |
| Media queue | `media_queue.py`, `media_svc.pump` (`media_svc.py:890`) | `media_jobs` incl. `request_enc`, `queue_order`, `remote_id`, `cancel_requested` | `recover_on_startup` (`:336`): never re-submits a job that has a `remote_id`; finalizes cancelled queued ones | `media.generation_concurrency` per backend, GPU/memory gate `_backend_gate` (`:371`), `asyncio.Lock` |
| Film DAG engine | `film_engine.py`, `film_planner.py`, `routers/film.py`, `models_film.py` | `film_productions`, `film_nodes` (depends_on_json, params_enc, media_job_id, output_asset_id, qc_json, retries) | `recover_on_startup` (`:380`): reset `running` CPU nodes to `pending`; GPU nodes whose `MediaJob` vanished -> `pending`; `assembling` films -> `running`. Completed nodes untouched | one GPU node per film, CPU nodes immediately, model-locality sort |
| Generation scheduler | `scheduler.py` | none, in memory | rebuilt empty ("in-flight streams die with the process too") | per-backend limit, per-user share, tiers + aging, `exclusive` model slot |
| Lifecycle | `lifecycle_svc.py` | none; reads engine | n/a | `wait_for_chat_slot`, load/unload checks |

### 1.4 The durable agent loop (`agent_svc.py`) - the most reusable precedent

Flow per job (`_handle_agent`, `agent_svc.py:1204-1222`): `RUN_LOOP` contextvar set -> heartbeat task -> loop { `_prepare_turn` (thread) -> either `_execute_tool` (thread) or `call_model` (loop) -> `_record_model` (thread) -> maybe `_execute_tool` }.

Properties worth keeping:
1. **Journal-first.** `_record_model` (`:1011`) writes the model step AND the tool step it requested **in one transaction** (`AgentStep` unique `(run_id, n)`, `models_agents.py`). A model step and the tool request can never be split by a crash.
2. **Authority recomputed every turn** (`_prepare_turn` `:860`: `still_authorised`, `ext.disabled_reason`, current model access via `resolve_model`) and every tool call (`AgentAuthz`).
3. **Resume bookkeeping** (`:889-905`): tool steps `status=running` with `meta.started` -> `interrupted` (or, if the extension `can_resume(step)`, flagged `meta.resumed` and re-run); `awaiting_approval` -> job becomes `awaiting_approval` and parks (consumes no worker); `approved` / `running`-not-started -> run it.
4. **Idempotent container commands** (`work_tools.py:209-215`): `job_key = "c" + sha1(f"{sid}:{run_id}:{step_n}")[:20]`; `work_runtime.op_spawn` (`work_runtime.py:498`) returns `existing: true` if `.jobs/<id>/request.json` already exists, so a restarted tool call **re-attaches** to the detached command instead of starting it again; `op_jobstat` (`:544`) reports `running|done|lost|absent`; `op_jobkill` (`:561`) SIGTERMs by pid after an `alive()` check on `/proc` cmdline; `op_killall` (`:589`) kills everything except init and the container's `sleep infinity`. `WorkExtension.RESUMABLE = (work_shell, work_python, work_git, generate_image, generate_video, wait_job)` (`work_svc.py:1075`).
5. **Cancellation path**: `work_svc.cancel` (`:766`) sets `job.cancel_requested`; the long-wait tools poll `jobs_svc.cancelled(job_id)` (`work_tools.py:246-250`, `work_engine.py:301-306`); the router then calls `interrupt_commands` -> `runtime.interrupt(container)` (kills what the container runs) after the cancel committed (`routers/work.py:195-198`).
6. **Limits** are read per turn: `max_steps`, `timeout_s` (sum of model+tool seconds in `run.usage["wall_s"]`), `max_observation_chars`; three consecutive parse failures abort (`:921-923`).
7. **Mid-run messages**: `post_message` (`work_svc.py:707`) appends a `WorkMessage` while a run is active; `WorkExtension.messages` (`:1087-1124`) places it before the first step recorded after it; a message arriving as the run ends starts a follow-up run (`_close_run` `:825`, `late` messages).
8. **Fair scheduling**: model calls go via `st.scheduler.slot(backend_id, user_id, rank=400, kind="agent", user_limit=1, max_depth=500, exclusive=...)` (`:987`), i.e. below interactive chat.
9. **Busy engine handling**: `EngineBusy` regex on adapter error text (`:944-959`): wait `BUSY_POLL_S=10`, up to `BUSY_WAIT_S=900`, then fail with the engine's words.

Weaknesses for a multi-agent orchestrator (all read from code):
* **Protocol**: JSON-in-text actions (`parse_action_ex` `:751`, one tool per model turn), non-streamed model output (`_call_model_once` collects all deltas, `:996-1000`). The adapter already supports native streaming `tool_calls` (`adapters/llamacpp.py:414-434` yields `{"type":"tool_calls","calls":[...]}`; `tools` only offered to models whose `tool_roundtrip` check passed, `:380-385`; `params["thinking"]` toggles reasoning `:370-376`). The orchestrator should use that, with the JSON protocol as fallback.
* **One agent per job.** Delegation (`work_delegate.delegate_once`, `work_delegate.py:134`) is a *synchronous tool call* that blocks a worker thread (`bridge()` -> `run_coroutine_threadsafe(...).result(timeout)`, `work_engine.py:46`), helper has **no tools**, depth tracked only by recursion in memory + `WorkEvent` rows (count via `summary LIKE 'Delegating to%'`, `:52`), not durable and not resumable (a restart mid-delegation loses the helper's answer; the parent tool step is marked interrupted and `delegate` is not in `RESUMABLE`).
* **Trap: `jobs.attempts` is incremented on every claim** (`jobs_svc.py:113-115`), and a job returns to `queued` after each approval (`work_svc.decide_approval` `:808`), each resume from pause (`:759`) and each lease loss. `recover_on_start` fails any `running` job with `attempts >= MAX_ATTEMPTS (3)` (`:88-91`). Reading the code: a run that was approved/paused three times and is then caught by a restart fails with "The server stopped repeatedly while running this job." (derived from code, UNVERIFIED by test). Staging `work` jobs: max attempts 1 (OBS), so it has not happened in practice.
* **Latent head-of-line blocking in `claim()`** (`jobs_svc.py:98-120`): selects the first 25 `queued` rows by `(priority, created_at)` then skips kinds at capacity. Today embed jobs are priority 300 (`embed_svc.py:421`) and work 150, so work wins; but any >=25 queued rows of a capped kind with better priority would starve every other kind. OBS staging: 994 `embed` jobs queued, priority 300, oldest created ~16 days before newest (the embedding backlog; not harmful to Work now).
* **Heartbeat per job**: one asyncio task and one single-row write per running job every 75 s (`:928-941`). Fine for 2 runs, wasteful for 30 agents; one batched UPDATE is enough.
* **Lease without fencing**: `recover_stale` requeues on `lease_until < now`; if the original coroutine is merely slow (loop blocked, GC, very long `to_thread` queue wait) it can run alongside the requeued copy; no epoch check on journal writes.
* **Default thread executor**: `asyncio.to_thread` uses the loop's default executor (default `min(32, cpu+4)` workers, UNVERIFIED for the Spark's CPU count). `_execute_tool` is awaited through `to_thread` and blocks a worker for the whole tool duration (a shell command can run for minutes). With many parallel agents this starves *everything else* that uses `to_thread`: SSE polling (`routers/work_goose.py:140`), `_prepare_turn`, sweepers.

### 1.5 The film orchestrator (precedent for DAG + planner + QC)

* **Tables** (`models_film.py`): `film_productions(id, user_id, project_id, status [planning|planned|running|paused|assembling|completed|failed|cancelled], brief_enc, plan_enc, model_policy, planner_model, output_asset_id, error, ...)`; `film_nodes(id, film_id, node_key, node_type [reference_image|video_shot|extract_last_frame|assemble], seq, status [pending|queued|running|completed|failed|cancelled], depends_on_json (list of node_keys), params_enc, resource_json, media_job_id, output_asset_id, qc_json, retries, error, timestamps)`. Params/prompts encrypted with `st.vault.encrypt(..., "media")` (`film_engine._enc/_dec`).
* **Plan -> edit -> start** (`routers/film.py`): `POST /plan` (LLM planner, not persisted), `POST /productions` (materialize, status `planned`), `PATCH /productions/{fid}/nodes/{nid}` (edit a node, `:408`), `POST .../start|pause|resume|cancel|assemble`, `.../nodes/{id}/retry|regenerate`. `materialize_production(..., idempotency_key=)` (`film_engine.py:58`) exists for double-submit protection.
* **Planner** (`film_planner.create_production_plan` `:793`): system prompt built from a `CapabilityRegistry`; LLM reply parsed by `_extract_json`; `validate_plan` checks the plan against model capabilities and produces a list of error strings; hard errors trigger a repair turn that feeds the exact errors back (`MAX_REPAIR_ATTEMPTS = 1` at `:30`, although the module docstring says 2); on total failure `_heuristic_fallback_plan` (`:682`) builds a deterministic plan; `normalize_plan` (`:443`) snaps durations/models. Planner LLM = either a direct zero-GPU <=4B llama-server URL (`_call_direct_planner_llm`, `response_format: json_object`, 75 s) or a registered backend (`_call_planner_llm` over `adapter.chat_stream`).
* **Engine** (`film_engine.pump/tick_once`, `:1107` / `:1012`): wake-up = `asyncio.Event` (`kick`) or 2.5 s timeout. Each tick, inside **one write transaction for all active films**: (1) `_sync_media_jobs_for_film` copies `MediaJob` status into nodes and runs QC on newly finished outputs (ffprobe via `_run_node_qc`, inside the write transaction, `:855`), (2) ready = pending with all `depends_on` completed, (3) CPU nodes spawn `asyncio` tasks that flip themselves `pending->running` under their own write session (guarded by `node.status != "pending"` check, `:473`, safe because of the process-wide write gate), (4) at most one GPU node per film is enqueued into `media_queue` (preferring reference images, then warm model), (5) `assemble` when all shots completed (or partial), (6) film fails only when nothing active/ready and some node failed, **keeping completed shots**. Auto-retry: exactly once per node on a failed `MediaJob` (`_sync_media_jobs_for_film`, `n.retries < 1`).
* **Recovery** (`film_engine.recover_on_startup` `:380`): the DB *is* the state; reset anything `running` that has no external handle, keep anything with an external handle (`media_job_id` exists) and let the next tick sync it. This "reconcile external handles, never re-submit" rule is the right model for tools.
* **Cancel** (`routers/film.py:347-372`): flips pending/queued/running nodes to `cancelled`, sets `cancel_requested` on linked media jobs (and finalizes the not-yet-dispatched ones), film -> `cancelled`. No hard kill of an engine-side job beyond what `media_svc.cancel`/the queue does.
* What to copy: DAG readiness rule, `depends_on` as keys, plan stored encrypted and editable before start, validate+repair+fallback planner pipeline, partial-success semantics, node-level retry, reconcile-on-boot. What not to copy: write transaction spanning external IO (ffprobe), at-most-one-in-flight-per-film as a hardcoded rule, retry budget of 1 hardcoded, status polling of children (use events).

### 1.6 Event stream to the browser

* **SSE over `fetch`, no WebSocket anywhere** (`grep` of `web/src`: only `lib/studio/inspector/live.svelte.ts` mentions `EventSource|WebSocket`; `web/src/lib/ws/` is the *workspace folder picker*, not websockets).
* Goose route `GET /api/work/conversations/{cid}/events` (`routers/work_goose.py:125-167`): `StreamingResponse(text/event-stream)`; the generator loops `await asyncio.to_thread(_poll, ...)` then `asyncio.sleep(0.25)`; a `: ping` comment every 15 s; `retry: 2000`; `Last-Event-ID` / `?since=` resume; `id: <seq>` = **global autoincrement id of `work_goose_events`**, which is "monotonic across the table, hence strictly increasing per session" (`models_goose.py:37-43`). `?format=json&wait=25` is a long-poll alternative. `_poll` also calls `session_out` (extra queries) on every iteration.
  Cost model: every connected tab = one thread hop + one indexed `SELECT ... WHERE session_id=? AND id>? ORDER BY id LIMIT 500` + payload decrypt/JSON every 250 ms **even when idle** (4 queries/s/tab).
* Old Work Mode route `GET /api/work/sessions/{sid}/events?since&wait<=25` (`routers/work.py:210-233`): long-poll with 0.4 s inner sleep.
* Producer side (Goose): `Live.emit` (`goose_svc.py:451`) = one write transaction per event (`GooseEvent` insert + `GooseSession.updated_at`), then `Manager.notify()` (a `threading.Condition` that nothing in the SSE route waits on; the route polls instead). Token/tool-output deltas are buffered per `(type,key,stream)` and flushed every ~100-120 ms or at 2000 chars (`:472-503`); each flush becomes **persisted** `assistant_delta`/`reasoning_delta` rows (so the DB stores the text twice: deltas and, via `_mirror`, the final message). OBS salted: 711 events for what is one test session.
* Client (`web/src/lib/workmode/client.ts:37-76` `followEvents`): `fetch` + `ReadableStream` parser, `last` seq tracking, exponential backoff 0.5 -> 10 s, give up on 4xx (except 408/429); `store.svelte.ts:70-86` batches events per animation frame (`queue` -> `apply(fold, batch)`), `fold.ts` folds into render state; `fromTranscript` rebuilds on load, so `transcript + since=last_seq` is the reconnect protocol.
* **Browser constraint**: Spark instances are served over plain HTTP on the LAN (`semechka-salted` `SEMECHKA_HOST=192.168.20.193`, "plain HTTP: use a trusted network" in `cli.py:84`). HTTP/1.1 allows ~6 concurrent connections per origin; every open SSE (chat, queue, work) takes one for its lifetime. One stream per agent is therefore not viable.

### 1.7 Scheduler and the LLM backend's real concurrency

* `Scheduler.slot(...)` (`scheduler.py:159`): per-backend `limit` (from backend option `max_concurrency` or setting `queue.backend_concurrency`, default **2**, `settings_reg.py:681`), per-user `user_limit` (`queue.user_slots_per_backend` default 1, "applies only while other people are waiting"), ordering `(tier, running-per-user, enqueued_at)` with aging 60 s, `exclusive` model slot (Sarness engines only: `adapters/sarness.py:207`; **llama.cpp router is not exclusive**), `abort` event for running tickets, `max_wait` timer, `max_depth` 50 (agents pass 500).
* OBS Spark router (`~/spark-llm/models.ini`): per-model `parallel = 1` or `2` and `ctx-size` 32 K-131 K (e.g. `qwen3.8-27b parallel=2 ctx 131072`, `qwen3.8-27b-agent parallel=1`, `qwen3.6-35b-a3b parallel=2`, `qwen3-coder-next parallel=2`, `qwen3.8-flash-next parallel=1 ctx 65536`, `gpt-oss-120b parallel=2`, `hermes-4-70b parallel=1`); shared flags `cache-ram=8192`, `cache-type-k/v=q8_0`, `flash-attn=on`. OBS `free -g` on the Spark: 121 GB total, 68 used, 53 available (unified memory, shared with the media engine).
  **So the true LLM parallelism is 1-2 streams per model.** A run with 6 "parallel" subagents on one 27B model executes at most 2 at a time; the scheduler queue is where the rest wait. Parallelism comes from (a) tool time (web/container work overlaps with other agents' LLM time), (b) using *different* resident models for different subagents, (c) small helper models. How many different models the router keeps resident at once (`--models-max`, `[*]` section shows no such key) is UNVERIFIED.
* Because agents hold a scheduler slot only for the duration of one model call (not for the whole run), tool-heavy agents interleave well; the design must keep that property (never hold a slot while waiting on children or tools).

---------------------------------------------------------------------------------------------------------------------------------------

## 2. Design goals mapped to what is missing

| Requirement | Today | Gap |
|---|---|---|
| Runs independent of the tab | Work Mode: yes (job). Goose: yes while the process lives | Goose turn dies with the process; no plan/DAG |
| Survive service restarts | Work Mode: resumes linear run. Goose: interrupted | Need resume for N concurrent agents + children + reattach |
| Checkpoints | Step journal per run | Need per-agent journals + task results + plan versions |
| Retries | Film: 1 auto-retry; agent: none; engine-busy waits | Need classified retry with backoff, per task and per tool |
| Budgets | steps / wall seconds per run; delegation depth/count | Need tokens/tool-calls/cost across a tree, hierarchical grants |
| Cancellation | job flag + container interrupt; film node flags | Need tree cascade + per-agent process kill + model stream abort |
| Steer mid-run | message appended to active run | Need interrupt / redirect / queue semantics, addressed to an agent |
| Many agents streaming | one stream per session, 250 ms DB polling | Need one multiplexed run stream, push wake-up, delta coalescing |

---------------------------------------------------------------------------------------------------------------------------------------

## 3. Proposed orchestrator

Naming: tables `wk_*`, module family `orch_*` (`orch_models.py`, `orch_svc.py`, `orch_runner.py`, `orch_events.py`, `orch_planner.py`). Content encrypted with `st.vault.encrypt(text, f"org:{org_id}:content")` exactly like `agent_svc._enc` (so existing key rotation/retention tooling applies). All ids use `uid("prefix_")` from `models.py`. Additive tables only (same rule as `models_goose.py` docstring: `Base.metadata.create_all` creates them, rollback to 0.21.0 leaves them unused; also register in `state.AppState.build` import list `state.py:41`).

### 3.1 Entities and tables

```
wk_runs                      one user goal inside a (profile, project, conversation)
  id (wr_), org_id, user_id, profile_id, project_id NULL, conversation_id NULL
  idempotency_key  UNIQUE(user_id, idempotency_key)        -- double click / tab retry
  title, goal_enc, mode ('ask'|'auto'|'full')              -- permission mode snapshot, not live-linked
  status                                                   -- see 3.2.1
  plan_version INT                                         -- current wk_plan_versions.version
  budget JSON   {tokens, wall_s, tool_calls, agents, depth, cost_micro, per_agent_tokens, per_task_attempts}
  used_tokens_in, used_tokens_out, used_tool_calls, used_wall_ms, used_cost_micro, used_agents   -- atomic counters (columns, not JSON)
  max_parallel_agents INT, max_parallel_tools INT
  cancel_requested BOOL, pause_requested BOOL, cancel_reason
  boot_id, lease_until, lease_epoch                        -- supervisor lease (3.4)
  last_event_id INT                                        -- cache of newest wk_events.id for cheap "anything new?" checks
  result_enc, error, created_at, started_at, finished_at, updated_at
  INDEX(status, updated_at), INDEX(user_id, created_at)

wk_plan_versions             the editable plan, append-only
  run_id, version  PK(run_id, version)
  author ('planner'|'user'|'lead_agent'), plan_enc JSON, validation JSON, created_at, applied_at NULL
  plan = {tasks:[{key, title, brief, role, depends_on:[key], model_pref, tools:[...], budget:{...}, success_criteria, parallel_group}], notes}

wk_tasks                     one node of the DAG (materialized from a plan version, or created dynamically)
  id (wt_), run_id, plan_version, key  UNIQUE(run_id, key)
  parent_task_id NULL, spawned_by_agent_id NULL, depth INT
  title, brief_enc, role, model_pref JSON, tools JSON, budget JSON
  depends_on JSON [keys], on_dep_failure ('block'|'skip'|'continue')
  status                                                   -- see 3.2.2
  attempt INT, max_attempts INT, next_attempt_at FLOAT NULL, last_error
  result_enc, result_summary(<=500), result_kind('final'|'partial')
  created_at, ready_at, started_at, finished_at
  INDEX(run_id, status)

wk_agents                    one execution of a task = one independent LLM loop (attempt-scoped)
  id (wa_), run_id, task_id, parent_agent_id NULL, depth, attempt INT
  role, model_id, model_fallbacks JSON, tools JSON, system_prompt_ref, mode (inherited, may be narrowed, never widened)
  status                                                   -- see 3.2.3
  lease_owner (boot_id), lease_until, lease_epoch INT      -- fencing token, bumped on every claim
  step_n INT                                               -- next journal index
  budget JSON  (granted: tokens, wall_s, tool_calls, children)
  used_tokens_in, used_tokens_out, used_model_calls, used_tool_calls, used_wall_ms, used_cost_micro
  waiting_on JSON ([agent ids] | {approval: call_id} | {inbox:true} | {until: ts})
  cancel_requested BOOL
  result_enc, error, crash_count INT, created_at, started_at, finished_at
  INDEX(run_id, status), INDEX(status, lease_until)

wk_steps                     the journal = the agent's transcript (one row per model turn or injected message)
  agent_id, n  PK(agent_id, n)                             -- like AgentStep UNIQUE(run_id, n)
  kind ('system'|'user'|'assistant'|'inbox'|'summary')
  content_enc, reasoning_enc NULL (not sent back to the model), tool_calls JSON [{call_id, name, args_hash}]
  tokens_in, tokens_out, finish_reason, model_id, seconds, created_at
  -- an assistant step and its wk_tool_calls rows are inserted in ONE transaction (same guarantee as _record_model)

wk_tool_calls
  id (wc_), agent_id, step_n, idx  UNIQUE(agent_id, step_n, idx)
  idempotency_key  = sha1(agent_id:step_n:idx)[:20]        -- same trick as work_tools.job_key
  tool, args_enc, args_hash
  effect ('read'|'idempotent'|'mutating'|'external')        -- declared by the tool, drives replay policy (3.5)
  status                                                   -- see 3.2.4
  approval ('none'|'pending'|'approved'|'denied'|'expired'), approval_reason, decided_by, decided_at
  exec_backend ('aurora'|'spark'|'engine'|'web'|'local'), exec_handle NULL (container job id / media job id / pid)
  result_enc, result_summary, error, sources JSON NULL (citations/provenance), artifacts JSON NULL
  bytes_out, seconds, started_at, finished_at, attempts

wk_inbox                     user/agent messages that steer a running tree
  id (wi_), run_id, target_agent_id NULL (NULL = the run's lead agent), from ('user'|'agent'|'system')
  kind ('message'|'queue'|'interrupt'|'redirect'|'approval_note')
  body_enc, status ('pending'|'delivered'|'dropped'), delivered_agent_id, delivered_step, created_at, delivered_at

wk_events                    durable, ordered, what the browser sees
  id INTEGER PK AUTOINCREMENT   (global monotonic = SSE id; per run strictly increasing)
  run_id, agent_id NULL, task_id NULL, type, level ('run'|'agent'|'detail'), payload_enc, created_at
  INDEX(run_id, id), INDEX(agent_id, id)

wk_run_cache                 (optional) tool result cache for replay determinism: (run_id, key) -> result_enc   -- web fetch/search
```

Notes on shape:
* `wk_agents` is separate from `wk_tasks` so a retried task has several executions (attempts) each with its own transcript and usage; the last good partial output of a failed attempt is copied to `wk_tasks.result_enc` (`result_kind='partial'`) and handed to the next attempt as context (section 3.7).
* The lead/orchestrator is itself a `wk_agents` row (`parent_agent_id NULL`, `depth 0`, role `lead`, task key `__lead__`) so the same loop code runs everyone, and "message the lead" is just an inbox target.
* Counters are real columns so budget enforcement is one atomic `UPDATE ... SET used_tokens_out = used_tokens_out + :n RETURNING ...` rather than read-modify-write of a JSON blob (current `run.usage` JSON is read-modify-write inside one transaction, fine for one writer, but not when N agents account concurrently).
* Existing tables reused as-is: `Agent`/`AgentVersion` (profile instructions/limits/approval policy can be mapped to Work Profiles), `AgentMemory`, `WorkArtifact`, `WorkSkill`, `MediaJob`/`MediaAsset` for generation tools, `Job` only as a *thin wake-up shell* if we want the existing pump (see 3.4 option A).

### 3.2 State machines

#### 3.2.1 Run
```
 draft ──plan──► planning ──ok──► planned ──(approve | auto)──► running ◄──resume── paused
                    │ fail            │ edit (new plan_version)      │ │ pause_requested (after current steps)
                    ▼                 ▼                              │ └──────────────► paused
                 failed        planned (v+1)                         ├─ all tasks terminal, >=1 succeeded ─► succeeded (or partial_success)
                                                                     ├─ nothing runnable & a required task failed ─► failed (completed work kept)
                                                                     ├─ budget exhausted ─► wrapping_up ─► partial_success
                                                                     └─ cancel_requested ─► cancelling ─► cancelled
 any non-terminal ──restart──► status unchanged; supervisor reclaims (3.4)
```
`partial_success` is a terminal status distinct from `succeeded`/`failed` (film precedent: "keep completed shots"). `awaiting_input` is not a run status: waiting agents carry it, the run stays `running`.

#### 3.2.2 Task
```
pending ──deps all succeeded──► ready ──claim──► running ──ok──► succeeded
   │ dep failed: block→blocked | skip→skipped | continue→ready          │ transient error & attempt<max → retry_wait ─(next_attempt_at)→ ready
   ▼                                                                      │ permanent / attempts exhausted ─► failed (partial result kept)
 cancelled ◄── cancel (any non-terminal)                                  └ budget_exhausted ─► succeeded(partial) | failed
```
Readiness is the film rule (`all(deps completed)`) evaluated by one SQL/Python pass per wake-up. Dynamic tasks (spawned by agents) are inserted `pending` with `depends_on` = the spawner's wait set (usually empty).

#### 3.2.3 Agent execution
```
queued ──claim(lease_epoch++)──► running ◄───────────────────────────────┐
                                    │                                     │
        model call in flight ───────┤  (no state change; slot held only during the call)
        tool(s) running ────────────┤  status stays running; calls tracked in wk_tool_calls
        approval needed ────────────┼─► waiting_approval ─(decision)─► queued      (lease released, no thread, no slot)
        spawned children, awaiting ─┼─► waiting_children ─(all children terminal)─► queued   (continuation, see 3.6)
        no tools & wants user input ┼─► waiting_input ─(inbox message)─► queued
        pause_requested ────────────┼─► paused ─(resume)─► queued
        final answer ───────────────┼─► succeeded
        error (transient) ──────────┼─► queued (same agent, step retry; attempts in wk_tool_calls / step)  or  failed → task retry creates a NEW wk_agents row
        crash / restart / lease loss┼─► interrupted ─(reclaim)─► queued   (crash_count++, never attempt++)
        cancel_requested ───────────┴─► cancelling ─► cancelled
```
Agents never hold a worker while `waiting_*`: the asyncio task ends and the row is re-queued by the event that satisfies the wait (this removes the parent-holds-slot-waits-for-child deadlock that the synchronous `delegate` tool would have with bounded slots).

#### 3.2.4 Tool call
```
requested ─policy─► awaiting_approval ─approve─► approved ─► running ─► succeeded
    │                      └─deny/expire─► denied                │ ├─► failed (error text returned to the model)
    └─policy allows─────────────────────────► approved(auto)     │ ├─► interrupted (restart; replay by `effect`)
                                                                 └─► cancelled
```

### 3.3 Execution model

* **One `Supervisor`** (asyncio task started in `lifespan` after the existing pumps; `work2.pump(st)`), event-driven: `kick(st)` (an `asyncio.Event`, same idiom as `film_engine.kick`) on every state change, plus a 2 s safety tick (film uses 2.5 s). Each wake-up: (1) apply cancel/pause flags, (2) materialize ready tasks into `queued` agents, (3) start `queued` agents while under global/run limits (3.8), (4) release finished slots, (5) close runs whose tasks are all terminal, (6) schedule retries whose `next_attempt_at` passed, (7) wake parents whose children finished.
  All DB reads for steps 1-7 are one short read transaction; mutations are tiny write transactions. **No IO inside a write transaction** (counter-example to avoid: film tick running ffprobe, `film_engine.py:855`).
* **One `AgentRunner` coroutine per running agent**, on the main loop (so `Scheduler`, `media_queue` locks and `adapter.chat_stream` stay on their loop, same reason `agent_svc.RUN_LOOP` exists, `agent_svc.py:1198-1205`). Loop body (per iteration):
  1. `prepare` (thread): fenced load of agent row + journal + inbox; re-authorise (reuse `jobs_svc.still_authorised`, `services.load_principal`, current model access exactly as `_prepare_turn`); check budgets; deliver inbox messages by inserting `wk_steps(kind='inbox')`; reconcile unfinished tool calls (3.5); build messages (+ context-window fitting via `chat_svc.fit` and `work_prompt.fit_steps` digesting, which already exist).
  2. `call_model`: `Scheduler.slot(backend_id, user_id=<run-scoped key>, rank=agent tier, kind="agent", label=<role>@<alias>, model_id, exclusive, user_limit=<setting>)` -> `adapter.chat_stream(real_id, messages, {tools, tool_choice, thinking, max_tokens})`; text/reasoning deltas go to the *ephemeral* event bus (3.9); native `tool_calls` collected; `usage` -> counters. Abort = task cancellation closes the `httpx` stream (adapter holds it in `async with`, `llamacpp.py:393-395`); llama-server stops generating when the client disconnects (UNVERIFIED on this router build; test before claiming).
  3. `record` (thread, ONE transaction): insert the assistant `wk_steps` row + its `wk_tool_calls` rows (status `requested`, or `approved` when policy allows, or `awaiting_approval`), add usage counters with fencing `WHERE lease_epoch = :e`. A crash can never leave a tool call without its step or a step without its calls.
  4. Execute approved tool calls: independent calls of one step run concurrently (`asyncio.gather`, bounded by `max_parallel_tools`), each in the **dedicated tool executor** (section 3.8), each marking `running`+`started_at` in a short transaction *before* execution, and completing with result in another. Long container commands use the detached-job protocol (3.5).
  5. Loop, or finish when the model answers with no tool calls / calls `finish(result, partial=False)`.
* **Lead agent tools** (the orchestration API the model sees, all implemented as DB mutations + `kick`): `plan.get`, `plan.revise(diff)`, `spawn_agent(task, role, model?, tools?, budget?, depends_on?)` -> `{agent_id, task_id}`, `wait_for(agent_ids | any | all, timeout_s)` (parks the caller, 3.6), `get_result(agent_id)`, `message_agent(agent_id, text)`, `cancel_agent(agent_id)`, `finish`. Subagents get a *restricted* subset (no `spawn_agent` beyond the depth limit; tools intersected with the parent's and with the run's permission mode; mode can only narrow).
* **Model choice** per agent: `task.model_pref` (capability filter from the universal model-discovery work: `tool_calling`, `structured_output`, `reasoning`, `context`, `vision`) -> profile preference -> run default; a `model_fallbacks` list used on persistent failure of the primary (3.7). Lead and planner prefer models with verified `tool_roundtrip`; helper-only small models (`work.helper_only_models`, `work_svc.helper_only`) are allowed as leaf agents without tools.

### 3.4 Leases, heartbeats and restart reclaim

Process identity: `boot_id = uuid4()` generated at supervisor start (kept in memory and written to rows it claims). Because Semechka currently runs exactly one process, **"lease owned by a different boot_id" means "owner is dead"** and can be reclaimed immediately, which is what `jobs_svc.recover_on_start` does today ("at process start nothing is running here"). Time-based expiry is the fallback for a wedged loop and the hook for a future second worker.

* Claim (`queued -> running`), in one write transaction: `UPDATE wk_agents SET status='running', lease_owner=:boot, lease_until=:now+LEASE, lease_epoch=lease_epoch+1, started_at=COALESCE(started_at,:now) WHERE id=:id AND status='queued'` ; `rowcount==1` or somebody else won. The returned `lease_epoch` is the fencing token held by the runner.
* Fencing: every journal/usage/status write from the runner carries `AND lease_epoch=:e`; `rowcount==0` -> `LeaseLost` exception -> the runner exits silently (its successor owns the agent). Covers the reaper-vs-slow-loop race that `jobs_svc` has no answer for.
* Heartbeat: **one** batched statement every 15 s: `UPDATE wk_agents SET lease_until=:now+LEASE WHERE lease_owner=:boot AND status='running'` (+ same for `wk_runs`). `LEASE = 90 s` (jobs use 300 s because their heartbeat is every 75 s). Heartbeat must be a loop task independent of agent coroutines and it must not use `to_thread` through the shared executor (use a small dedicated 1-thread executor or do it inline with a very short transaction) so that a saturated thread pool cannot cause a false lease expiry.
* **Boot reconcile** (`recover_on_startup`, called from `lifespan` right after `jobs_svc.recover_on_start`, before pumps start, like `film_engine.recover_on_startup`):
  1. `wk_agents` with status `running` and `lease_owner != my boot_id` -> `status='interrupted'`, `crash_count+1`, event `agent_interrupted(reason='restart')`; then -> `queued` unless `crash_count >= 3` (-> `failed`, task retry policy decides). **`crash_count` is separate from `attempt` and from approval/pause cycles** (fixes the `jobs.attempts` trap, 1.4).
  2. `wk_tool_calls` `running` for those agents: mark `interrupted` (decision by effect class made lazily when the agent is next prepared, 3.5).
  3. Agents `cancelling` -> `cancelled` (they were asked to die; finish the job), runs `cancelling` -> `cancelled`, kill leftover containers' jobs by `exec_handle`.
  4. Runs `running` with no lease holder get a supervisor (the supervisor is global, so just keep them; nothing to do).
  5. `kick`.
* **Graceful shutdown** (new; `lifespan` after `yield`): set `draining`; stop claiming; for each running agent mark `status='interrupted', reason='shutdown'` in ONE transaction (so restart resumes instantly and the UI says "service restarting", not "agent stuck"), cancel the runner tasks, await them with a short timeout, **do not** kill detached container jobs (reattach on boot). systemd allows 90 s (`TimeoutStopUSec=1min30s`). Today `app.py:114-116` cancels tasks without awaiting and writes nothing.
* **Periodic reaper** (every 30 s): agents `running` with `lease_until < now` and the runner task not present in the in-memory `runners` dict -> same path as boot reconcile for that row.
* Optional deployment hardening (recommendation R1): run the supervisor + runners in a **second systemd user unit** (`semechka-work-<inst>.service`, same code, `SEMECHKA_ROLE=worker`) so that a web deploy/restart (which happens often: Salted/Roasted/Staging redeploys) does not interrupt agents at all. With the DB-lease design this is a config change, not a rewrite, but it needs: web process sets `background` off for the supervisor, cross-process wake-up (poll 1-2 s or a `wk_wake` table row/sqlite `PRAGMA data_version` poll) instead of the in-process `asyncio.Event`, and the in-process `Scheduler`/`_gate` then span only the worker process for agent traffic while chat uses the web process's scheduler, which breaks the shared fairness between agents and interactive chat (scheduler is in memory). Decide after measuring; first ship in-process.

Option A vs B for the top-level driver: (A) keep a `jobs` row of kind `orch` per run purely to reuse `jobs_svc` claim/cancel/authorisation (`still_authorised`) and the admin job UI; (B) own lease columns on `wk_runs`/`wk_agents` as above. Recommend B: `jobs.claim` has the window/attempts traps, its heartbeat is per job, and `CONCURRENCY` is per kind not per run; but mirror one read-only `jobs`-style row is not needed.

### 3.5 Idempotent tool steps and replay policy

Every tool declares an `effect` class at registration (extend `agent_svc.ToolSpec`, `agent_svc.py:41`: it already has `sensitive` and `mutating`):

| effect | examples | after restart with status `running` |
|---|---|---|
| `read` | read file, list dir, `web_search`, `web_fetch`, rag search, `job_status` | re-run silently (cache web results in `wk_run_cache` keyed by `sha1(tool,args)` so replay returns the *same* pages, keeping citations stable) |
| `idempotent` | `write_file` of full content, `mkdir`, create-or-replace artifact | re-run (same args, same result) |
| `mutating` with handle | container `shell`/`python`/`git`, `generate_image/video` | **re-attach** using `idempotency_key` as the job name; never start twice (existing mechanism: `op_spawn existing:true`, `op_jobstat`, media request key `work_engine.request_key`/`same_request`, `:554-590`) |
| `mutating` no handle | append to file, `git push`, browser click sequences | mark `interrupted`; the model is told "may or may not have completed, check state" (existing text in `agent_svc.step_messages`, `:844-847`) and decides; mode `full` may allow auto-reapply only for explicitly marked-safe tools |
| `external` | send email, post to a service, spend money | never replayed automatically; requires fresh approval in every mode but `full`, and even then only if the tool declares an idempotency header it can pass |

Execution handle protocol (generalizing `work_runtime` jobs): `exec_handle` = `<backend>:<container>:<jobid>`; runner polls `jobstat` (`running|done|lost|absent`). `lost` (process vanished without result) -> `interrupted`. Results larger than N KB are written as files in the workspace and the tool result references the path (existing artifact flow) so `wk_tool_calls.result_enc` stays small.
Reconcile step in `prepare`: for each `wk_tool_calls` with `status in (running, interrupted)` for this agent: apply the table above; for `awaiting_approval/approved/requested` simply continue. Resulting model-visible text for `interrupted` is the existing wording.

Browser automation, Playwright sessions and similar stateful tools: treat the *session* (cookies, page) as a resource owned by the agent with an `exec_handle`; after restart re-create it and tell the model "browser session was restarted, current URL lost" rather than pretending continuity.

### 3.6 Subagents, delegation depth and waiting (no blocked threads)

* `spawn_agent` (executed inside the parent's tool step): validates `depth+1 <= run.budget.depth` (default 2, ceiling 4; mirrors `work.delegation_max_depth`, `settings_reg.py:630`), `used_agents < budget.agents` (like `work.delegation_max_count` 8, `:632`), budget slice, model visibility (the person's *current* model access, as `work_delegate.delegate_once` does via `models_of/find_model`: an unavailable model "answers exactly like a model that does not exist"), tool narrowing; inserts `wk_tasks`(dynamic) + `wk_agents(status=queued)` in the same transaction as the parent's tool-call result; returns ids immediately (non-blocking). The tool step is `succeeded` at once.
* `wait_for(ids, mode=all|any, timeout)`: parent persists `waiting_on` and moves to `waiting_children`; runner returns; supervisor wakes the parent when the condition holds (event from child completion) and inserts the children's results as a tool-result step (`result_summary` + pointers, full text via `get_result`). Resume after restart is free: the state is `waiting_on` in the DB.
* Budget carving: child budget = min(requested, parent remaining * share). Unspent child budget returns to the parent on completion (`UPDATE` adding back); the root run budget is the only absolute cap and is enforced by the *same atomic counter* on `wk_runs`, so a runaway tree cannot exceed it even if a child's slice is mis-set.
* Fan-in discipline: results returned to a parent are bounded summaries (<= 4 KB each) + artifact refs, so the lead's context does not explode with 8 transcripts. Full transcripts stay per agent for the UI.
* Loop/cycle guards: reject `spawn` whose `(role, brief hash)` already exists as a non-failed sibling in this run; per-agent consecutive identical tool calls (same args hash) >= 3 -> inject a nudge, >= 5 -> fail the agent with `loop_detected` (cheap deterministic check on `wk_tool_calls.args_hash`).

### 3.7 Retries, backoff and partial results

Error classes (a small classifier next to the adapter error handling; the film code and `agent_svc` already use text matching like `_BUSY`):
* `engine_busy` (memory held by another job): stay inside the step loop; poll every 10 s up to 15 min (existing `BUSY_POLL_S/BUSY_WAIT_S`), emit one `waiting_engine` event per minute; does not consume an attempt.
* `transient` (adapter `AdapterError` connection reset, 5xx, timeout, queue timeout `QueueTimeout`, tool `lost`): retry **the step** up to 3 times: delay `min(300, 5 * 2**n) * uniform(0.8, 1.2)` seconds (stored as `wk_agents.waiting_on={until: ts}`, no thread held).
* `model_unavailable`/`context_overflow`: switch to the next of `model_fallbacks` (re-fit context), counts as one attempt.
* `bad_output` (invalid tool JSON, empty answer): up to 2 repair turns with the exact error appended (film planner repair idiom; `agent_svc` aborts after 3 consecutive parse failures, `:921`).
* `permanent` (policy denial, authorisation lost, tool not allowed, workspace gone): no retry; fail the task.
* `budget`: never retried; goes through wrap-up (below).

Task-level retry: when an agent execution fails with a retryable class after its own step retries, the supervisor creates a **new `wk_agents` attempt** (task `attempt+1`, `next_attempt_at` backoff). The new attempt starts with: the task brief + a machine-written "previous attempt" digest (last assistant text, list of artifacts/files produced, tool calls that succeeded) so partial work is reused instead of redone. `max_attempts` default 2 (3 total tries for critical tasks), configurable per task.

Partial-result preservation:
1. Everything produced is in the journal (`wk_steps`, `wk_tool_calls`) and workspace files/artifacts; failing a task never deletes those.
2. On every successful tool call that produced an artifact or source, `wk_tasks.result_enc` is *not* overwritten; instead a rolling `partial` summary is kept on the agent (`wk_agents.result_enc` updated at each assistant step end with the latest "findings so far" text if the model supplies it via `note_progress`; otherwise the last assistant text).
3. Budget exhaustion/cancel-with-grace: the runner issues one **wrap-up turn** with a reserved token allowance (e.g. 5% of the agent's grant, min 1 K tokens), tools disabled, instruction "summarise what you have, what is missing", stored as `result_kind='partial'`.
4. Run completion with some failed tasks = `partial_success`; the final report agent (lead) is told which tasks failed and which results are partial, and must cite provenance (`wk_tool_calls.sources`).

### 3.8 Concurrency limits and budgets

Four independent gates, outermost first (all are settings in the `work.*` family, `settings_reg.py:586-661`, plus per-run overrides clamped to them):

| Gate | Default | Where enforced | Notes |
|---|---|---|---|
| Global running agents | 6 (`work.max_running_agents`) | supervisor start loop, in-memory counter rebuilt from DB at boot | replaces `work.max_running_total` for sessions; counts only `running`, not `waiting_*` |
| Per user running agents | 4 | supervisor | fairness; per-user ordering uses wait time aging like `Scheduler._key` |
| Per run running agents | `run.max_parallel_agents` (default 3, ceiling 8) | supervisor | the DAG can be wider than this; extra tasks stay `ready` |
| Per model/backend LLM calls | backend `max_concurrency` option or `queue.backend_concurrency` (2); **set it to the router's `parallel` for the model**; the scheduler's per-backend limit is per backend, not per model, so a 2-slot backend with two different 1-slot models can over/under-book (extend `Scheduler.submit` with an optional per-`model_id` cap, small change in `_dispatch`) | `Scheduler.slot` (unchanged API; new kwarg) | agents use `kind="agent"`, tier below chat (rank 400 today) |
| Tool concurrency | per run 4, per container host 8, CPU/mem admission via existing `_admit_memory` idea (`agent_svc.py:1260`) and Aurora/Spark Control workload policy for GPU-heavy tools | tool dispatcher | GPU/heavy workloads on the Spark must go through `spark-run` / Spark Control (workload authority); the orchestrator must treat a "blocked/masked" answer as final, never retry around it |

Scheduler detail that matters: `Scheduler.submit(user_limit=1)` "applies only while someone else is waiting"; with one user running 6 agents and another user chatting, the agent tickets are tier 3 (rank 400 -> `tier_for_rank` 2) and the chat user's ticket goes first, which is the wanted behaviour. For agents of one run, pass a **run-scoped key as `user_id`** is wrong (it breaks per-person fairness); keep the real `user_id` and raise `user_limit` to `run.max_parallel_agents` for `kind="agent"`.

Dedicated executors: create `ThreadPoolExecutor(max_workers=N_tools, thread_name_prefix="wk-tool")` for tool bodies (and a separate 2-thread one for journal writes/heartbeat), and call `loop.run_in_executor(...)` instead of `asyncio.to_thread` in the orchestrator, so tool runtime cannot starve SSE/HTTP (1.4).

Budgets (all counters atomic columns, checked *before* a call and charged *after*):
* tokens (in+out; local models cost 0 money but tokens bound context and time), wall-clock (run and agent; agents measure `used_wall_ms` as time in model+tool, excluding `waiting_*` like `usage.wall_s` today), tool calls, agents spawned, depth, and `cost_micro` for metered external models (price table per `Model`, 0 for local; GPU-seconds can be tracked as a separate informational counter by the media tools).
* Soft limit at 80%: event `budget_warning` + a system step telling the agent to converge. Hard limit: `wrapping_up` (3.7.3). Per-agent grants carved from the run budget (3.6).
* Pre-check atomically: `UPDATE wk_runs SET used_tokens_out = used_tokens_out + :n WHERE id=:id AND used_tokens_in + used_tokens_out + :n <= :cap RETURNING ...`; zero rows = refuse. Use `max_tokens` of the call as a *reservation* before the call and true-up after (so N concurrent agents cannot jointly overshoot by N calls).
* Existing per-person daily quota `agent_runs_per_day` (`work_svc.post_message` -> `usage_svc.runs_today`) stays at run creation; per-model usage accounting continues through `usage_svc` (agent calls should write `UsageEvent` like chat so admin dashboards stay truthful; today `_call_model_once` writes none, UNVERIFIED - not seen in the function).

### 3.9 Cancellation

Two-phase and tree-wide:
1. API `POST /runs/{id}/cancel` (or `/agents/{id}/cancel`, `/tasks/{id}/cancel`): in ONE transaction set `cancel_requested=1` on the run (or subtree: recursive CTE over `parent_agent_id`) and on every non-terminal agent, set not-yet-started tasks `cancelled`, `queued` agents `cancelled`, tool calls `requested/approved/awaiting_approval` -> `cancelled`; insert event `cancel_requested`; commit; then (after commit, like `routers/work.py:195`) `kick`.
2. Fast path in-process: `runners[agent_id].task.cancel()` -> `CancelledError` inside `chat_stream` closes the HTTP stream; inside a tool wait, the runner calls the tool's `cancel(exec_handle)`: container jobs `op_jobkill` (SIGTERM to the *process group*; current `op_jobkill` signals only the pid, `work_runtime.py:561`, so add `os.killpg` + SIGKILL after a 10 s grace, mirroring `goose_svc.Live.cancel`'s hard-kill thread, `:953-971`), media jobs `media_svc.cancel`, browser sessions closed. The scheduler ticket's `abort` event is set for a running ticket (`Scheduler.cancel`, `:244`).
3. Slow path (restart or runner not present): the reaper finds `cancel_requested` agents without a runner and finalizes them `cancelled`, killing by `exec_handle`.
4. Deadline: agents still `cancelling` after 30 s are force-finalized, events say so. Cancelled agents keep their journal; partial results are readable.
5. Parent cancel never leaves children running: cancellation is by `run_id`/subtree, not by "parent will tell them".
6. `pause` is not cancel: sets `pause_requested`; runners park at the next step boundary (`paused`), release slot and lease, keep containers; `resume` re-queues. (Same semantics as `work_svc.pause`, `:741`.)

### 3.10 Steering a running tree (interrupt, redirect, queue)

All user input becomes a `wk_inbox` row (durable, ordered by id, idempotent by client message id) + `kick`:
* `message` (default while running): delivered to the target agent (lead if none) at its **next prepare** as a `wk_steps(kind='inbox')` step "The person sent another message while you were working:" (same text and placement rule as `WorkExtension.messages`, `work_svc.py:1111-1119`).
* `interrupt`: also aborts the in-flight model call of the target (cancel the stream; discard the partial text, record it as an `assistant` step with `finish_reason='interrupted'` so the transcript is honest), and aborts tool calls whose effect is `read`/handle-bearing; mutating handle-less tools are allowed to finish. Optionally pauses siblings (`scope: agent|tree`).
* `redirect`: interrupt + marks non-started tasks `stale` and asks the lead for `plan.revise`; running tasks the new plan no longer contains are cancelled (cascade 3.9).
* `queue`: stored with `kind='queue'`, not delivered to agents; when the run reaches a terminal state the supervisor starts a **follow-up run** with the queued text(s) and the previous run's summary (same as `_close_run`'s late-message logic, `work_svc.py:840-851`).
* Approvals are inbox-adjacent: `POST /tool_calls/{id}/decision {approve|deny, note}` flips the tool call, wakes the parked agent. Mode semantics: **Ask** = every tool call with `effect != read` (and external reads such as browsing a new domain) parks; **Automatic** = classifier/policy approves within allowlists (workspace paths, domains, command prefixes), parks on the rest; **Full Workspace Access** = no parking inside the workspace sandbox, still parking for `external`/outside-workspace effects unless the profile explicitly allows. The mode is stored on the run and copied (narrow-only) to each agent; permission checks recompute from the person's current rights at each tool call like `AgentAuthz`.

### 3.11 Planner (run -> plan -> tasks)

Follow the film pipeline (`film_planner.create_production_plan`):
1. Build system prompt from the **capability registry** (available models with verified tool calling/structured output/context/vision/reasoning, tools allowed by profile+mode, budgets) - the "universal model discovery" feeds this.
2. Ask the planner model for a plan JSON (use `response_format` json schema where supported, `llamacpp` `body` currently has `response_format` only in the film direct path; confirm adapter support, UNVERIFIED for streamed adapter path).
3. `validate_plan`: DAG acyclic, keys unique, deps exist, every task has role/brief/success criteria, requested models exist and may be used by this person, tools subset, budget sums <= run budget, depth/agent count within limits. Error strings -> one repair turn -> `_heuristic_fallback_plan` equivalent = single-task plan "do the goal with the lead agent" (so the run never fails at planning).
4. Persist as `wk_plan_versions` v1, status `planned`; UI shows the DAG, lets the person edit (add/remove/reorder tasks, change model, budget, dependencies) -> `v+1`. `Start` (or auto in Automatic/Full) materializes `wk_tasks`. During execution the lead may `plan.revise` (diff applied to *pending* tasks only; running/finished tasks immutable, changes to those = cancel+replace).
5. For simple goals the planner may decide `strategy: "single_agent"` (no DAG), keeping latency low; the orchestrator is a superset of the current single agent.

### 3.12 Streaming many agents' events efficiently

Wire format: **one SSE stream per tab per run** `GET /api/work/runs/{id}/events?since=<id>` (`Last-Event-ID` honoured), HTTP/1.1-safe (1.6). Event envelope (JSON): `{id, run_id, agent_id, task_id, parent_agent_id, depth, type, ts, ...payload}`. Types: `run_status`, `plan_updated`, `task_status`, `agent_started|status|finished`, `step` (full assistant message once complete), `tool_call` (start with args summary), `tool_result` (summary + pointer), `approval_request`, `inbox_delivered`, `budget` (counters snapshot, throttled to 1/s), `notice`, plus ephemeral `delta`.

Producer path:
* **Durable events** (everything above except `delta`) are inserted in the *same transaction* as the state change that caused them (agent status, tool call result) - consistent ordering, no lost events on crash.
* **Deltas are ephemeral**: tokens/reasoning/tool stdout chunks go to an in-memory per-agent ring buffer and are fanned out to subscribers, coalesced to <= 8-10 frames/s per agent (Goose already buffers at ~100 ms / 2000 chars, `goose_svc.py:472-503`) and are **not stored**. The completed `step`/`tool_result` event carries the full text, so a reconnecting client repairs from the DB. This cuts event rows by ~1-2 orders of magnitude vs. Goose's persisted deltas (OBS: 711 rows for a trivial salted session).
* **Push wake-up instead of polling**: an in-process `EventHub` keyed by `run_id`: after a write transaction commits, the producer does `hub.publish(run_id, last_id)` (an `asyncio.Condition`/`Event` per run, set via `loop.call_soon_threadsafe` when the producer is a worker thread). Each SSE generator awaits the hub, then runs *one* `SELECT ... WHERE run_id=? AND id>? ORDER BY id LIMIT 500`, shared by all subscribers of that run via a small `(run_id, from_id)` cache for the batch (N tabs on one run = ~1 query per publish). Keep a 15 s ping and a 10 s safety poll in case a publish is missed. Idle cost goes from 4 queries/s/tab to ~0.
* **Per-agent detail on demand**: default stream = run-level + lifecycle + `step`/`tool_call` summaries for all agents (tree view). The agent drawer opens `?focus=<agent_id>` on the *same* stream (a `POST /runs/{id}/stream/focus` or a query param change that reconnects) to also receive `delta` frames for that agent and full tool output; unfocused agents' deltas are dropped server-side. Bandwidth then does not scale with agent count.
* Backpressure: per-connection bounded queue (e.g. 2000 frames); on overflow drop `delta`s first, then close with a `resync` event so the client refetches `transcript + since`. Large payloads (tool stdout, pages) never inline: `result_summary` + `GET /tool_calls/{id}/result`.
* Client: reuse `followEvents` (`web/src/lib/workmode/client.ts`) and the rAF batching (`store.svelte.ts:77-83`); fold events into a tree keyed by `agent_id` (store `Map<agent_id, AgentView>` and a flat `order[]`); render only visible/expanded agents' text; the DAG graph updates from `task_status`.
* Replay/audit: `GET /runs/{id}/transcript` returns steps+calls per agent (for first load and `resync`), matching `fromTranscript(items, last_seq)`.

### 3.13 SQLite contention analysis for this design

Existing mitigations to rely on (all in `db.py` / `deps.py`): process-wide write gate with connection-free queueing; `BEGIN IMMEDIATE` for writers; WAL + `synchronous=NORMAL` (commits do not fsync, so a small write costs well under a millisecond on the Spark NVMe, UNVERIFIED by measurement here); 30 s busy timeout; "commit before long work" discipline; `abegin_write` to keep the loop free; best-effort batching of low-value writes (`flush_seen`).

Estimated Work write rate with 8 busy agents (derived, not measured): per agent step ~ 1 journal tx (step+calls+usage+events) + 2 tool-call tx (start, finish) + a few events ~= 4-5 small writes; at one step per ~5-20 s per agent that is ~2-8 writes/s overall, plus 1 heartbeat/15 s. Pure throughput is not a problem for one SQLite writer.

Real risks and what to do:
1. **Long write transactions block everyone** (gate held up to the whole transaction). Rules: no IO or model/tool/ffprobe inside a write tx; read first in a `Session()`, then `write=True` only for the mutation; keep transactions < 20 ms. Add a lint/test helper that asserts `db.session(write=True)` duration in Work code (`time.monotonic()` around the gate) and logs > 250 ms (cheap observability; there is none today).
2. **Gate starvation by other subsystems**: `sweep_once` (`app.py:211`) holds one write tx over expired-conversation deletion and attachment/media cleanup; `film_engine.tick_once` holds one write tx across all films incl. ffprobe QC. A 5-minute sweep with many deletions would stall agent journal writes for its duration. Mitigate by chunking those (delete N rows per tx) - small, safe changes outside the new module; and by making the orchestrator's writes tolerant: a `LeaseLost`/`OperationalError("locked")` in a journal write retries 3x with 0.2/0.5/1 s (the `run_job` pattern) before failing the step as transient.
3. **Write amplification of events**: addressed by ephemeral deltas and by a **group-commit journal writer**: a single async task that drains an in-memory queue of "low-priority" writes (usage counters for non-critical stats, `budget` snapshots, heartbeat rows, event rows for `notice`) every 100 ms into one transaction. Critical writes (step+calls, tool results, status transitions) stay synchronous and fenced.
4. **Counters hot row**: `wk_runs` row updated by all agents; fine under the serialized gate (no lock contention, just ordering), but keep the row narrow (counters are scalar columns) so each UPDATE rewrites few bytes; avoid JSON read-modify-write.
5. **WAL growth and checkpoint stalls**: long-lived readers (an SSE generator that holds a read transaction open) pin the WAL; ensure every `_poll` uses a fresh short `Session()` and closes it (existing `_poll` does), and add `PRAGMA wal_autocheckpoint` default 1000 pages; no change needed unless WAL size is observed to grow (OBS staging WAL 156 KB, OK).
6. **Option for isolation** (recommendation R3, only if measurements justify): put `wk_steps`, `wk_tool_calls`, `wk_events`, `wk_inbox` in a **separate SQLite file** (`work.db`, own `Database` instance, own gate and WAL). Chat/auth writes then never queue behind Work traffic and vice versa; cost = no cross-file transactions (run/task/agent state stays in the main DB, journal in `work.db`; a crash between the two is repaired by reconcile since the journal is append-only and authoritative for steps), backup/export/retention code (`reset.py`, `tenant_ops_svc.py`, migrations) must learn the second file. Do NOT start here; start in the main DB with the rules above and add a gate-wait histogram to decide.
7. **Single-process assumption**: all of this relies on one process owning the gate. A second process would still be safe at the SQLite level (BEGIN IMMEDIATE + busy_timeout), but the in-process gate no longer serializes it, so busy errors reappear at 30 s timeouts under load; another reason to keep the worker count at one, or to move to Postgres (R6) before splitting processes.

### 3.14 API sketch (for the other investigation areas to align on)

```
POST   /api/work/runs                       {profile_id, project_id?, conversation_id?, goal, mode, budget?, strategy?, idempotency_key}  -> {run_id, status:'planning'|'planned'|'running'}
GET    /api/work/runs/{id}                  run + counters + plan version + task/agent tree (no transcripts)
GET    /api/work/runs/{id}/events?since=&focus=         SSE (see 3.12)
GET    /api/work/runs/{id}/transcript?agent_id=         steps + tool calls (paged)
POST   /api/work/runs/{id}/plan             {tasks:[...]} -> new plan version (user edit) ;  POST .../plan/approve
POST   /api/work/runs/{id}/messages         {text, kind:'message'|'interrupt'|'redirect'|'queue', agent_id?, client_msg_id}
POST   /api/work/runs/{id}/pause | resume | cancel      ;   POST /agents/{id}/cancel ; POST /tool_calls/{id}/decision
GET    /api/work/tool_calls/{id}/result
```
Auth: reuse `current` dependency + `mode_gate` of `routers/work.py:26`; ownership by `user_id`; org admin read for audit; every mutation audited with `audit.record` (as `work_svc` does).

---------------------------------------------------------------------------------------------------------------------------------------

## 4. Mapping onto existing code (migration path)

1. Keep **Work Mode backend (`agent_svc`/`work_svc`)** untouched for now; it is not used by the current web UI (OBS: no `work/sessions` reference in `web/src`; the web uses `/api/work/conversations/{cid}/*` Goose routes). It is still the tested durable loop (`backend/tests/test_work.py`), a source of reusable pieces: `fit_steps` digesting (`work_prompt.py`), `work_tools` quota/path/`scrub` helpers, `work_runtime` detached jobs, `work_engine` media tools with `request_key` dedupe, `work_skills`.
2. New module family implements the orchestrator; tools are *wrapped*, not rewritten: an adapter turns each `work_tool` (signature `fn(tc, w: Wk, a)`) into an orchestrator tool with an `effect` class and constructs `Wk` from `(agent, run, tool_call)` (the `Wk` dataclass, `work_tools.py:112-127`, already carries `run_id`, `step_n`, `job_id`, `resumed`).
3. Goose stays as the "Code" backend (ACP coding agent in container). Treat it as a *tool provider* for one agent role (`code_agent`): the orchestrator starts a Goose turn as a long tool call with `exec_handle = goose session/turn id`; cancellation = `Live.cancel`; after restart `GooseSession.current_turn_id` set -> `interrupted`, orchestrator decides replay by effect (`mutating no handle` -> tell the model). This gives Goose's coding strength without making it the orchestration layer.
4. `lifespan` additions (after `work_svc.startup`): `orch.recover_on_startup(st)`, `orch_task = create_task(orch.pump(st))`, `reaper_task`, and shutdown drain. Gate everything behind `cfg.background` like the others.
5. Settings: new `work.*` keys (limits above) in `settings_reg.py`, deployment scope, `edit_perm="admin.quotas.edit"`.
6. Tests (to be added later, none run by this investigation): fake adapter with scripted tool calls; kill-and-restart simulation by calling `recover_on_startup` against a DB with rows in each state (the film/jobs tests use the same approach: `test_engine_coordination.py` runs a real uvicorn in a thread for scheduler-sensitive paths).

---------------------------------------------------------------------------------------------------------------------------------------

## 5. Recommendations for the overhaul (ordered)

R1. **Build one new durable orchestrator (supervisor + per-agent runner + journal) in-process first**, with the lease/epoch/boot_id design so it can later move to a worker unit without a rewrite. Decide the separate-unit question after measuring how often deploy restarts hit running agents (Salted/Roasted restart on every release; each restart today kills Goose turns).
R2. **Use native streaming tool calls** (adapter already emits `tool_calls`; gated by `tool_roundtrip`), keep the JSON-action protocol only as a fallback for models without verified tool calling. This is the main lever to open Work to more than the ~3 `coding_agent_compatible` models: the orchestrator only needs `tool_roundtrip` (and for plan/structured steps `json`), not Goose compatibility.
R3. **Store durable state, stream ephemeral deltas** (3.12); one SSE per tab per run; push wake-up via `EventHub`; focus-based detail. Keep separate-DB-file isolation as a measured follow-up (3.13.6), not a day-one cost.
R4. **Non-blocking delegation**: `spawn_agent`/`wait_for` with `waiting_children` parking; retire the thread-blocking `delegate` tool for the new engine (keep it for old Work Mode).
R5. **Fence everything with `lease_epoch`; separate `crash_count` from `attempt`; batch heartbeats; dedicated tool executor.** These four fix real weaknesses found in the existing jobs/agent loop (1.4) before they are multiplied by N agents.
R6. **Tool effect classes + idempotency keys + reattach handles** as a required field of tool registration; reuse `work_runtime` detached-job protocol; extend it with process-group kill and a per-agent job namespace (so cancelling one agent does not `killall` the session). Apply the same rule to Aurora/Spark executors; GPU-heavy Spark tools must go through `spark-run`/Spark Control and treat "blocked" as terminal.
R7. **Budgets as atomic counters with reservations and wrap-up turns**; hierarchical carve-out; surface counters live in the UI.
R8. **Make model concurrency honest**: set backend `max_concurrency` from the router's per-model `parallel`, add a per-model cap in `Scheduler`, let the planner see capacity and use different/smaller models for leaf agents. Expect 1-2 concurrent LLM streams per large model on the Spark; the orchestrator's value is overlapping tool time and mixed models, not 8 simultaneous 27B generations.
R9. **Graceful drain on shutdown** and boot reconcile before pumps start; add a "service restarted, resuming" event so the UI shows state truthfully.
R10. **Small hardening PRs against existing code that the orchestrator will depend on** (can ship independently): `jobs_svc.claim` window starvation (query per kind or per capacity), `jobs.attempts` semantics, chunked `sweep_once`, no ffprobe inside `film_engine.tick_once` write tx, `Scheduler` per-model cap.
R11. **Plan UX**: reuse the film pattern literally (plan stored, editable, validated, started explicitly or automatically by mode), including idempotency key on creation.
R12. **Keep Postgres open**: `db.py` already branches on dialect; do not write SQLite-only SQL (use SQLAlchemy Core `update(...).returning(...)`; SQLite >= 3.35 supports RETURNING, UNVERIFIED which sqlite3 library version the Spark venv's Python links against) so a later move for multi-process workers is a config change.

---------------------------------------------------------------------------------------------------------------------------------------

## 6. Risks / traps

1. **Single-process assumptions are everywhere** (scheduler, `_running`, `_gate`, wake events). A second uvicorn worker or a separate worker unit sharing the same SQLite file breaks fairness/serialization silently. Mitigation: DB-level leases (done in design), keep one process until deliberately splitting.
2. **Restart kills in-flight model calls and Goose turns today; the new engine only resumes at step granularity.** A 20-minute generation (one model call) that is killed at minute 19 is repeated. Persist partial assistant text at coalesced intervals only if cost matters (optional `wk_partials`), llama.cpp prompt cache (`cache-ram=8192`) softens the repeat.
3. **`jobs.attempts` trap** (approvals/pauses count as attempts, 3 strikes then "server stopped repeatedly"): do not use `jobs` for orchestrator runs, or fix semantics first.
4. **`jobs_svc.claim` window of 25** can starve kinds behind a capped, better-priority kind (latent; embed backlog of 994 queued rows on staging is currently priority 300, below work 150).
5. **Thread-pool starvation**: default executor shared by `to_thread` for SSE polls, `_prepare_turn`, and *whole tool executions*. N parallel tools can freeze the UI streams. Use dedicated executors.
6. **Scheduler `user_limit=1` plus 500-deep queue** (`agent_svc.py:987`): all of one run's agent calls are serialized per user whenever anyone else waits; and a backend limit of 2 vs router `parallel=1` models can over-admit and the second request just waits inside llama.cpp. Align limits with `models.ini`.
7. **Model switching cost on the Spark router**: asking for a different model than the loaded ones may trigger a load (minutes, memory pressure on the unified 128 GB shared with the media engine; OBS 53 GB available at the time of check). Mixed-model parallelism needs the router's resident set (UNVERIFIED `--models-max`), and loads go through `llamacpp.ensure_loaded` inside the call, hidden from the scheduler. Per-model tickets and `lifecycle_svc.wait_for_chat_slot`-style gating are needed to avoid thrashing; never unload other people's/sessions' models to make room (Spark workload policy).
8. **Write-gate stalls from foreign long transactions** (`sweep_once`, `film_engine.tick_once` + ffprobe). They would show up as "agent journal write timed out", not as obvious errors. Add gate-wait metrics first.
9. **Replay hazards**: replaying a `mutating` tool without a handle can double-apply (append, git push, browser clicks). Effect classes must be mandatory and default to the safest (`external`/no-replay).
10. **Prompt injection through tool results** (web pages, PDFs) with many agents and autonomous modes: results must be framed as data (existing rule, `docs/ENTERPRISE.md` decision "Prompt injection"), authority is recomputed per call, and subagents only get narrowed tools. Mode `full` must still be bounded by the container/workspace boundary (`sandbox_svc`: `--network none`, read-only, userns).
11. **Event volume and browser limits**: persisted deltas (Goose style) will bloat `wk_events` with 8 agents; one SSE per agent exhausts the 6-connection HTTP/1.1 limit on the plain-HTTP LAN origin.
12. **Context-window blowup in the lead** from many children results: bounded summaries + `get_result` pull; digest older steps (`fit_steps` exists).
13. **Cost of the planner** for trivial requests: allow `strategy=single_agent` and skip the DAG.
14. **Cancellation completeness**: `op_killall` kills all non-init processes of a session container, `op_jobkill` kills one pid, not its process group (`work_runtime.py:561-569`); background grandchildren survive an agent cancel unless process-group kill is added. Remote executors (Aurora VMs: never touch `aurora-linux`/`aurora-windows`; Aurora root disk ~98% full per brief) need an equivalent handle+kill contract that is UNVERIFIED here (outside this area's code reading).
15. **Docs vs code drift**: `film_planner` docstring says 2 repair attempts, constant is 1 (`:30`); `docs/WORK_MODE.md` describes Work Mode that the current UI does not use. Treat code as the source of truth.
16. **Data-at-rest**: Goose events and agent steps are encrypted with the org key; the new tables must follow suit (journal `*_enc` columns) and retention (`work` session deletion cascades, `reset.py`, `tenant_ops_svc` purge) must be extended to `wk_*`, otherwise deleted conversations leave transcripts behind.

## 7. UNVERIFIED / not examined

* Whether llama-server aborts generation promptly when the client closes the stream through the router (needed for cheap interrupt/cancel); needs a live test (not done: no tests allowed).
* Router `--models-max` / how many models stay resident, per-model load time under pressure.
* SQLite library version (RETURNING support) in the Spark venv; SQLAlchemy pool defaults for this exact version.
* Real gate-wait/commit latencies on the Spark under load (no instrumentation exists).
* Postgres behaviour of the current schema/migrations.
* Aurora/Spark remote execution handle contract (belongs to the container-execution investigation).
* Goose internals beyond lifecycle (`goose_acp.py`, `goose_proxy.py` accounting of tokens) and `routers/work.py` tool endpoints other than events/cancel.
* Whether `agent_svc._call_model_once` records `UsageEvent`s (not seen in the function body; check `usage_svc` callers).
* All prod DB observations are row counts/schema only from staging/salted `semechka.db` opened read-only (`mode=ro`); no content read.
