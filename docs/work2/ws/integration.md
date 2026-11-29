# Workstream "integration-backend": the real modules wired together

Branch `feature/work-overhaul`. This workstream runs the REAL Work 0.22.0 modules against each other and fixes the seams
between them: the engine (supervisor, runner, policy, events, core tools, routes), the model registry and client (`modelcaps`,
`llm`) over a real `llamacpp` backend row, profiles, projects, conversations, context packs and memory, the research tools,
and `execution.WorkhostClient` with signed TLS. Only the two external services are doubles:

| External service | Double | Notes |
|---|---|---|
| The Spark's llama.cpp router | `backend/tests/fake_work2_router.py`, scripted mode (`SCRIPT["fn"]`) | Streams native tool calls, content, usage. `tests/work2_script.py` decides every agent turn from the request alone (the [[tag]] in the agent's task, the tools it already called, what they answered). `CFG["models_delay"]` slows `/v1/models` and `/props`. |
| The Aurora workhost | `backend/tests/fake_workhost.py` (`serve(tmp, caps=, program=, port=)`) | Real TLS with a throwaway CA, every HMAC signature checked by an independent implementation. Exec, files, sessions, search, fetch and browser. Commands run on the host's own clock, so they survive a Semechka restart. Per-route `delay` for slow-host tests. |
| The embedding service (write-lock test only) | `backend/tests/fake_embed.py` | `STATE["delay"]` added. |

The only injection is the workhost client: `st.__dict__["work2_exec"]` and `["work2_research"]` hold a real `WorkhostClient`
pointed at the fake host (`tests/work2_env.py::attach_workhost`). Nothing goes through settings or environment variables.

## Tests

| File | What it proves |
|---|---|
| `tests/test_work2_integration.py` | The scenarios below, end to end through the HTTP API. |
| `tests/test_work2_devserver.py` | `tests/work2_devserver.py` started as a separate process serves the scripted run through its real HTTP API (plan with 3 researchers, an Ask approval, sources, artifact, cited answer); it never prints the password; it stops on SIGTERM. |
| `tests/test_work2_execution.py` | Now uses the shared `fake_workhost.py` (the TLS fake was factored out of it). |

Scenarios in `test_work2_integration.py`:

- **a) Research run.** Profile, project, conversation; one message starts the run. The lead spawns two research subagents.
  Their `started_at`/`finished_at` windows overlap, and their model turns interleave. Each calls `web_search` and
  `fetch_url` on the fake host and records a verified finding. The lead lists the sources, compiles a cited report,
  publishes it (`publish_artifact(report_id=...)`), runs a terminal check once in the run's container session and answers.
  Every `[n]` in the answer resolves to a `wk_sources` row with URL, retrieval time and SHA-256. The artifact downloads
  with its bibliography. The run's container session is closed on the host afterwards. `GET /projects/{prj}/runs` lists the run.
- **b) Context.** A decision proposed in conversation 1 and accepted, a project note and the project brief reach
  conversation 2's context pack (`wp_pack_log`: `project_brief`, `decision`, `knowledge`, `profile_instructions`) and its
  system prompt. A second profile holds a memory and a note with the same keywords. None of its ids or text reaches any
  pack or prompt of the first profile.
- **c) Permissions.**
  - Ask mode: a command waits for approval and nothing starts on the host until approved. Approve runs it once on the host;
    deny refuses it, and the person's note reaches the agent.
  - A subagent that asks for Full runs in Ask: its command waits for approval as well.
  - Full mode still cannot reach the host. `cat /etc/shadow`, the cloud metadata address and the podman socket are denied
    with nothing started on the host. `/etc/cron.d/x` and `../../etc/passwd` are refused by `norm_path`. Only the
    in-workspace `ok.txt` is written.
