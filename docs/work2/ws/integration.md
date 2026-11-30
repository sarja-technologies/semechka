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

## Web client vs backend: differences (all resolved on `work2/webint`)

The web workstream's first client was written against its own mock. Answers to its open questions:

- Event payloads are flat. `toEvent` needs no `payload` unwrapping, but it does no harm.
- Deltas carry no `offset`. They are ephemeral and are sent only to streams that focus the agent
  (`?focus=<agent id>`). The next `step` / `tool_result` replaces them, so the fold is already correct.
- Exec frames are `event: stdout {text}` and one final `event: exit {state, exit_code, seconds}` (`state: lost` when the
  host lost it). `readExecFrame` handles both.
- Attachments are accepted as sent and now reach the agent (see above).
- Project archive is `PATCH /projects/{prj} {status: 'archived'}`. Conversation archive is `PATCH {archived: true}`.
- A finished run's stream ends with `: end`. A queued message gets its own run when the current one ends; the old run's
  stream carries a `notice` with `kind: follow_up` and `next_run_id`, so the client can switch at once instead of polling.

The differences this section used to list, and the ones the real backend showed once the browser suite ran against it
(workstream integration-web, branch `work2/webint`). Each is fixed in the web unless it says otherwise.

| # | The real backend | Fix |
|---|---|---|
| 1 | Browser sessions are a bare list with `state`; `ev.id` is the event id. | `BrowserPanel` reads the list and `state`; the fold takes the session from `session.id` / `browser_id` / `session_id`, never `ev.id`. |
| 2 | `budget`: run totals under `ev.run`, flat counters are the agent's. While several agents work, `run.tokens` jumps (27, 8246, 4204, ... then the true total); see the open engine bugs. | The fold keeps the agents' own counters and shows the run total as their sum (never lowered); `run.budget` is still taken from the event. Test: `fold.test.ts` "the run total is the sum of the agents". |
| 3 | Workspace files are `application/octet-stream` attachments; `download=1` is ignored. | Previews are fetched and shown from a typed `Blob` URL (`client.ts`); the download link is the plain file URL. |
| 4 | Artifact content is an attachment under `CSP: sandbox`; `/preview` serves raster, SVG, text and HTML; PDF answers 415; interactive HTML only for `kind == 'html'`. | `ArtifactsPanel` previews through `/preview` in a `sandbox=""` iframe or `<img>`; no preview means a download only. The interactive mode is not offered. |
| 5 | `GET /runs/{rid}`: `pending_approvals` is a count, `approvals` the waiting calls with `approval_reason`. | The fold seeds approvals from `approvals` and reads `approval_reason`; a replayed request does not duplicate the card. |
| 6 | `Status` has `exec.{configured, reachable, capabilities, capacity, problems}`, `models_ready`, `orchestrator`, `tools_unavailable`. | Typed in `types.ts`. |
| 7 | No endpoint lists a person's past workspace commands. | Unchanged: the Terminal shows the agents' commands (from the run) and this page's own; it says so. |
| 8 | `step` carries `has_reasoning`, not the text; the text is in the agent transcript. | `StepReasoning.svelte`: a small "Reasoning" disclosure that loads the transcript on first open. The live step streams it from `delta` frames. |
| 9 | `tool_call` has no title; `tool_result` has a `summary`. | `format.ts` `toolTitle()` names each call from its tool and arguments ("Searched the web for ..."); the row shows the summary. |
| 10 | `GET /profiles` (the list) leaves out `model_prefs`, so the composer showed "Server default model" and no tool-calling notes. | Backend: `work_v2_profiles.list_profiles` adds `model_prefs` to each row. |
| 11 | A queued message is filed under the current run (`notice kind=message_received, delivery=queue`); a stopped run says `queue_dropped`. | The conversation keeps the queued message under its run: "Queued: starts when the current run ends", or after a stop "Not started: the run it was queued behind was stopped". |
| 12 | A finished run's event replay starts with its old `run_status: running`. | The fold ignores a status older than the snapshot's `last_event_id` once the run is final. Before, a finished run looked running for a moment and re-opened the panel the person had closed. |
| 13 | `GET /status` answered 403 while Work was switched off, for every person who holds `mode.work`. The app asks it on every page load, so every page logged a failed request (main e2e `admin.spec.ts:24` failed on it). | Backend: `/status` runs the gate itself and answers `{enabled: false, code, message}` when Work is switched off; without `mode.work` it is still 403. `gate.svelte.ts` shows that message. Test: `tests/test_work2_status_gate.py`. |
| 14 | The profile form compared bound values that Svelte writes back (`false`, `undefined`, `''`), so "Save changes" showed on load. | The page compares a normalised snapshot. |

