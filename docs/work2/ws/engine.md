# Workstream "engine": orchestrator, policy, events, core tools, `/api/work/v2`

Branch `work2/engine` (cut from `feature/work-overhaul`). Durable multi-agent orchestrator for Semechka Work 0.22.0
(PLAN.md sections 4.2, 5.1, 7; investigation 04 section 3).

## What was built

- **Durable journal and runs** (`runs.py`, `journal.py`): run / task / agent / tool-call state machines. Every change and its
  `wk_events` row are written in ONE transaction. Budgets are atomic column counters. Tokens are reserved before a model call
  and settled afterwards. Tool calls and agents are taken with a conditional UPDATE, so concurrent agents can never overshoot
  together.
- **Supervisor** (`engine.py`): one per process. Event driven (`kick()` after every committed change), with a 2 s safety tick
  while runs are active and 30 s when idle. Each tick is one short write transaction. It does this:
  - reaps expired leases (every 30 s);
  - finishes cancelling agents that have no runner;
  - denies approvals that hit the timeout;
  - wakes parked agents whose condition holds (children finished, approvals decided, an urgent inbox message);
  - completes pauses and cancels;
  - materializes plan tasks whose dependencies succeeded, and retries failed tasks with backoff;
  - closes the exec sessions of finished runs;
  - claims queued agents under the gates: server 6, per person 4, per run `max_parallel_agents` (default 3, ceiling 8). The
    per-model limit is enforced by the ModelClient and scheduler.

  Leases use `boot_id` plus `lease_epoch` fencing. There is one batched heartbeat on its own thread (15 s; lease 90 s). Boot
  reconcile re-queues agents a previous process left running: `crash_count` goes up, `attempt` does not, and after 3 crashes
  the agent fails. Their running tool calls are marked `interrupted`. On shutdown, a graceful drain marks running agents
  `interrupted` in one transaction, does not count a crash, and does NOT kill container jobs.
- **AgentRunner** (`runner.py`): gate (cancel, authorisation re-check, pause, inbox delivery, approval parking), then load,
  then either run the pending tool calls or take a model turn, then record. Details:
  - **Recording:** each assistant step and its tool calls are written in one fenced transaction, with the policy decision
    taken at that moment.
  - **Parking:** `wait_for`, approvals, a retry backoff, pause and input waits end the coroutine. A parked agent holds no
    thread and no model slot.
  - **Replay after a restart** depends on the tool's replay class:
    - `rerun`: the call is run again;
    - `reattach`: the runner reconnects through the exec handle, or the same idempotency key;
    - `interrupt` / `never`: the model is told the call may or may not have happened.
  - **Model error classes:**
    - busy: poll every 10 s, for at most 15 min;
    - transient: re-queue with backoff, at most 3 times;
    - context_overflow / unavailable: fall back to another model through `choose(exclude=...)`;
    - bad_output: at most 2 repair nudges.
  - **Loops:** the same call 3 times in a row gets a nudge; 5 times fails the agent with `loop_detected`.
  - **Budgets:** an 80 % warning. When the budget runs out, one wrap-up turn runs without tools; if even that cannot run, a
    machine-written partial answer is used. The run then ends as `partial_success`.
  - **Context:** fitted to `caps.context`. Old tool outputs are shortened, the oldest steps are replaced by a digest, the
    system prompt and the task are always kept, and an assistant step is never separated from its tool results. If it still
    does not fit, `ContextOverflow` triggers the fallback.
  - **Interrupts:** an `interrupt` / `redirect` message stops the model stream (and read tools) at once. Commands and writes
    are never cut off half-way.
- **Policy** (`policy.py`): the PLAN section 7 table as code, deterministic "elevated" rules, a few forbidden patterns (every
  mode denies them), and `effect_for` (a command with `network: true` is an `install`). Subagent modes only narrow.
- **Events** (`events.py`): durable events are published to the in-process `EventHub` after the commit. SSE supports
  `since` and Last-Event-ID, a 15 s ping and a 10 s safety poll. Live text/reasoning/stdout deltas are coalesced to at most
  10 frames/s per agent and sent only to streams that focus that agent. Backpressure drops the oldest deltas first, then
  sends `resync`. `on_commit(st, s, fn)` runs a hook only after the commit.
- **Core tools** (`tools/core.py`): list_files, read_file (line ranges, bounded), write_file, edit_file (exact and unique;
  "already applied" on replay), delete_file, run_command, run_python, publish_artifact (dedupe by run+sha256+title),
  search_knowledge, remember, propose_decision, plan_get, plan_revise, spawn_agent, wait_for, get_result, message_agent,
  cancel_agent, finish. Exec tools stream stdout as `delta` frames (kind `stdout`). There is one session per
  (run, workspace, network), opened lazily. A tool whose capability is missing is not offered, and `/status` lists why.
