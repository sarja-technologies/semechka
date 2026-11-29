# Workstream "models": capability registry and model client (branch `work2/models`)

## What was built

- **A capability registry** (`work/modelcaps.py`). It answers two questions: which chat models a person may use in Work (the same access rules as Chat), and what each model can do. Every claim comes with its evidence and a date. Nothing is derived from a model's name; the name only picks the family label and the default role order. Sources, cheapest first:
  - the catalogue Model rows;
  - the router's `/v1/models` (state, plus the running model's `n_ctx`) and `/props` (build, `max_instances`);
  - `models.ini` in the backend option `spark_llm_dir` (per-request window = `ctx-size / parallel`);
  - `models.verified.json`;
  - `profiles.json`;
  - Yaob `/status`;
  - cached probe rows in `wk_model_probes`. A row counts only while its fingerprint (router id, ctx-size, parallel, server build) matches the live configuration. Otherwise it is shown as stale.
- **Role-based choice** (`choose()`).
  - Role defaults follow investigation 03 section 7. They are a policy, applied only when the capabilities qualify.
  - Residency-aware: it prefers loaded or loading models and models the run already uses. An unloaded model that would fail memory admission right now goes last.
  - It caps the distinct models per run (`work2.max_models_per_run`, default 2).
  - It never auto-picks restricted-licence models, or models of 80 GiB or more (or 48 GiB or more outside the role list). An explicit choice still works.
  - Listing and choosing never load a model (tested).
- **A probe** (`probe()`), the admin action. It runs the shared battery through Semechka's own adapter and scheduler, then stores the result. It loads an unloaded model only when all of these hold:
  - `allow_load=True`;
  - MemAvailable >= model memory + 16 GiB;
  - the router has a free instance slot, so nothing is evicted.

  It then unloads only what it loaded. Otherwise it raises `ProbeError` with a clear message.
- **A unified model client** (`work/llm.py`). `RouterModelClient` implements `contracts.ModelClient` over the same adapters and scheduler that Chat uses.
  - Native tool calls arrive complete, in OpenAI form. An invalid call carries an `"error"` key.
  - JSON-action fallback: a tolerant parser, schema validation and one repair turn. It produces the same `tool_call` events as native mode.
  - `response_format` is passed through to llama.cpp and OpenAI-compatible backends, and is validated with one repair turn. With tools present it is emulated in the prompt instead.
  - Per-model concurrency equals the router's `parallel` value (a new optional scheduler `model_limit`).
  - Errors map to `transient | busy | context_overflow | unavailable | bad_output | permanent`.
  - Cancellation closes the HTTP stream at once, including while the call is queued.
- **Adapter changes** (backwards compatible; Chat never sets the new keys):
  - The llama.cpp tools gate also accepts `params["tools_gate"] in ("registry", "probe")`, and the adapter forwards `response_format` and `parallel_tool_calls`.
  - `openai_compat` forwards `tools`, `tool_choice`, `parallel_tool_calls` and `response_format`, and yields `tool_calls`.
  - `yaob_adapter` is unchanged. It does not forward tools, so the registry never claims native tools for Yaob (JSON fallback only after a passing probe).
- **A Spark probe script** (`scripts/spark/work2_probe.py`). It uses only the standard library, loads `proto.py` by path and was run on the Spark. The run's results are in `docs/work2/model-probes-2026-11-30.json` and `docs/work2/MODEL_MATRIX.md`.

## File map

| File | Change |
|---|---|
| `backend/semechka/work/proto.py` | new, stdlib only: JSON-schema subset validator, tool-call checks, JSON-action protocol, probe battery (version 2), fingerprint |
| `backend/semechka/work/modelcaps.py` | new: the registry, `choose`, `models_payload`, `probe`, `import_probe_results` |
| `backend/semechka/work/llm.py` | new: `RouterModelClient`, `get_client`, `classify`, `to_json_protocol` |
| `backend/semechka/work/models.py` | `WkModelProbe` (`wk_model_probes`) in a `work2:models` block, and appended to `WORK2_TABLES` |
| `backend/semechka/settings_reg.py` | `work2.min_context` (16384) and `work2.max_models_per_run` (2), in a `work2:models` block |
| `backend/semechka/scheduler.py` | optional `model_limit` on `submit()` / `Ticket`; `describe_wait` reason `model_busy`; no change when unset |
| `backend/semechka/adapters/llamacpp.py` | tools gate + `response_format` / `parallel_tool_calls` pass-through (marked `work2:models`) |
| `backend/semechka/adapters/openai_compat.py` | tools / `response_format` pass-through and `tool_calls` reassembly (marked `work2:models`) |
| `backend/tests/test_work2_models.py`, `backend/tests/fake_work2_router.py` | 52 tests; a fake of the llama.cpp router (scripted answers, no model) |
| `scripts/spark/work2_probe.py` | Spark-side battery runner |
| `docs/work2/MODEL_MATRIX.md`, `docs/work2/model-probes-2026-11-30.json` | measured matrix and importable raw results |