## Backend fixes made while integrating the web

- **Write-gate deadlock (shared code, `film_engine.py`, `media_queue.py`).** `film_engine.tick_once` (every 2.5 s) and
  `media_queue.dispatch_once` (every ~3 s) opened a write session on the event loop thread even with nothing to do. A
  request's `get_db` write session takes the gate in a worker thread, but its teardown needs the event loop. When a pump
  waited on the gate on the loop, the request could not finish: the server froze for 30 s and the pumps logged
  "database is locked (write queue timed out)". A lock-tracing wrapper showed the gate holder was a request's `get_db`
  session while the loop thread was blocked at `film_engine.py` `tick_once`. Both pumps now read first and only take the
  gate when there is work. The pattern is unchanged when films are active or media jobs are queued (see Not verified).
  Before: 30 to 60 s stalls and failed fixtures in the Work browser suite; in the 0.21.0 logs, 5 pump failures and 10
  "write queue timed out" in the main suite and 6 and 12 in the media suite. After: none in six main-suite, four Work-suite
  and three media-suite runs. One more media run, made while the main suite ran on the same machine, had 8, all in media
  uploads (`media_lib.ingest` waiting for the gate); the pumps had none.
- **A read-then-write transaction in shared code (`routers/misc.save_image_asset`).** The image upload (branding logo,
  model icons) read in a deferred transaction, awaited the file, then wrote its audit entry. SQLite fails such a write at
  once with "database is locked" (the busy timeout does not apply) when another connection committed in between. It failed
  `admin.spec.ts:215` once in the main e2e suite, and then `smoke.spec.ts:4`, which saw the brand name that test never
  reverted. The upload now takes the write lock after the file is read, on a worker thread (`deps.abegin_write`).
  The same pattern in `backends_svc.sync_models` failed the first-run wizard's `/api/setup/complete` once (see Evidence).
  Taking the lock there too moved the failure to the caller's next read-then-write (the audit entry after
  `POST /api/admin/backends/{id}/sync`, `outage.spec.ts`), so that change was reverted: the callers need the same treatment,
  which is a change to setup and admin code beyond this workstream. It is left as it is at 0.21.0.
- **Dev server for the browser suite.** `tests/work2_devserver.py --script web` runs `tests/work2_webscript.py`: the
  scripted run above, written so every screen has real content (a run in Ask mode with two approvals, files, a terminal
  command, a browser session, a chart and a report artifact). `--speed` scales it.
  `fake_work2_router.py` streams reasoning, a sentence before tool calls, and words at `word_delay`. `fake_workhost.py`
  keeps real modification times (it used to say 1970).

## Open engine bugs (for the engine owner; engine files were not edited here)

1. **Fixed in 0.22.3.** (A stop that came while an agent saved that it waits for helpers, or retries, was overwritten; the next
   tick queued the agent and nothing ended it.) **Stop right after Resume leaves the run stuck.** `POST /runs/{rid}/cancel` within about 100 ms of `/resume` leaves the
   lead `queued` and the run `cancelling` for good. Reproduced over HTTP: a message, queue another, pause, wait for
   paused, resume, cancel 0.1 s later. The browser test now stops at once.
2. **`budget.run.tokens` jumps while agents run in parallel** (`runner.py` around line 818 reads in-memory run counters).
   The finished record is right: it equals the sum of the agents. The web shows the sum, so the screen is right either way.
3. **The compiled report's "Sources" section renders as one paragraph** (`tools/research.py` `compile_report`: the
   bibliography lines are joined with a single newline and have no list marker, so Markdown runs them together; visible in
   `docs/work2/screenshots/integration/artifact-report-*.png`). Joining with a blank line, or `- [n] ...`, fixes it.

## The real-backend dev server (for the web end-to-end tests)

`backend/tests/work2_devserver.py` (test code, not packaged). It runs the real Semechka app under uvicorn, with lifespan on,
so the Work supervisor and every real module run. It uses a fresh data directory and the port from argv. The fake router and
fake workhost run in the same process, and the workhost client is injected through `st.__dict__`.

Start it on Aurora, from `backend/`:

```
PATH=$HOME/ffstatic:$PATH PYTHONPATH=. ~/work/semechka-h3refs/.venv/bin/python -m tests.work2_devserver \
    --port 8931 --data /mnt/storage/semechka-work-dev/<you>/devdata [--web-dir ../web/build] [--speed 1.0] [--script research|web]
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

  `--script web` runs `tests/work2_webscript.py` instead (the browser suite's run; see "Backend fixes made while integrating
  the web").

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

## Evidence: the web against the real backend (workstream integration-web, Aurora, 2026-11-30)

Branch `work2/webint` (from `feature/work-overhaul` at 5b250b2). The 0.21.0 baseline is commit 09913e1, run in its own
directory on the same machine.

| Check | `work2/webint` | 0.21.0 |
|---|---|---|
| `svelte-check` | 0 errors, 0 warnings | |
| `npm test` (unit) | 141/141 | |
| `vite build` | OK | |
| `scripts/design-lint.sh` | rc 1, the same findings as 0.21.0 | rc 1 |
| Work browser suite, real backend (`playwright.work2-real.config.ts`, 22 tests) | 22/22 (7.5 min); no "write queue timed out" | (it ran against a mock) |
| Backend: `test_work2_status_gate`, `test_work2_engine`, `test_work2_devserver`, `test_work2_integration`, `test_film_orchestrator`, `test_video_queue` | 51 passed, 1 failed: baseline #1 (`test_vertical_slice_30s_film...`, ffmpeg "before EOF"; fails the same on 0.21.0) | |
| Backend: `test_work2_status_gate`, `test_security_hardening`, `test_settings_audit_ops`, `test_lifecycle`, `test_media_profiles`, `test_restart_sessions`, `test_media_chat` | 73 passed, 1 failed: baseline #8 (`/api/media/assets/{aid}/download` answers 422); the new `/status` route passes the anonymous-caller enumeration | |
| Main e2e (`playwright.config.ts`, 81 tests) | 81/81 on the final tree, run alone. Earlier runs had one intermittent failure each (see below) | 58 passed, 2 failed (`admin.spec.ts:95`, `auth.spec.ts:9`), 21 did not run |
| Media e2e (`playwright.media.config.ts`, 199 tests) | 120 passed, 8 failed, 4 skipped, 67 did not run. All 8 fail the same at 0.21.0; `admin-explorer.spec.ts:185`, failing at 0.21.0, passes | 117 passed, 9 failed, 73 did not run |

Chat regressions the overhaul caused, and what was done:

- `admin.spec.ts:24` ("every administration page loads ... no errors"): every page logged the 403 of `GET /api/work/v2/status`.
  Fixed in the backend (difference 13 above).
- `e2e_media/unified.spec.ts` tests 1, 3, 4 and 9 and `e2e_media/web.spec.ts` tests 3, 4, 14 and 15 drove the Chat | Work
  switch that 0.22.0 removed (commit 844b7c4; `WorkPane` is no longer mounted). Tests 1, 4 and 9 and web 3 now check that
  Chat has no such switch and keep the rest of their checks. Web 4 now opens `/work` and expects the server's reason and the
  way back to Chat. Unified 3 and web 14 and 15 are skipped with a note, as the web workstream did for web 11: they test
  Work inside Chat. `e2e_media/staging/unified.spec.ts` test 1 is updated the same way (staging only; not run here).
- Intermittent main-suite failures, one per run, none of them in Work code:
  - `admin.spec.ts:215`, then `smoke.spec.ts:4`: "database is locked" in the logo upload. Fixed (see "Backend fixes").
  - The first-run setup (`/api/setup/complete`, unchanged since 0.21.0) failed twice in about twelve setups: once "database
    is locked" in `sync_models` (`wizard.spec.ts`), once a 500 in the suite's global setup after the models were synced
    (nothing logged). Not fixed (see "Backend fixes").
  - `wizard.spec.ts` once more and `outage.spec.ts` once, in runs made while another suite ran on the machine, or with the
    `sync_models` change that was reverted.
- Tests that fail at 0.21.0 too, and fail the same: `media.spec.ts:33`, `chat-attachments.spec.ts:65`, `h3-refs.spec.ts:65`,
  `resolution-screens.spec.ts:32`, `unified.spec.ts` "a picture and a video are made from the same composer",
  `video-settings.spec.ts:28`, `web.spec.ts` 7 "Videos: the length is seconds only" and 8 "Experiments lists every advanced
  tool" (checked on the 0.21.0 tree), `zz-oj-studio.spec.ts:165`. The suites run their files in serial mode, so a failure
  hides the tests after it. The two changed files were also run without their 0.21.0 failures: unified 1 and
  4 to 10 and web 1 to 6 and 10 pass; web 9 ("the four places sit in a bar", which expects four links where web 1 expects
  two) and web 12 ("REA ... pan left") fail, and fail the same on the 0.21.0 tree; web 13 runs after 12 and was not reached.

What the Work browser suite does in the real app (`web/e2e_work2/`):

- `run.spec.ts`: Ask mode, model chip and tool-calling notes; streaming text and expandable reasoning; four agents in the
  tree, one focused; approve a file write, deny a command with a note (the lead says it leaves the chart out); the answer's
  table, "Worked for", the activity with each decision; a citation opens Sources on that source; artifacts. Steering:
  Send now, Queue, Pause, Resume, Stop (the queued message says it was not started). Interrupt, redirect and queue, then
  the queued message starts as the next run. Reload in the middle of a run continues it without repeating anything.
  A conversation outside a project. Keyboard (Esc, Shift+Enter). Full mode capped by the profile. Model capabilities.
- `panel.spec.ts`: open, close and resize, remembered across reloads; agents with results and reasoning; files (CSV table,
  Markdown, HTML source and sandboxed preview, upload, download, delete); terminal (the lead's command and its output, `ls`
  and an unknown command streamed from the host with their exit codes); the browser session with its screenshot and
  actions; artifacts (sandboxed chart, rendered report, download); sources and findings; the empty Browser tab under More.
- `settings.spec.ts`: profile form saved and kept, a knowledge note indexed, memory accept, edit and delete (checked on the
  server); project brief, mode, decisions, findings, history, knowledge, artifacts, archive; sidebar profile switch, new
  project, rename and delete a conversation.
- `shell.spec.ts`: the Work tab, no Chat | Work switch, the old `?mode=work` link, the first profile, phone sheets, a
  missing conversation.
- `shots.spec.ts`: the screenshots below, each checked for sideways overflow, and no console or page errors.

Screenshots, `docs/work2/screenshots/integration/`, each at `1440` and `390`, `light` and `dark` (52 files), looked at one
by one: `first-profile`, `empty` (a new conversation in a project), `run-agents` (a live run, four agents, panel open),
`approval`, `report-sources` (the finished report, a citation opened in Sources), `terminal`, `files`, `artifact` (the
sandboxed chart), `artifact-report`, `browser`, `profile`, `project`; phone only: `report`, `sidebar-sheet`. Fixed after
looking at them: the phone composer chips were cut to "Heat pumps ..." (they wrap now and show the whole value), files said
"Changed Jan 1, 1970" (fake host), the live token count was wrong (difference 2), the terminal placeholder, the phone
sidebar's search text sat above its icon.

AntiSlop audit (`antislop-audit.mjs web/src --url` on `/work`, a finished conversation, a project and a profile, rendered at
1440 and 390, signed in, against the real dev server):

- 1 FAIL, AS008 `src/app.html:7` "`/favicon.svg` does not exist": the file is `web/static/favicon.svg`, served at
  `/favicon.svg` (200, `image/svg+xml`); the scanner looks under `src/`. Not Work code.
- In Work code, REVIEW AS033 only (a button without a click handler). Statically, the scanner does not read Svelte 5's
  `onclick=` attribute; rendered, Svelte 5 attaches click listeners at the root, so CDP finds none on the button. Every one of
  these controls is clicked by the suites above. No overflow, focus, colour, eyebrow or status findings on the Work pages.
- The other REVIEW findings are in admin, editor and media code, outside Work.

## Not verified here

- A real llama.cpp router, a real workhost, a real embedding model: only their doubles. The doubles follow the measured
  shapes in `models.md`, `workhost/API.md` and `knowledge.md`.
- In the browser: a workspace image or PDF previewed from a `Blob` URL, and an artifact PDF's "no preview" state (the scripted
  run makes no such files). Interactive HTML previews are not offered.
- Terminal history after a reload: there is no endpoint for a person's own past commands.
- The two open engine bugs above (left to the engine owner).
- The write-gate fix covers idle pumps only. With active films or queued media jobs, a pump still takes the gate on the event
  loop.
- `e2e_media/staging/unified.spec.ts` (staging only).
- `backends_svc.sync_models` and its callers' audit entries still read, then write, in deferred transactions: an
  intermittent "database is locked" in the first-run wizard or a backend sync remains possible, as at 0.21.0.
- That clean venv resolved FastAPI 0.165.0, newer than the 0.163.1 the tests run with. In 0.165.0, `app.routes` holds
  `_IncludedRouter` objects instead of flat routes. The routes work, but code that lists paths from `app.routes`, such as
  `test_security_hardening`'s route enumeration, would see none there. Deploys use `pip --no-deps` and keep the Spark
  venv's versions.