- **Prompts** (`prompts.py`): lead and subagent system prompts built from the ContextPack, the tools, the mode rules, the
  strategy, the research playbook (only when research tools are offered) and the output rules.
- **API** (`routers/work_v2.py`): the routes this workstream owns from PLAN 5.1. They are listed under "Integration notes"
  below. Anonymous callers get 401 first, other people's objects return 404, and mutations are audited.
- **Settings**: the `# ---- work2:engine ----` sub-block in `settings_reg.py` (20 keys, `admin.quotas.edit`).
- **App**: a marked block in `app.py` registers the router. When `cfg.background` is on, it also starts the supervisor after
  the existing pumps and drains it on shutdown.

## File map

| File | Role |
|---|---|
| `backend/semechka/work/journal.py` | state sets, encryption, fenced writes, budget counters, `Limits`, thread pools |
| `backend/semechka/work/runs.py` | every state transition (sync, inside the caller's transaction) and the API views |
| `backend/semechka/work/engine.py` | Supervisor, module API, exec sessions |
| `backend/semechka/work/runner.py` | AgentRunner, message building, context fitting |
| `backend/semechka/work/policy.py` | modes table, risk, forbidden, narrowing |
| `backend/semechka/work/events.py` | durable events, EventHub, SSE |
| `backend/semechka/work/prompts.py` | system prompts and orchestrator notes |
| `backend/semechka/work/tools/core.py` | core ToolSpecs, registry, offering |
| `backend/semechka/work/deps2.py` | lazy access to other workstreams' modules; test injection |
| `backend/semechka/routers/work_v2.py` | `/api/work/v2` engine routes |
| `backend/tests/work2_fakes.py`, `test_work2_engine.py`, `test_work2_policy.py` | tests |

## Exported interfaces (exact signatures)

```python
# engine.py
async def start(st) -> Supervisor            # boot reconcile + pump + heartbeat; st.__dict__["work2_supervisor"]
async def stop(st) -> None                   # graceful drain
def get(st) -> Supervisor | None
def kick(st) -> None                         # thread-safe wake-up
def cancel_agents(st, ids) -> None
def interrupt(st, agent_id: str | None) -> None
def after_api_cancel(st, out: dict) -> None  # out = runs.cancel_tree(...) result, call after commit
async def exec_session(st, be, *, run_id: str | None, agent_id: str | None, project_id: str | None, workspace_id: str,
                       network: bool, labels: dict, L: Limits, fresh: bool = False) -> str
# events.py
def add(st, s, *, run_id, org_id, type, payload=None, agent_id=None, task_id=None) -> int
def on_commit(st, s, fn) -> None
def since(st, s, run_id, org_id, after, limit=500) -> list[dict]
def hub(st) -> EventHub     # .subscribe(run_id, focus) .unsubscribe(sub) .publish(run_id) .delta(run_id, agent_id, kind, text) .flush(run_id, agent_id)
async def sse(st, *, run_id, org_id, since_id, focus: set[str], is_disconnected) -> AsyncIterator[str]
# policy.py
def decide(effect: str, mode: str, elevated: bool = False, reason: str = "") -> PolicyDecision
def risk(tool: str, args: dict, spec: ToolSpec | None = None) -> str | None
def forbidden(tool: str, args: dict) -> str | None
def narrow_mode(parent: str | None, requested: str | None) -> Mode
def effect_for(spec: ToolSpec, args: dict) -> str
def evaluate(spec: ToolSpec, args: dict, mode: str) -> tuple[str, str, PolicyDecision]
def allowed_modes(ceiling: str) -> list[dict]
# tools/core.py
class ToolError(Exception)
def core_tools() -> list[ToolSpec]
def registry(st) -> dict[str, ToolSpec]                       # core + research tools
def capabilities(be, research, *, knowledge: bool = True) -> set[str]
def offer(st, *, role, depth, strategy, max_depth, caps, disabled=None, parent_tools=None, requested=None) -> tuple[list[ToolSpec], list[dict]]
def unavailable(st, caps: set[str]) -> list[dict]
def norm_path(path: str | None, *, allow_root: bool = True) -> str
async def run_exec(ctx: ToolCtx, *, shell: str, cwd: str, timeout_s: int, network: bool, label: str) -> ToolResult
# runs.py (sync, inside the caller's write transaction)
def submit_message(st, s, *, user, principal, cid, text, kind=None, attachments=None, client_msg_id=None, agent_id=None, strategy=None) -> dict
def new_run(st, s, *, user, principal, conv, goal, strategy=None, idempotency_key=None, trigger_message_id=None) -> WkRun
def spawn(st, s, run, parent, *, principal, title, brief, role="subagent", model=None, tools=None, budget=None, mode=None, key=None, depends_on=None) -> tuple[WkTask, WkAgent | None]
def revise_plan(st, s, run, *, tasks, notes="", author="lead", by_agent=None) -> dict
def approve_plan(st, s, run, by) -> None
def cancel_tree(st, s, run, *, root_id=None, reason="Cancelled.", by="user") -> dict   # {"live": [...], "exec": [...]}
def request_pause(st, s, run, by) -> list[str]; def resume(st, s, run, by) -> None
def decide_call(st, s, tc, run, *, approve: bool, note="", by) -> None
def finish_agent(...) / fail_agent(...) / finish_run(...) -> dict    # side effects for Supervisor.after_run
def run_view / list_runs / transcript / call_result / citations
# journal.py
class LeaseLost(Exception); def owned(s, agent_id, epoch) -> WkAgent; def fenced_update(s, agent_id, epoch, **values)
def reserve_tokens(s, run_id, n, cap) -> bool; def settle_tokens(s, run_id, reserved, tokens_in, tokens_out); def take(s, run_id, column, cap, n=1) -> bool
def limits(st, s) -> Limits
```

## How to test (on Aurora only)

```
timeout 120 rsync -a --delete --exclude .git --exclude node_modules --exclude web/build ./ aurora:/mnt/storage/semechka-work-dev/engine/
timeout 900 ssh aurora 'cd /mnt/storage/semechka-work-dev/engine/backend && PYTHONPATH=. nice -n 10 timeout 850 \
  ~/work/semechka-h3refs/.venv/bin/python -m pytest -q -p no:warnings tests/test_work2_policy.py tests/test_work2_engine.py tests/test_settings_audit_ops.py'
```

The fakes in `tests/work2_fakes.py` stand in only for other workstreams' modules and the execution host:
- a scripted ModelClient (per agent, by a `[[tag]]` in its task);
- a modelcaps registry with 2 models;
- knowledge-style profiles, context and memory;
- a time-based execution host with idempotency keys and cancel recording.

The supervisor, runner, policy, tools, events and HTTP routes are the real code.

## Test evidence

See "Evidence" at the end (commands and pass counts on Aurora).

## Known limitations / not verified

- **Not run against the real sibling modules.** `modelcaps`/`llm` (models), `profiles`/`context`/`memory` (knowledge),
  `execution` (workhost) and `tools.research`/`research_prompts` (research) were not exercised. Their signatures were read
  from those worktrees and matched; the tests use fakes.
- **Not tested:** the browser screenshot route and the model probe route. The fake host has no browser.
- **Assumed execution-client conventions** (please confirm):
  - `ExecBackend.exec` on a session the host no longer knows raises `LookupError` (KeyError is fine). The engine then opens a
    fresh session once.
  - Missing files raise `FileNotFoundError`.
  - Host refusals raise `ExecUnavailable`.
- **Pause timing:** pause takes effect at the agent's next step. A model turn or command that is already running finishes
  first.
- **Interrupt scope:** an interrupt cuts off model streams and read tools only.
- **Plan approval** applies only to the lead's first plan, and only in Ask mode with deep strategy.
- **Token estimate:** context fitting counts tokens as about 3 characters per token when the backend reports no usage.
- **Single process:** leases make a second process safe (fencing) but do not balance work between processes.
- `modelcaps.choose`/`get_model` run inside write transactions. The models workstream's `residency()` can fetch the router
  state synchronously when its cache is stale. The engine calls `refresh_residency` before creating a run, but the
  supervisor's tick (plan task materialization) and the fallback can still hit a stale cache.

## Integration notes

- **Routes owned here** (prefix `/api/work/v2`):
  - status and models: `/status`, `/models`, `/models/{id}/probe`;
  - messages: `POST /conversations/{cid}/messages`;
  - runs: `/runs`, `/runs/{rid}`, `/runs/{rid}/events`, `/runs/{rid}/agents/{aid}/transcript`,
    `/runs/{rid}/cancel|pause|resume`, `/runs/{rid}/plan`, `/runs/{rid}/plan/approve`;
  - agents and tool calls: `/agents/{aid}/cancel`, `/tool_calls/{tcid}/decision`, `/tool_calls/{tcid}/result`;
  - workspace and terminal: `/{projects|conversations}/{id}/workspace/tree|file|exec`, `/exec/{exec_id}/stream|cancel`;
  - browser: `/runs/{rid}/browser`, `/browser/{bid}/screenshot`.
- **PLAN 5.1 was changed additively in this branch** (block "Additive changes by workstream engine"). Changes: the
  `agent_id`/`strategy` fields on messages, `tools_unavailable`/`models_ready`/`orchestrator` on /status,
  `approvals`/`pending_approvals` on the run view, the exec stream frame format, `: end`/`resync`, the notice kinds, and
  `wk_exec_sessions.kind = 'work_net'`.
- **app.py:** one marked block starts and stops the orchestrator in the lifespan, and one registers `work_v2.router`.
  Knowledge registers `work_v2_profiles.router` separately; the two routers share the prefix and do not overlap.
- **knowledge:**
  - `profiles.get_conversation` must raise `WorkError` 404, and `append_message` must return the row with `.id`. Both are
    true in their branch.
  - `propose_memory`/`propose_decision` are called with keyword arguments as in their branch.
  - The context builder is called inside a write session on the engine's tool thread pool.
- **research:**
  - Citation `[n]` = `wk_sources.meta.n`. The engine resolves citations for the mirrored answer in the same way.
  - The engine emits `source_added` for `ToolResult.sources` only when the tool did not already emit it for that source id.
  - Playbooks: `lead_playbook(depth, academic=)`, `researcher_system(academic=, browser=)` and `VERIFIER_SYSTEM`, only when
    `web_search`/`fetch_url` are offered.
- **workhost:**
  - Exec handles are stored as `<backend.name>:<exec_id>`. Idempotency keys are `wk` + 30 hex characters, which fits their
    regex.
  - The person's terminal exec id is `<host exec id>~<mac>`, a stateless ownership check.
- **models:** `choose(role)` receives `prefs` with `in_run` and `org_id`, the role mapping lead→orchestrator, and
  `pool`/`exclude`.
- **web:** read `GET /runs/{rid}` for the tree. Stream with `?focus=<agent ids>` (deltas only arrive for those), and treat
  `: end` as the end of the run stream.

## Evidence

Run on Aurora (Python 3.14 venv `~/work/semechka-h3refs/.venv`, `nice -n 10`), 2026-11-30, branch `work2/engine`:

- `pytest -q tests/test_work2_policy.py tests/test_work2_engine.py tests/test_settings_audit_ops.py` gave **49 passed**:
  8 policy/hub/context unit tests, 27 engine tests and 14 existing settings-registry tests. Each run took about 125 s. The
  run was repeated 3 times in a row with no flake, the last 2 after the final code change.
- `test_work2_engine.py` covers:
  - **Agents and delegation:** a single-agent answer, mirrored into the conversation (and idempotent on `client_msg_id`); a
    lead starting 3 concurrent subagents (running intervals overlap; the lead is parked with no runner); depth-2 delegation
    (the leaf at depth 2 has no `spawn_agent`); a dynamic follow-up spawn; a subagent cannot widen its mode.
  - **Modes and approvals:** Ask-mode approve and deny, with the approval surviving a supervisor crash and restart;
    Automatic runs commands but parks an elevated one (`curl | sh`), and an install with network runs; Full runs everything
    except a forbidden command.
  - **Budgets:** the token budget ends in a wrap-up turn and a `partial_success`; the tool-call budget is enforced.
  - **Control:** a tree-wide cancel kills a running command through the host's `exec_cancel`; pause and resume; an inbox
    message mid-run; an interrupt that stops a 30 s model turn; a queued message that starts a follow-up run.
  - **Durability:** a simulated restart, both as a crash (new boot_id, `crash_count` 1, the command re-attached by its exec
    handle and started exactly once) and as a graceful drain; lease fencing (a stale epoch is rejected and the stale runner
    stops without writing); the reaper re-queuing an expired lease; an approval denied after its timeout.
  - **Planning and errors:** a deep plan waits for approval, is edited by the person, then runs its tasks in dependency
    order; transient model errors are retried and an unavailable model falls back to another one; loop detection stops a
    repeating agent.
  - **Events, views and API:** SSE `since` and Last-Event-ID resume; focus deltas (only for the focused agent; none without
    focus); the transcript and tool-call result views; API auth (401 anonymous, 404 for another user's run, agent,
    conversation and workspace); the workspace routes and the person's terminal (upload, tree, download, path refusal, exec
    stream, forged exec id refused).
- `pytest -q tests/test_security_hardening.py tests/test_commit_before_response.py` gave 33 passed and 1 failed. The failure
  is `test_every_non_public_route_rejects_anonymous_callers` on `GET /api/media/assets/{aid}/download` (422), which is not a
  Work route. It fails the same way on the base commit 2caf90d (checked on Aurora), so it is pre-existing. Every
  `/api/work/v2` route answered 401.