## Exported interfaces (exact signatures)

`semechka.work.modelcaps`
```python
def list_models(st, s, principal, *, org_id: str | None = None) -> list[ModelInfo]
def get_model(st, s, principal, model_id: str, *, org_id: str | None = None) -> ModelInfo | None
def info_for(st, s, model_id: str) -> ModelInfo | None             # no access check (client, admin probe)
def choose(st, s, principal, role: str, *, prefs: dict, pool: list[str] | None = None, need: set[str] = frozenset(),
           prefer_loaded: bool = True, exclude: set[str] = frozenset()) -> ModelInfo | None
def models_payload(infos: list[ModelInfo]) -> list[dict]
async def probe(st, s, model_id: str, *, allow_load: bool, created_by: str = "", include: set[str] | None = None) -> ModelCaps
def import_probe_results(st, s, path: str | Path, *, created_by: str = "import") -> dict
async def refresh_residency(st, backend_id: str | None = None) -> None
def caps_dict(caps: ModelCaps) -> dict
class ProbeError(Exception): code, message, status; as_dict() -> {"code", "message"}
ROLE_DEFAULTS: dict[str, tuple[str, ...]]
```

- `choose` takes these `prefs` keys:
  - `<role>`: an explicit catalogue id or router id;
  - `in_run`: the model ids the run already uses;
  - `max_models_per_run`;
  - `avoid_family`;
  - `org_id`.
- `need` takes `tools` (always implied), `native_tools`, `structured`, `reasoning`, `vision`, `parallel_tools`, `coding` and `ctx>=N`.
- `ProbeError.code` is one of `not_found`, `unavailable`, `not_loaded`, `memory`, `busy`.
- `import_probe_results` returns `{"imported", "skipped", "not_probed": [{id, reason}], "unknown_ids"}`. It recomputes each summary with the current rules, and keeps rows for router ids that are not yet in the catalogue (listed in `unknown_ids`).

`semechka.work.llm`
```python
class RouterModelClient:                                            # contracts.ModelClient
    def __init__(self, st)
    async def stream(self, *, model_id: str, messages: list[dict], tools: list[dict] | None = None,
                     response_format: dict | None = None, max_tokens: int | None = None, temperature: float | None = None,
                     reasoning: str | None = None, user_id: str = "", label: str = "", rank: int = 400,
                     cancel: asyncio.Event | None = None) -> AsyncIterator[LLMEvent]
def get_client(st) -> ModelClient                                   # one per AppState
def classify(err: BaseException | str, kind: str | None = None) -> str
def to_json_protocol(messages: list[dict], tools: list[dict]) -> list[dict]
ERROR_KINDS = ("transient", "busy", "context_overflow", "unavailable", "bad_output", "permanent")
```

- Event order: `status*` → (`text` | `reasoning`)* → `tool_call*` → `usage` → `done`, or a terminal `error`.
- In JSON-protocol mode, or when a schema is requested, the text arrives once, after validation. Reasoning still streams.
- `usage` = `{prompt_tokens, completion_tokens, seconds, ttft_s, attempts, tokens_per_s?}`.
- `reasoning`: `"off" | "none" | "false" | "0" | "no"` turns thinking off; any other value turns it on; `None` leaves the model's default.

`semechka.scheduler.Scheduler.submit(..., model_limit: int | None = None)`: when set, a ticket also waits for a free slot of its model. Every running ticket of that model counts, including Chat tickets.

`scripts/spark/work2_probe.py`:
- `--states`: read-only.
- `--model ID ... [--allow-load] [--json] [--out FILE] [--headroom-gib 16] [--floor-gib 12]`.

## How to test

Run on Aurora only, never on the workstation:
```
timeout 120 rsync -a --delete --exclude .git --exclude node_modules --exclude web/build ./ aurora:/mnt/storage/semechka-work-dev/models/
timeout 900 ssh aurora 'cd /mnt/storage/semechka-work-dev/models/backend && PYTHONPATH=. nice -n 10 timeout 850 \
  ~/work/semechka-h3refs/.venv/bin/python -m pytest -q tests/test_work2_models.py tests/test_llamacpp.py tests/test_scheduler.py \
  tests/test_chat_attachments.py tests/test_chat_engine.py tests/test_chat_privacy_visibility.py tests/test_work_contract.py'
```