- **d) Workspace.** The agent's files are listed through `/workspace/tree` (depth, sub-path, sizes) and read through
  `/workspace/file`. Missing files and folders answer 404, and `..` answers 422. An upload by the person lands in the same
  workspace. An artifact made from a workspace file downloads with the same bytes. The person's terminal (`/workspace/exec`
  + `/exec/{id}/stream`) streams the output and ends with `exit`. Attachments reach the agent.
- **e) Durability.**
  - Crash mid-command: the supervisor dies without its drain write, a fresh one starts on the same database, re-attaches
    by exec handle, and the command is started exactly once. Then the next step runs, and a `service_restarted` notice is sent.
  - Graceful restart mid-command: no host job is killed and the command is started once.
  - Cancel: the run, its lead and a browsing subagent are cancelled. Every command is cancelled on the host. Both of the
    run's host sessions (work container and browser) are closed. `browser_update` names the browser session.
- **f) No client needed.** The run is followed over a real uvicorn server for a few events, then the tab closes; the run
  still finishes. Resume with `Last-Event-ID` returns exactly the rest, and `?since=` returns a tail: nothing lost, nothing
  twice, ids increase.
- **Owner scoping** of `GET /projects/{prj}/runs`: that project's runs only; 401 without a session; 404 for another
  person and for an unknown project.
- **Write lock (risk i)**, three tests:
  - **Dynamic.** A probe writer takes the process-wide write gate every 25 ms during a full research run. During the run,
    every external call takes 1.5 s: router `/v1/models` and `/props`, model replies, workhost capacity, workspace, file,
    session, exec, search and fetch, and the embedding service. The person's upload, tree, terminal and `/status` calls run
    under the same delays. The worst probe wait must stay under 1 s.
  - **Control.** With the residency guard switched off, choosing a model inside a write transaction stalls the probe for
    the full 1.5 s, so the probe does detect the fault.
  - **Static (AST).** In `semechka/work/**` and `routers/work_v2*.py`, no coroutine awaits inside a
    `session(write=True)` / `writer()` block, and no route awaits anything after `await abegin_write(ctx)`.

Run them on Aurora (never on the workstation), from `backend/`:

```
PATH=$HOME/ffstatic:$PATH PYTHONPATH=. ~/work/semechka-h3refs/.venv/bin/python -m pytest -q -p no:cacheprovider \
    tests/test_work2_integration.py tests/test_work2_devserver.py
```

## Seam bugs found and fixed (in the owning modules)

Write lock (nothing may wait on the network while every other writer of the process waits):

- `modelcaps.residency()` called the router (`/v1/models`, `/props`) inside the write transactions that choose a model:
  run creation, materialising plan tasks in the tick, `spawn_agent`, fallback and follow-up runs. Now
  `journal.in_write_tx(s)` makes it return the cached state (or "not checked yet": models count as unloaded). The cache is
  warmed outside any transaction: `engine.warm_models()` before the tick, `spawn_agent` and fallback, and
  `refresh_residency(max_age=)` before `POST /messages`. `refresh_residency` now reads the database on a worker thread.
- The runner built the context pack inside its write transaction, and `Builder.build` embedded the query (an HTTP call to
  the embedding service) there. Now `Builder.prefetch()` embeds first, with no transaction open, and `build(prefetched=)`
  only reads. `knowledge.search()` never embeds inside a write transaction; it falls back to keyword search and says so.
  The `search_knowledge` tool does the same.
- `POST /profiles|projects/{id}/knowledge` and `/knowledge/{sid}/reindex` ran the embedding health check on the event loop:
  now `embed_config_fresh()` on a worker thread with its own short read session.

Workhost client vs the ExecBackend protocol:

- Every host 404 was raised as `ExecRefused` (an `ExecUnavailable`) only. Routes and tools catch `FileNotFoundError` /
  `LookupError`, so missing files became 503 and a gone container session was never reopened. Now the client raises
  `HostNotFound` (also a `LookupError`), `FileMissing` (also a `FileNotFoundError`) and `SessionGone` (404, or 409 on a
  closed session). `exec_status` on an unknown command returns state `lost`. `open_session` and `write_file` create a
  missing workspace and retry once.
- `read_file` asked the host for `max_bytes` above the host's 64 MiB `file_max_bytes`, which the host refuses with 400. Every
  workspace download used `upload_max_mb + 1`, so it failed whenever that limit was set above 64 MB. The request is now
  clamped, and a clamped file is refused as `too_large` rather than returned short.
- `routers/work_v2._host()`, `ws_exec` and `tools/core.run_exec` caught `ExecUnavailable` before `LookupError`, so a
  `SessionGone` (both) was a 503 or a hard failure instead of one fresh session. Host 4xx refusals keep their status; auth
  problems stay 503.
- `GET /exec/{id}/stream` used character counts as SSE ids. With non-ASCII output, `Last-Event-ID` resumed at the wrong
  byte. It now uses the host's byte offsets (`exec_events`).
- `deps2.exec_backend()` / `research_client()` raised when the host was not configured, which broke `/status` and the tick.
  They now return None (the tools are not offered and `/status` says why), and `exec_status` is mapped to the PLAN shape
  `{backend, ready, detail}`.
- The supervisor never asked the host what it offers (`capacity()`), so browser, search and fetch stayed unknown and the
  research tools were not offered. It now asks at most once a minute, outside any transaction.

Engine, research and memory:

- `publish_artifact` could not publish what `compile_report` compiled: the report's id led nowhere. It now takes
  `report_id`, and the `compile_report` result tells the model how to call it.
- The memory proposer was called without the agents' model client, and with no model when the profile names no helper. It
  now gets the client, and falls back to the lead's model.
- `web_search` printed the workhost's `engines_failed` entries (`{engine, reason}`) as dict reprs. It now prints names.

Event and record shapes (PLAN 5.1 and the web client):

- `GET /projects/{prj}/runs` (new): `{"runs": [...]}`, newest activity first, `active=1` and `limit` as on `/runs`.
- Messages carry `content` (the PLAN and web name) as well as `text`, and `conversation_id`. The `message` event carries
  `content` too.
- `tool_call` events carry the main fields flat (`tool_call_id, tool, args, effect, risk, status, summary`) besides `call`.
- `tool_result` events carry `exit_code` and `error`.
- Live `stdout` deltas carry `tool_call_id`, so a client appends them to the right call.
- `browser_update` lost the browser session id: its payload key `id` was overwritten by the event's own id
  (`events._row`). It now sends `browser_id`, `session: {id, agent_id, url, title, updated_at}`, `action` (without typed
  text) and `screenshot`. The event is also sent after the screenshot is stored.
- The `follow_up` notice's `run_id` (the new run) overwrote the event's own `run_id`. It is now `next_run_id`.
- `approval_resolved` carries `decided_by` and `note`; `inbox_delivered` carries `client_msg_id`.
- Runs, agents and the `budget` event carry the counters under their column names (`used_tokens_in`, `used_tokens_out`,
  `used_tool_calls`, `used_model_calls`, `used_wall_ms`, `used_agents`, `step_n`), as well as the nested `counters` / `used`.
- `GET /projects/{prj}/sources` carries each source's citation number `n` and `agent_id`.
- Attachments (`{workspace_path | source_id | artifact_id, title}`) were stored but never reached the agent. They are now
  cleaned (known keys only; a `/work/` prefix is dropped) and listed in the run goal or inbox text; the stored message
  keeps the person's text.

Test doubles: the scripted fake router now gives every tool call a unique id (it reused `call_0` on every turn).

## Web client vs backend: remaining differences (for the web workstream; web/ was not edited)

Checked against `web/src/lib/work2/{client,types,fold,sse,frames}.ts` and the open questions in `web.md`. Answers first:

- Event payloads are flat. `toEvent` needs no `payload` unwrapping, but it does no harm.
- Deltas carry no `offset`. They are ephemeral and are sent only to streams that focus the agent
  (`?focus=<agent id>`). The next `step` / `tool_result` replaces them, so the fold is already correct.