The tests fake only external services: the router (`fake_work2_router.py`), the operator's files and meminfo (temp files), and, in the script tests, the Spark Control status and MemAvailable readers.

## Test evidence (Aurora, Python 3.14 venv, 2026-11-30)

| Run | Tree | Result |
|---|---|---|
| Baseline: llamacpp, scheduler, 3 × chat, work_contract | `2caf90d` (branch point, `git archive`) | 90 passed, 8 skipped (71 s) |
| After: the same files + `test_work2_models.py` | `2502ea5` | 142 passed, 8 skipped (108 s): the 90 baseline tests still pass, plus 52 new; same 8 skips |
| `test_work2_models.py` alone | `2502ea5` | 52 passed (30 s) |

All new and edited files parse with the Python 3.12 grammar. The probe script itself ran on the Spark's Python 3.12.3.

Spark run (2026-11-30, router build `b1-8d60873`):
- **Probed natively, all checks passed:** qwen3.6-35b-a3b, qwen3-4b-instruct-2507, gemma-4-26b-a4b, qwen3.8-27b-agent. Each was loaded by the probe and unloaded again; the lowest MemAvailable during a probe was 25.1 GiB.
- **Refused by `spark-run` (memory):** qwen3-coder-next and gpt-oss-120b. With 61.3 GiB available they needed 48.9 + 16 GiB and 63.0 + 16 GiB.
- **Yaob models: not probed.** Starting their units would be a production service start. See MODEL_MATRIX.md.

## Known limitations

- **Router-wide concurrency.** The scheduler's per-backend limit (`queue.backend_concurrency`, 2, or the backend option `max_concurrency`) still caps all models on the router together. The per-model cap only narrows that. To let two models each use both of their slots, an administrator must raise `max_concurrency` on the router backend.
- **No `UsageEvent` rows.** The client only emits the `usage` event, so the engine must charge budgets and write usage rows itself.
- **Synchronous registry calls.** `list_models`, `get_model` and `choose` are synchronous and read the runtime state through a 5 s cache. On a cache miss they make one loopback HTTP call (3 s timeout). Async callers should `await refresh_residency(st)` first; the client does this itself.
- **Stale probes still count for tools.** A stale probe still supports a tools claim, with a limitation shown, so the llama.cpp gate also accepts it. Structured output and parallel calls are claimed only from a fresh probe.
- **Untested or unmeasured:**
  - The Yaob path runs only in a registry unit test (unavailable runtime, never-native rule). It was not tested against a running Yaob server and not probed on the Spark.
  - Vision is taken from the catalogue (router input modalities / mmproj), not exercised by the battery.
  - `coding` evidence exists only in `models.verified.json`; the battery has no coding task.
  - The `exclusive_chat_model` path (Sarness engine) in the client mirrors Chat but has no dedicated test.
- **Peak memory.** The probe script ignores a `profiles.json` load peak above twice the resident size as an artifact, and reports that it did so (qwen3.6-35b-a3b: 84.35 GiB). The watchdog still guards the load.

## Integration notes

- **Model routes.**
  - `GET /api/work/v2/models` = `modelcaps.models_payload(modelcaps.list_models(st, s, principal, org_id=...))`. Call `await modelcaps.refresh_residency(st)` first. `state` may also be `"loading"` (contracts allow it).
  - `POST /models/{id}/probe` (admin) = `await modelcaps.probe(st, s, id, allow_load=True, created_by=user.id)`, then `models_payload([modelcaps.info_for(st, s, id)])[0]`. Map `ProbeError` to HTTP `e.status` with `{"detail": e.as_dict()}`. A probe takes 30–120 s per model, so run it as a background job or give it a long timeout.
- **Engine.**
  - Use `llm.get_client(st)`.
  - Per error kind: retry `transient`, back off on `busy`, compact on `context_overflow`, re-`choose(..., exclude={id})` on `unavailable`, and fail the step on `bad_output` (after the client's one repair) and on `permanent`.
  - A `tool_call` carrying an `"error"` key should be answered with a tool error message, so the model can retry.
- **Choosing models.** Call `choose()` per role with `prefs={**profile.model_prefs, "in_run": run_model_ids}`. Model ids are catalogue ids (`m_...`).
- **Importing Spark results.** On each instance, as an admin action: `modelcaps.import_probe_results(st, s, "docs/work2/model-probes-2026-11-30.json")`. Without it, qwen3.8-27b-agent has no tool evidence and is not work-ready, and no model claims structured output.
- **Shared files.** Edits to shared files are inside `work2:models` marked blocks, plus one line in `WORK2_TABLES`. `scheduler.py` and the adapters carry `work2:models` comments at each change.