- Exec frames are `event: stdout {text}` and one final `event: exit {state, exit_code, seconds}` (`state: lost` when the
  host lost it). `readExecFrame` handles both.
- Attachments are accepted as sent and now reach the agent (see above).
- Project archive is `PATCH /projects/{prj} {status: 'archived'}`. Conversation archive is `PATCH {archived: true}`.
- A finished run's stream ends with `: end`. A queued message gets its own run when the current one ends; the old run's
  stream carries a `notice` with `kind: follow_up` and `next_run_id`, so the client can switch at once instead of polling.

Differences the web should change:

1. `browserSessions()` reads `items(..., 'sessions')`; the server returns a bare list, which `items` accepts. Rows also have
   `state` (`open` / `closed` / `lost`). The fold's `browser_update` should read `ev.browser_id` or `ev.session.id`. It
   already does, but `ev.id` is the event id and must never be used as the session id.
2. `budget` events: the run's totals are under `ev.run` (`tokens`, `tool_calls`, `agents`, `budget`). The flat counters are
   the agent's. The fold assigns the flat ones to the agent, which is right, but never updates the run counters from
   events (they come from `seed` only).
3. Workspace files are always served as `application/octet-stream` with `Content-Disposition: attachment`. This is
   deliberate: agent-written HTML or SVG must never render on the Semechka origin. Consequences:
   - `FileViewer`'s PDF `<iframe src={wsFileUrl}>` downloads instead of showing the PDF;
   - `<img src={wsFileUrl}>` relies on image sniffing (unverified in a browser);
   - `wsFileUrl(..., download)` passes `download=1`, which the server ignores.

   Use `fetch` and a typed `Blob` URL for previews.
4. Artifacts: `/artifacts/{aid}/content` is always an attachment under `CSP: sandbox`, so `ArtifactsPanel`'s `<img>` and
   PDF `<iframe>` on the content URL should use `/artifacts/{aid}/preview`. Raster images, SVG, text and HTML have a
   preview; PDF has none (415). Interactive HTML needs `/preview?interactive=1` and `kind == 'html'`. `artifactPreviewUrl()`
   never adds it, and `ArtifactRec.interactive` is not sent (derive it from `kind`).
5. `RunRec.pending_approvals` is a count and `approvals` the waiting calls (`call_out` records:
   `id, tool, args, effect, risk, approval_reason, agent_id`). `ApprovalView.reason` should read `approval_reason` when it
   seeds from `GET /runs/{rid}`.
6. `Status.exec` also carries `configured`, `reachable`, `capabilities`, `capacity` and `problems`. `Status` also has
   `models_ready`, `orchestrator` and `tools_unavailable` (engine additions).
7. Terminal history: there is still no endpoint that lists a person's own past workspace commands (unchanged from `web.md`).

## The real-backend dev server (for the web end-to-end tests)

`backend/tests/work2_devserver.py` (test code, not packaged). It runs the real Semechka app under uvicorn, with lifespan on,
so the Work supervisor and every real module run. It uses a fresh data directory and the port from argv. The fake router and
fake workhost run in the same process, and the workhost client is injected through `st.__dict__`.

Start it on Aurora, from `backend/`:

```
PATH=$HOME/ffstatic:$PATH PYTHONPATH=. ~/work/semechka-h3refs/.venv/bin/python -m tests.work2_devserver \
    --port 8931 --data /mnt/storage/semechka-work-dev/<you>/devdata [--web-dir ../web/build] [--speed 1.0]
```

- It prints `PORT <n>`, then `CREDENTIALS <path>`, once it is listening. `<path>` is `<data>/devserver-credentials.json`,
  mode 0600: `url, email, password, profile_id, project_id, router_url, workhost_url, data_dir`. The password is never
  printed. Read it from the file in the test (for example Playwright `globalSetup`).
- Use a fresh `--data` directory for every start (the seed creates the owner).
- SIGINT or SIGTERM stops it gracefully: the supervisor drains, and container jobs on the fake host keep running.
- `--speed` scales the scripted model's and the host's latency (0 = as fast as possible, 1 = the default pace).
- The seed: an owner (platform owner, holds `mode.work`) and its organisation. Work is on (`modes.work.enabled`,
  `work2.enabled`, `work2.max_mode = full`). There is one `llamacpp` backend on the fake router with two work-ready models
  (`qwen3.6-35b-a3b`, `qwen3-4b-instruct-2507`), a profile "Market research" in Ask mode and a project "Heat pumps".
- The scripted run: any message without a `[[tag]]`.
  1. The lead writes a plan of three research tasks (`plan_revise`); the supervisor starts them as three subagents at once.
  2. Each subagent searches (`web_search`), reads one page (`fetch_url`, a numbered source) and records a verified finding.
  3. The lead waits for them (`wait_for`), lists the sources, compiles a cited report and publishes it as an artifact.
  4. The lead runs a terminal check (`run_command`), which waits for approval in Ask mode.
  5. After approval, the lead answers with `[1] [2] [3]` citations.

  `[[research]]` runs the variant where the lead starts two subagents with `spawn_agent` instead.

## Evidence (Aurora, 2026-11-30, tree at the commits of this workstream)

- `tests/test_work2_integration.py` + `tests/test_work2_devserver.py`: 14 passed. With all `tests/test_work2_*.py` and
  `tests/test_security_hardening.py`: 262 passed, 1 failed. The failure is baseline #8
  (`GET /api/media/assets/{aid}/download` answers 422); the new route passes the anonymous-caller enumeration.
- Full backend suite (`tests/ --ignore=tests/test_phase2_and_mcp.py`): 10 failed, 1721 passed, 11 skipped, in 53 min.
  - Nine failures are the same as the merged-HEAD run before this workstream (9 failed, 1708 passed): baseline #1-4 and
    #6-10 of investigation 08 section 4.1.
  - The tenth, `test_work_goose.py::test_gateway_pins_model_hides_key_and_streams`, is `OSError: AF_UNIX path too long`,
    caused by this run's long `TMPDIR`. `tests/test_work_goose.py` passes 16/16 with a short `TMPDIR`.
- Wheel: `python -m build --wheel` after `npm run build` and copying `web/build` to `backend/semechka/web`. Result:
  `semechka-0.21.0-py3-none-any.whl`, 2.2 MB, with 261 `semechka/web/` entries, `imajutsu_routing.json` and
  `theme/tokens.json`; the version is not bumped yet.
- Clean Python 3.12.15 venv on Aurora (a standalone CPython copied to `/mnt/storage/semechka-work-dev/intbackend-py312`),
  `pip install` of that wheel, which resolves its declared dependencies from PyPI. Every `semechka.work.*` module,
  `semechka.app` and both `work_v2` routers import. `/api/work/v2/projects/x/runs`, `/runs/x/events` and `/status` answer
  401 without a session, and an unknown `/api/work/v2/...` path answers 404.
- Python 3.12 byte-compile of all 190 files under `backend/semechka` plus the new test files: 0 failures.

## Not verified here

- The web UI against this dev server (the web workstream's Playwright suite still runs against its mock). The dev server is
  verified only through its HTTP API (`test_work2_devserver.py`).
- A real llama.cpp router, a real workhost, a real embedding model: only their doubles. The doubles follow the measured
  shapes in `models.md`, `workhost/API.md` and `knowledge.md`.
- Whether `<img>` renders a workspace image served as `application/octet-stream` (item 3 above).
- That clean venv resolved FastAPI 0.165.0, newer than the 0.163.1 the tests run with. In 0.165.0, `app.routes` holds
  `_IncludedRouter` objects instead of flat routes. The routes work, but code that lists paths from `app.routes`, such as
  `test_security_hardening`'s route enumeration, would see none there. Deploys use `pip --no-deps` and keep the Spark
  venv's versions.
