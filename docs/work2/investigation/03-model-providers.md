# 03 - Model providers, capability discovery and compatibility

Investigator 3 of 8, "Semechka Work Phase One overhaul". Read-only investigation. Date of facts: 2026-11-30.
Code read: `/home/dembele/Documents/GitHub/semechka-work2` (branch `feature/work-overhaul`, HEAD `09913e1`, Semechka 0.21.0).
Spark facts read over SSH (no model was loaded or unloaded, no file changed, no key printed).
Anything not verified is marked UNVERIFIED.

---------------------------------------------------------------------------------------------------------------

## 0. Executive summary (the facts that decide the design)

1. **There is no universal capability model today.** Capabilities are a flat list of strings on `models.capabilities`
   (`chat, vision, tools, image, video, embeddings, media_tool`), written by each adapter at sync time
   (`backends_svc.sync_models`, `backends_svc.py:45-`). Only the llama.cpp adapter sets `tools`, and only from a hand-run measurement
   file (`models.verified.json`, `tool_roundtrip == true`). There is no field for: structured output / JSON schema, parallel tool
   calls, reasoning-channel support, streaming tool calls, max output, tool-call reliability, latency, or per-slot concurrency.
2. **Two different "Work" model-selection paths exist in this branch, and neither uses capabilities.**
   - Production Work (Salted) is the **Goose** path: `goose.enabled = true` in Salted's settings. A model is eligible iff
     `models.verified.json` says `coding_agent_compatible == true` (`goose_svc.py:129-134`, `allowed_models` at `:137-159`). That is
     the "~3 models" limit: `qwen3-coder-next`, `qwen3.6-35b-a3b`, `qwen3.8-27b`, `gpt-oss-120b` (four are flagged; on Salted only
     Coder and Large are enabled catalogue rows, the other two are reachable only by admins with `models.use_all`).
   - A **native Work engine** also exists in the code (`work_svc.py`, `work_engine.py`, `work_tools.py`, `work_delegate.py`,
     `routers/work.py`) but is **switched off** (`work.enabled` default `False`, `settings_reg.py:578`; Salted has no `work.*`
     setting rows at all and `work_sessions` has 0 rows). It uses **no native tool calling**: every model turn is a plain text
     completion that must answer with ONE JSON object (`{"tool":..., "args":...}` or `{"final":...}`), parsed by
     `agent_svc.parse_action_ex` (`agent_svc.py:751-774`) with an optional repair hook. Any chat model "works"; routers/work.py:104
     hard-codes `"tools": True` for every model. So the ReAct-style JSON fallback you want already exists and is the only protocol
     the native engine speaks.
3. **The chat route never offers tools.** `routers/chat.py:807-833` handles `delta`, `status`, `sources`, `done` events and ignores
   `tool_calls`; `docs/LLAMACPP_BACKEND.md` says so explicitly. The llama.cpp adapter parses native `tool_calls` deltas and yields
   `{"type":"tool_calls","calls":[...]}` (`adapters/llamacpp.py:414-419, 433-434`), and refuses (HTTP 422 `unsupported`) when tools
   are passed to a model whose `tool_roundtrip` is not verified (`:380-387`). Nobody calls that path today except tests.
   `openai_compat.py` and `ollama.py` `chat_stream` do not forward `tools` at all.
4. **Per-slot context numbers in Semechka are stale and wrong by 2x-4x.** Salted's DB holds `slot_ctx` = 8192 for "Balanced"
   (qwen3-4b), 8192 "Quick", 32768 "Coder", 32768 "Large". Real values from the live `models.ini` are 32768, 32768, 65536, 65536
   (ctx-size / parallel). Cause: `models.json` (last written 2026-11-22) still says qwen3-4b `ctx 32768, parallel 4` while
   `models.ini` (2026-11-25) says `65536 / 2`; and the Salted catalogue was last synced earlier still. Effect: `chat_svc.window_for`
   (`chat_svc.py:259`) -> `fit()` silently throws away history to an 8K budget on a model that runs 32K.
5. **Concurrency is limited per backend, not per model.** Salted's router backend has no `max_concurrency` option, so the scheduler
   limit is `queue.backend_concurrency` = 2 for the whole router (`routers/chat.py:520`, `agent_svc.py:976`,
   `settings_reg.py:681`), regardless of which model or how many parallel slots (2 for most models). A real orchestrator with
   parallel subagents is throttled to 2 simultaneous model calls across all models.
6. **Memory is the binding constraint on the Spark, not model count.** MemTotal = 124,606 MiB. With NO router model loaded right
   now, 69.9 GB is used by other workloads and MemAvailable is 54.7 GB. The adapter's admission rule (`need + 8192 MiB headroom`)
   would refuse `qwen3-coder-next` (50,118 + 8,192 = 58.3 GB) and `gpt-oss-120b` (64,554 + 8,192) at this moment. `--models-max 3`
   is a count cap only; three 27-35B models (~85-95 GB) cannot actually co-reside with the other Spark services.
7. **Remote providers: only "OpenAI-compatible endpoint with a Bearer key" exists** (`adapters/openai_compat.py`, key stored encrypted
   in `backends.api_key_enc`, purpose `backend`, `backends_svc.py:24-27`; `Backend.external=True` gates it behind the deployment
   setting `privacy.external_egress`, default False). No Anthropic Messages adapter, no OpenRouter-specific handling, no per-model
   price/limit data, and that adapter reports every model as just `["chat"]`, with no tools/vision/reasoning.
8. **The router build here (llama.cpp `b1-8d60873`, `--jinja` on, `--models-max 3`) does native tool calling and `reasoning_content`
   for every model that passed the check**, and returned structured `tool_calls` with `finish_reason: tool_calls` in the Nov-10 test
   log (including gpt-oss-120b harmony and qwen3-4b). The single measured probe (`llmtest.py`) is thin: one tool, one call, one
   string argument. It proves "can emit a tool call", not "reliable in a 40-step agent loop with 20 tools".

---------------------------------------------------------------------------------------------------------------

## 1. How Semechka discovers, describes and calls models today (code map)

### 1.1 Data model
- `models.py:132-143` `Backend`: `adapter` (`sarness | spark-media | ollama | openai_compat | llamacpp | yaob`), `base_url`,
  `api_key_enc` (Text, vault-encrypted), `external` (bool), `enabled`, `options` (JSON).
- `models.py:146-168` `Model`: `real_id`, `alias`, `enabled` (default **False** for every newly discovered model), `capabilities`
  (JSON list), `meta` (JSON, "only fields the backend actually reported"), `profile` (admin overrides: provider, family,
  parameters, quantization, context_length, description, icon, capabilities), `gen_limits`, `defaults`, `system_prompt`, `hidden`,
  `available`, `sort`, `pinned`, and **`allow_tools` (Boolean, admin-settable at `routers/admin_config.py:415,446`, read by no
  runtime code: dead column)**.
- `models.py:171-178` `ModelGrant`: (model, subject_type role|team|user|everyone, effect allow|deny, `modes` list or None).

### 1.2 Adapter contract (`adapters/base.py`)
- `Manifest` (`base.py:41-65`): streaming, cancel, `model_load`, `model_unload`, `exclusive_chat_model`, `multi_model`,
  `worker_stop`, `model_install`, `media`, `system_telemetry`, `reports_usage_tokens`, `reports_timings`, `model_metadata` (list of
  meta keys), `notes`. These are *adapter* capabilities, not *model* capabilities.
- `DiscoveredModel` (`base.py:68-73`): `real_id, capabilities: list[str], meta: dict, external, loaded`.
- Stream events (`base.py:3-17`): `delta{content,reasoning}`, `done{finish_reason,usage,timings}`, `status{loading}`,
  `tool_calls{calls:[{id,name,arguments}]}` (llamacpp only), `status{searching_web...}`, `sources`, `provenance` (Yaob).
- Registry: `adapters/__init__.py:7-9` (Sarness, SparkMedia, Ollama, OpenAICompat, LlamaCpp, Yaob).

### 1.3 Sync = the only discovery cadence
`backends_svc.sync_models(session_factory, st, backend_id)` (`backends_svc.py:45`): calls `adapter.discover()` and `adapter.health()`,
upserts `Model` rows (new = `enabled=False`, no grants), **replaces** `capabilities`/`meta`/`available` for known rows
(`:98`), marks vanished rows `available=False`. It runs when an admin presses Sync (and on a few lifecycle triggers). There is no
periodic re-probe, no capability probe, no staleness detection. Result for Salted: the DB is a snapshot of the last Sync.

### 1.4 llama.cpp router adapter (`adapters/llamacpp.py`, 450 lines): the richest one
- `describe()` (`:218-256`): capabilities = `["chat"] + vision + tools`. `vision` = `models.json.vision` if present else
  `"image" in architecture.input_modalities`. `tools` iff `models.verified.json[id].tool_roundtrip is True`. Embedding models
  (id contains "embed") -> `["embeddings"]`.
- meta keys written: `engine_name, runtime, router, context, slot_ctx, context_trained, parallel, vram_estimate_mb,
  loaded_memory_mib, memory_source (measured|estimated), reasoning (from models.json only), quantization (from legacy_id
  suffix or router ftype), params, size_bytes, format, tool_roundtrip, context_retention, coding_agent_compatible, verified_note,
  engine_tags, legacy_id`.
- Slot window rule (`:230-233`): router `meta.n_ctx` once loaded, else `models.json ctx // parallel`.
  **Both inputs are hand-maintained files that drifted from `models.ini`** (see section 3).
- `tools_verified` (`:154`), `admission` (`:307-323`: MemAvailable >= measured/estimated need + headroom 8192 MiB; "nothing is
  evicted by us"), `ensure_loaded` (`:325-364`: lock per (router, model), POST `/models/load`, poll `/v1/models` every 1 s,
  status event every 2 s, 8 s "died" detection, 300 s timeout), `chat_stream` (`:367-435`).
- Thinking switch (`:372-379`): `params.thinking` bool -> `chat_template_kwargs.enable_thinking` (all Qwen-style templates) or, for ids
  starting `gpt-oss`, `reasoning_effort: "low"` when off. A name-prefix special case; there is no capability describing "how do I turn
  reasoning off/on for this model".
- It sends no `response_format` / `json_schema` / grammar; no `parallel_tool_calls`; no `max_tokens` clamp from capabilities.
- Router API facts documented in the module header (`:3-15`): `/v1/models` status loaded|unloaded|loading and
  `architecture.input_modalities`, `context_length` = trained window; `/models/load`, `/models/unload` return at once; a request for
  an unloaded model loads it and the router evicts its own LRU model beyond `--models-max`, sparing models with a stream in flight.

### 1.5 Other adapters
- `openai_compat.py` (142 lines): `discover()` (`:41-73`) reads `meta.n_ctx`, `n_ctx_train`, `ftype`, `n_params`, `size`, vLLM
  `max_model_len`, and Yaob identity; always `capabilities=["chat"]`. `chat_stream` (`:75-133`) forwards sampling params and Yaob
  `web_search`; no tools, no vision parts guarantee, no reasoning switch. `reasoning_content`/`reasoning` deltas are read.
- `ollama.py` (110 lines): richest *discovery*: `/api/tags` + `/api/show` -> `capabilities` list from Ollama
  (`vision, tools, embedding, thinking` -> note `"thinking"` is appended raw, but `catalog_svc.clean_profile` and the gateway only know
  `chat/vision/tools/image/video/embeddings`) and `context_length`. `chat_stream` uses `/api/chat`, no tools forwarded, **never run
  in this repo** (docs/ADAPTERS.md: "not run (no Ollama installed)").
- `sarness.py` (495 lines): old engine adapter; `tools` iff `a.get("tools")` from `/v1/agent/models` (`:271`). Salted's Sarness
  backend row is **disabled** and its port 8752 is not listening; only `endpoint:trinodal:trinodal` remains there (claims
  `["chat","tools"]`, disabled for users).
- `yaob_adapter.py` (645 lines) + `yaob.py`: two official models only. Capabilities `["chat"]` (N10K) and `["chat","vision"]` (N119M)
  in Salted. Special extras: `meta.capabilities` list (e.g. `web_search`), `status`/`sources`/`provenance` stream events, systemd
  start-on-demand (`options.systemd_unit`), memory admission with `mem_need_mib`, honours Spark Control hard blocks
  (`_spark_control_block_reason`). No tool calling, no structured output.
- `spark_media.py`/`sarness_media.py`: image/video/tool models, not relevant to text agents.

### 1.6 Access and gating (who may use which model for Work)
- `services.py:15-18` `MODE_CAPABILITY`: `work -> "chat"`; `GRANT_MODE["work"] = "chat"` (`:46-47`). **Work mode requires only the `chat`
  capability**; it never checks `tools`.
- `services.model_access` (`:60-80`): needs `m.available`, `backend.enabled`, (`m.enabled` unless `models.use_all`), capability for the mode,
  a matching allow grant (deny wins; `use_all` bypasses missing allow but not an explicit deny), and `privacy.external_egress` for
  external models.
- `services.accessible_models` (`:130-160`): offered first, then restricted (use_all-only) ones; Yaob backends deduplicated.
- `perms.py:75-80`: `models.view_all`, `models.use_all`, `models.status.view`; `admin.models.manage|present|defaults`; `work.network`,
  `work.skills.manage`; mode permission `mode.work` (`perms.py:39`).
- `gateway_svc.py:26-71`: `models_for()` returns `{id, alias, capabilities, external, loaded, backend, restricted}` after applying org
  and workspace allow-lists (`Org.policy["models"]`, `Workspace.policy["models"]`); `check()` returns a plain-language denial reason;
  `platform_models(mode)`. Docstring: "Capabilities come from the model registry, never from names." This is the right choke point to
  extend for capability-based selection.
- `catalog_svc.capabilities(m)` (`:240`): an admin-set `profile.capabilities` list **replaces** the backend-reported list; `clean_profile`
  (`:221-223`) only accepts `chat, vision, tools, image, video, embeddings`.
- `catalog_svc.PROVIDERS` (`:42-73`): name-regex provider/family recognition for labels and icons only ("never grants a capability").
  `from_name()` (`:136`) parses `35b-a3b`, `MXFP4_MOE` from ids.

### 1.7 Where "coding_agent_compatible" lives
- Written by hand in `~/spark-llm/models.verified.json` on the Spark (after a real Goose coding task).
- Copied into `meta.coding_agent_compatible` by the llamacpp adapter (`llamacpp.py:250`; manifest `model_metadata` `:169`).
- **Used for gating only in `goose_svc.py:129-134` (`verified()`) and `:137-159` (`allowed_models`)**, via the setting
  `goose.verified_file` (`settings_reg.py:848`, Salted value: `/home/fylume/spark-llm/models.verified.json`), narrowed by
  `goose.models` (empty), preferred `goose.default_model` (Salted: `qwen3.6-35b-a3b`).
- `goose_svc.allowed_models` returns `context: int(v.get("context_limit") or 65536)` (`:154`): the key `context_limit` does not exist in
  the verified file, so **every Goose model advertises a hard-coded 65536**, not its real slot window.
- `goose_proxy.py`: a per-session unix-socket proxy that forwards only `/v1/chat/completions` and `/v1/models` to the router, attaches
  `work.key`, pins `model` to the session allowlist. The container never sees the router key.
- Docs: `docs/WORK_MODE_GOOSE.md`, `WORK_MODE_GOOSE_EVIDENCE.md`, `docs/LLAMACPP_BACKEND.md` ("Known limits").

### 1.8 Native Work engine model path (disabled but present)
- Settings (`settings_reg.py:651-661`): `work.default_model` default `"qwen3-4b-instruct-2507"`, `work.helper_only_models` default
  `["qwen3.5-0.8b"]`, `work.helper_max_tokens` 384, `work.helper_timeout_s` 90, `work.delegation_max_depth` 2,
  `work.delegation_max_count` 8, `work.delegate_timeout_s`, `work.delegate_max_tokens` 1024, `work.max_steps` 40, `work.max_tool_calls` 150,
  `work.tool_budgets` (per-tool caps).
- `work_svc.helper_only` (`:185`) is name-substring matching on an admin list, i.e. the "too small to drive the tool loop" rule is a
  hand-curated name list, not a capability.
- `work_svc.default_model` (`:204`) picks by substring over `gateway_svc.models_for` results.
- `routers/work.py:85-107` `/api/work/options`: for each accessible model returns `{id, alias, tools: True, vision, context, ready,
  loaded, external}`. `tools` is the constant `True`.
- `agent_svc._call_model_once` (`agent_svc.py:960-1008`): the one place the native Work loop calls a model. Builds
  `params = {temperature 0.2, max_tokens, thinking?}`, fits messages with `chat_svc.fit`, takes a scheduler slot (rank 400,
  `user_limit=1`, `backend_limit` = `max_concurrency` or `queue.backend_concurrency` or 2), calls `adapter.chat_stream`, and **keeps only
  `delta.content`** (reasoning and tool_calls events are dropped). Then `_record_model` -> `parse_action_ex`.
- Protocol prompt: `work_prompt.py:15-47` ("reply with exactly ONE JSON object ... no markdown fences"). `parse_action_ex` strips
  `<think>...</think>`, scans for the first decodable `{...}` with a `tool` or `final` string key, and attempts bracket-closing repair
  (`_close_open_brackets`); failures return a model-readable reason (`"no JSON object found"`, `"invalid JSON (...)"`, `'neither a "tool"
  nor a "final" key'`) so the next turn can self-correct. `ext.repair_action` is a pluggable second chance.
- `work_delegate.py`: delegation = a non-agent, tool-less, bounded chat call to another model through `_call_model_once`. A helper
  can request one nested consult with `{"delegate": {"model","task"}}`; depth, count, timeout and token caps from settings.
  Reasoning models are asked NOT to think unless `think: true` (comment at `:9-10`: "the real engine's small qwen3.5 spends its whole
  token budget thinking and returns an empty answer otherwise; seen on the Spark").

### 1.9 Chat streaming path (what the browser sees today)
`routers/chat.py:753-833` (generation loop): queue ticket -> `adapter.chat_stream` -> for `delta` events yields SSE
`{"type":"delta","content","reasoning"}` and accumulates `text` and `reasoning` lists; `status` -> SSE `engine`/`activity`; `sources`;
`done` stores usage/timings. On `AdapterError` it runs the **context-size learner** (`chat_svc.learn`, `chat_svc.py:246`): parses the
router's "request (N tokens) exceeds the available context size (M)" error, records `n_ctx` and a chars-per-token ratio per model in
memory (`st.ctx_learned`, lost on restart) and retries once with older turns dropped. `tool_calls` events are not handled anywhere in
the route. `PARAM_KEYS` (`:54`) includes `thinking`; reasoning is stored only for the live reply (`done.reasoning`), not as part of
the saved assistant message text.

---------------------------------------------------------------------------------------------------------------

## 2. The Spark: router configuration and live state (read-only, 2026-11-30)

### 2.1 Router process
- `spark-llm.service` (user unit), active since 2026-11-27 18:30:39 AEDT. Command:
  `llama-server --host 0.0.0.0 --port 8080 --models-preset ~/spark-llm/models.ini --models-max 3 --api-key-file ~/spark-llm/keys.txt
  --no-webui --metrics`, binary `~/spark-llm/llama/llama-20261122-cuda13/llama-server`, build `b1-8d60873`.
- `GET /props` (no model): `{"role":"router","max_instances":3,"models_autoload":true,"build_info":"b1-8d60873"}`.
  `models_autoload: true` = any request for an unloaded model loads it (and evicts LRU beyond 3).
- `GET /v1/models`: **39 entries, all `status: unloaded` right now** (so the router holds 0 of its 3 slots; the 70 GB in use belongs to
  other workloads). `meta` (n_ctx, n_params, size, ftype) is absent for unloaded models, only `context_length` (trained, 262144 for most)
  and `architecture.input_modalities` are present.
- Global preset (`[*]`): `n-gpu-layers 999, flash-attn on, jinja true, cache-ram 8192, cache-type-k/v q8_0, metrics true`.
  `jinja = true` is what makes native `tools` work; tool-call parsing per model template is done by llama-server.
- Keys: three audiences in `keys.txt` (`api.key` Semechka + Spark Control, `clients.key` Goose/external, `work.key` Work gateway).
  Semechka (Salted) uses a vault-encrypted copy in its `backends` row; Goose uses `work.key` through a file path setting. Names only.
- Memory: `free -m` Mem total 124,606 MiB, used 69,945, available 54,661; swap 16,383 total (1,058 used). `nvidia-smi` per-process:
  router 170 MiB, one process 385 MiB, one process 20,374 MiB (a Spark Control job `sc-job-hsun-srv-qwen359b-...`). GB10 is unified
  memory so GPU and host share the 124.6 GB.
- Other residents (running user services, no router models): `fylume3d`, `mpn14b-api`, `opensfield-comfyui`, `semechka-media-engine`,
  `semechka-{staging,salted,roasted}`, `semechka-sandbox-relay`, `semechka-mcp`, `spark-control` (:8830, the authority),
  `spark-llm-meminfo`, two `sc-job-*` jobs, `fylume-orchestrator`, `krano-runner`.
- Yaob: `yaob-next.service` (8842) and the MPN unit (8843) are **inactive/not listening right now**; `mpn14b-api.service` is running.
  Salted's two Yaob backend rows exist (enabled), their models show `available=1` from the last sync, but the runtimes are started on
  demand by `yaob_adapter` through the systemd user unit. A discovery today would mark them unavailable (`backends_svc.py:63-69`).
  Port 8841: nothing listening. UNVERIFIED: what happens to a Work run that picks a Yaob model while the unit is down (first token
  waits for unit start, <= 35 s `BACKEND_START_TIMEOUT`, `load_timeout_s` 240).
- Sarness engine (8752) not listening; its Salted backend row is disabled. Media engine on 127.0.0.1:8780.

### 2.2 The three hand-maintained files and their drift
| File | Last written | Role | Problem |
|---|---|---|---|
| `models.ini` | 2026-11-25 07:04 | what the router actually runs: ctx-size, parallel, spec decoding, mmproj | source of truth |
| `models.json` | 2026-11-22 01:53 | catalogue read by Semechka: `ctx, parallel, vision, reasoning, context_max, est_mem_mb, legacy_id, tags` | **stale vs ini**; no entry for 22 of 39 router ids (all `--fast/--long/--max` profiles, `qwen3.8-27b-agent`, `-fast`, `-q6-baseline`, `qwen3-coder-next-fast`, `qwen3-embedding-0.6b`) |
| `models.verified.json` | 2026-11-22 01:53 | measured: `loaded_memory_mib, streaming, context_retention, tool_roundtrip, memory_released_on_unload, goose_coding_task_verified, coding_agent_compatible, note` | 16 ids only; measured 2026-11-10 (first 13) and 2026-11-22 (3 more) **at older ctx/parallel settings**; no profile-variant ids |
| `profiles.json` (+`models.profiles.ini`) | 2026-11-25 07:09 | generated by `buildcatalog.py`/`installprofiles.py`: per-profile `ctx, slots, kv, spec, mem_gib, mem_peak_gib, load_s, tested{gen_tps, pp_tps, ttft_ms, max_ctx, needle_pass, quality/26}` | **Semechka does not read it at all**; it is the best measured data available |

Concrete drift examples (models.json says -> models.ini says -> per-slot window):
- `qwen3-4b-instruct-2507`: `ctx 32768 parallel 4` -> `ctx-size 65536 parallel 2` -> json gives 8192 slot, truth **32768**. Salted DB: 8192.
- `qwen3-coder-next`: `ctx 65536 parallel 2` -> `131072 / 2` -> json gives 32768, truth **65536**. Salted DB: 32768.
- `gpt-oss-120b`: `ctx 65536 parallel 2` -> `131072 / 2` -> json 32768, truth **65536**. Salted DB: 32768.
- `qwen3.5-0.8b`: `32768 / 4` -> `65536 / 2` -> json 8192, truth **32768**. Salted DB: 8192.
- `qwen3.8-flash-next`: `32768 / 4` -> `65536 / 1` -> json 8192, truth **65536**.
- `3dcodeverse-27b`: json `131072/1` (agrees with ini).
- `loaded_memory_mib` was measured at the Nov-10 ctx; KV cache is q8_0 and ctx doubled since, so measured memory is now under-reported
  (profiles.json measured 47.96 GiB for coder-next at 131072x2 vs 50,118 MiB = 48.9 GiB at the older setting: approximately the same,
  but `qwen3.6-35b-a3b` shows `mem_gib 29.64` with `mem_peak_gib 84.35` for the 2-slot balanced profile vs 25,251 MiB verified;
  the 84 GB peak is UNVERIFIED as to cause).

### 2.3 Salted catalogue state (DB read, models/backends tables only)
Backends (Salted): `Spark Sarness Engine` (sarness, disabled), `Spark LLM router` (llamacpp, `http://127.0.0.1:8080/v1`, enabled, key set,
options: `spark_llm_dir`, `version`, `last_seen`; no `max_concurrency`, no `mem_headroom_mib`, no `embedding_models`),
`Spark media engine` (spark-media), `Yaob N10K-C4B` (yaob :8842), `Yaob N119M-C4B` (yaob :8843). All `external = 0`.
Router models in the catalogue (22 rows incl. embedding), **enabled for users: 4** - alias `Balanced` (qwen3-4b-instruct-2507),
`Coder` (qwen3-coder-next), `Large` (gpt-oss-120b), `Quick` (qwen3.5-0.8b, `gen_limits {"thinking": false}`), plus 2 Yaob, plus media.
All other router rows are `enabled=0` (e.g. qwen3.8-27b, qwen3.6-35b-a3b, gemma-4-26b-a4b, qwen3-vl-32b-thinking, hermes-4-70b,
3dcodeverse-27b ...). **None of the 16 `--fast/--long/--max` profile ids is in the Salted catalogue** (the router lists them, the last sync
predates them). `allow_tools = 0` on every row. Salted settings: `goose.enabled true`, `goose.default_model qwen3.6-35b-a3b`,
`goose.verified_file` set, `modes.work.enabled true`, no `work.*` rows. `work_sessions` rows: 0.

### 2.4 Measured evidence available
- `~/spark-llm/llmtest.py MODEL` (read): per model: first request incl. load; throughput; **context retention** (code word across turns);
  **tool round trip** with ONE tool `get_file_size(path:string)`: request, check that `tool_calls` arrived, send a `role:tool` result
  "4242", check the final answer contains it; then unload and measure released memory. Results in `logs/test_all.log`: all verified
  models emitted `finish_reason: tool_calls` with well-formed JSON args and used the result, except dolphin3.0-r1 (never emitted a tool
  call, `finish: stop`) and qwen3.5-0.8b (tool ok but `context_ok: false`).
- `logs/ctx_probe.out` / `ctx_probe.jsonl` (2026-11-16): per-slot window 65536 at that time; each base model answered a 14K-token prompt;
  prefill seconds: 0.8B 2.5 s, 4B 7.5 s, 27B 41 s, 35B-A3B 9.9 s, coder-next 13 s, hermes-70B 96.7 s, gpt-oss 13.6 s, flash-next 34.8 s.
- `profiles.json` (2026-11-25): needle-in-haystack pass at max context for every tested profile; `quality` = a 26-question internal set
  (gemma-4 26/26, qwen3-vl-32b-thinking 26/26, coder-next 25/26, qwen3.6-35b 23/26, qwen3.8-27b 21/26, 3dcodeverse 20/26).
- `benchmarks/*.json` (2026-11-22/23): baseline vs optimized per-model cold-load seconds, memory delta, per-context tok/s.

### 2.5 Router behaviour with respect to eviction (documented, measured by operator, not re-measured here)
README: "`--models-max 3`: up to three models stay loaded; a fourth evicts the least-recently-used one that is not generating (measured)."
`evict_live.py` exists for this test. The router's `/models/unload` exits the child process; weights are never touched on disk
(page cache can keep them: see memory note "CUDA page-cache trap" in the Spark 3D memory file; UNVERIFIED for this build). A cold load
is 4.5-6 s for profiled variants when weights are in page cache, 22-100 s cold (`load_s` in profiles.json and `ctx_probe.jsonl`).

---------------------------------------------------------------------------------------------------------------

## 3. Table: every model the Salted router serves

Legend. **Slot ctx** = `ctx-size / parallel` from `models.ini` (the window ONE request gets; router reports it as `meta.n_ctx` once
loaded; UNVERIFIED for this build because nothing is loaded). **Tools** = native tool-call round trip: `M` = measured in
`models.verified.json`/`test_all.log` (`llmtest.py`, 2026-11-10 or 11-22), `-` = measured NOT working, `?` = never measured (no entry) -
for `?` do not assume. **Reason** = reasoning output expected (`models.json.reasoning`; thinking models stream `reasoning_content`);
UNVERIFIED unless noted. **Mem** = measured `loaded_memory_mib` (older ctx) / profile `mem_gib (peak)` where available.
**Salted** = state of the catalogue row.

### 3.1 Base models (22 ids)
| Router id (alias in Salted) | Family / size / quant | Slot ctx x parallel (ctx-size) | Tools | Reason | Vision | Mem GiB (measured) | Notes |
|---|---|---|---|---|---|---|---|
| qwen3.8-27b | Qwen3.8 27B dense-hybrid, UD-Q6_K, DFlash2 spec | 65,536 x 2 (131,072) | M yes, **coding_agent_compatible** | yes | yes | 27.4 (28,048 MiB) | Goose-verified; disabled in Salted |
| qwen3.8-27b-agent | same weights, single slot, ngram+dflash | 131,072 x 1 | ? (same weights as qwen3.8-27b; UNVERIFIED for this id) | yes | yes | 35.0 (peak 44.1); gen 163 tok/s, pp 612, quality 21/26 | Hermes agent preset; in Salted catalogue, no `tools` cap |
| qwen3.8-27b-fast | NVFP4 iMatrix 27B | 131,072 x 1 | ? | yes | yes | no data | not benchmarked |
| qwen3.8-27b-q6-baseline | Q6_K, f16 KV | 131,072 x 1 | ? | yes | yes | no data | A/B baseline |
| 3dcodeverse-27b | Qwen3.8-27B + 3DCodeVerse LoRA (**CC BY-NC-SA, non-commercial**) | 131,072 x 1 (thinking off in preset) | M yes (not coding-verified) | no (forced off) | no | 31.0 (31,766 MiB) | 3D/Blender niche |
| huihui-qwen3.8-27b-abliterated | Qwen3.8 27B abliterated Q6_K | 65,536 x 2 | M yes | yes | yes | 28.0 (28,720 MiB) | uncensored; disabled |
| qwen3.8-27b-uncensored-hauhaucs | Qwen3.8 27B uncensored Q6_K_P | 65,536 x 2 | M yes | yes | yes | 31.3 (32,074 MiB) | disabled |
| huihui-qwen3.5-27b-abliterated | Qwen3.5 27B abliterated Q6_K | 65,536 x 2 | M yes | yes | yes | 28.3 (29,009 MiB) | disabled |
| qwen3.6-35b-a3b | Qwen3.6 35B MoE (3B active), MXFP4_MOE | 65,536 x 2 (131,072) | M yes, **coding_agent_compatible** | json: false (UNVERIFIED) | yes | 24.7 (25,251 MiB); profile 29.6 (peak 84.4) | gen 547 tok/s aggregate (2 slots), quality 23/26; Goose default on Salted; disabled for users |
| gemma-4-26b-a4b | Gemma 4 26B MoE (4B active), Q8_0 | 65,536 x 2 (131,072) | M yes | yes | yes | 31.6 (32,366 MiB); profile 32.7 (peak 37.4) | 73 tok/s, quality **26/26**; disabled |
| qwen3-coder-next | Qwen3-Coder-Next MoE, MXFP4_MOE | 65,536 x 2 (131,072) | M yes, **coding_agent_compatible** | no | no | 48.9 (50,118 MiB); profile 48.0 (peak 55.6) | 55 tok/s, pp 1,809, quality 25/26; Salted "Coder" (enabled) |
| qwen3-coder-next-fast | same weights + DFlash Q8_0 | 32,768 x 1 | ? | no | no | no data | in Salted without tools cap |
| gpt-oss-120b | OpenAI gpt-oss 120B MXFP4, f16 KV, harmony format | 65,536 x 2 (131,072) | M yes, **coding_agent_compatible** | yes (reasoning_effort levels) | no | 63.0 (64,554 MiB) | Salted "Large"; reasoning toggled by `reasoning_effort` |
| qwen3.8-flash-next | Qwen3.8 Flash-Next ~big, UD-IQ4_XS, MTP | 65,536 x 1 | M yes | yes | no | **91.5 (93,695 MiB)** | "effectively exclusive": leaves ~22 GB; disabled |
| huihui-qwen3.8-flash-next-abliterated | same, abliterated | 65,536 x 1 | M yes | yes | no | 91.6 (93,783 MiB) | exclusive; disabled |
| qwen3-vl-32b-thinking | Qwen3-VL 32B Thinking Q4_K_M (+ 4B draft) | 65,536 x 1 | M yes (2026-11-22) | yes | yes | 38.0 (38,944 MiB); profile 41.9 (peak 50.2) | 15.8 tok/s only, quality 26/26 |
| dolphin3.0-r1-mistral-24b | Dolphin3.0 R1 Mistral 24B Q6_K | 16,384 x 2 (32,768) | **- never emitted a tool call** | yes (R1 style) | no | 29.3 (30,028 MiB) | chat only |
| hermes-4-70b | Hermes-4 70B Q4_K_M | 65,536 x 1 | M yes (not agent-tested) | yes (hybrid) | no | 61.6 (63,107 MiB) | 96.7 s to prefill 14K tokens: unusable for agents |
| qwen3-4b-instruct-2507 | Qwen3 4B Instruct Q4_K_M | 32,768 x 2 (65,536) | M yes (coding false) | no | no | 7.9 (8,105 MiB) | Salted "Balanced"; native engine default (`work.default_model`) |
| qwen3.5-0.8b | Qwen3.5 0.8B Q8_0 + MTP | 32,768 x 2 (65,536) | M emits calls but **fails multi-turn context** | no (thinks by default despite json) | no | 2.5 (2,528 MiB) | Salted "Quick"; `work.helper_only_models` default |
| qwen3-embedding-0.6b | Qwen3-Embedding 0.6B Q8_0 | 4,096 x 2 (8,192) | n/a | n/a | n/a | small | 1024-dim embeddings; used by `embed_svc` |

### 3.2 Context-profile variants (16 ids, generated 2026-11-25; none in Salted's catalogue, none in `models.json`/`models.verified.json`)
Id pattern `<base>--fast` (65,536 x 1), `--long` (131,072 x 1), `--max` (262,144 x 1), `-extended--long/--max` (YaRN 524,288 / 1,010,000
x 1). Measured (profiles.json): memory is only 2-12 GiB above the 64K variant because the hybrid/MoE architectures have small KV:

| id | slot ctx | mem GiB (peak) | gen tok/s | pp tok/s | load_s | quality |
|---|---|---|---|---|---|---|
| qwen3.8-27b-agent--fast / (base agent) / --max | 65,536 / 131,072 / 262,144 | 31.9 (41.1) / 35.0 (44.1) / 40.6 (50.0) | 161 / 163 / 163 | 858 / 612 / 859 | 6 / 4.5 / 6 | 21/26 |
| qwen3.6-35b-a3b--fast / --long / --max | 65,536 / 131,072 / 262,144 | 27.3 (34.3) / 28.7 (33.3) / 31.8 (40.8) | 194 / 190 / 193 | 3,378 / 2,337 / 3,370 | 4.5 / 6 / 6 | 23/26 |
| qwen3-coder-next--fast / --long / --max | 65,536 / 131,072 / 262,144 | 47.4 (54.8) / 49.0 (53.9) / 51.9 (61.0) | 54 / 54 / 55 | 2,249 / 1,644 / 2,266 | 43-48 | 25/26 |
| gemma-4-26b-a4b--fast / --long / --max | 65,536 / 131,072 / 262,144 | 35.8 (39.7) / 37.7 (41.0) / 41.4 (49.9) | 75 / 72 / 73 | 2,809 / 1,674 / 2,793 | 6-9 | 26/26 |
| qwen3-vl-32b-thinking--long / --max | 131,072 / 262,144 | 62.9 (64.4) / 59.1 (59.8) | 15.7 / 10.7 | 263 / 198 | 7.5 / 22.6 | untested |
| 3dcodeverse-27b--fast | 65,536 | 31.0 (40.1) | 52.5 | 561 | 22.5 | 20/26 |
| qwen3.6-35b-a3b-extended--long / --max, qwen3-coder-next-extended--long, qwen3.8-27b-agent-extended--long | 524,288 / 1,010,000 | no data (YaRN) | - | - | - | - |

Implication: for Work the single-slot `--long`/`--max` variants give 128K-256K windows at modest extra memory, which the current
catalogue cannot even see because the profile ids are absent from `models.json`/`models.verified.json` and Salted.

### 3.3 Yaob and remote
| Model | Backend | Caps in Salted | Tools | Structured | Notes |
|---|---|---|---|---|---|
| Yaob N119M-C4B (`yaob-n119m-c4b`) | yaob :8843 (`mpn14b`) | chat, vision | no | no | web_search capability in `meta.capabilities`; runtime currently down, started on demand |
| Yaob N10K-C4B (`yaob-n10k-c4b`) | yaob :8842 | chat | no | no | same |
| Trinodal AI (`endpoint:trinodal:trinodal`) | Sarness endpoint (backend disabled) | chat, tools (claimed) | UNVERIFIED | - | engine offline |
| any remote OpenAI-compatible endpoint | `openai_compat` | `["chat"]` only | not forwarded | not forwarded | none configured on Salted |

---------------------------------------------------------------------------------------------------------------

## 4. Remote providers: what exists, how keys are stored

- Supported shape today: **OpenAI-compatible `/v1/chat/completions` + `/v1/models`, Bearer key** via adapter `openai_compat`
  (usable for OpenAI, OpenRouter, vLLM, LM Studio, Together, Groq, llama-server, etc. in principle). `Backend.external=True` marks it
  external; `services.is_external` (`services.py:83`) and `privacy.external_egress` (deployment setting, default **False**) block use
  unless the owner enables egress; `model_access` returns "This model runs on an external service, which your organisation has
  turned off." Admin creation: `routers/admin_config.py:~240-310` (`external` flag audited, `body.external is False and b.external`
  needs confirmation at `:304`).
- Not supported: Anthropic Messages API (different streaming/tool format, `anthropic-version` header), Google Gemini native,
  Azure/Bedrock auth, OAuth, per-request key from the user, per-provider rate-limit/price metadata, cost accounting. OpenRouter would
  need `HTTP-Referer`/`X-Title` optional headers and its `/models` schema carries `context_length`, `supported_parameters`
  (includes `tools`, `reasoning`, `structured_outputs`) and `pricing`, none of which `openai_compat.discover` reads.
- Key storage (names only): `backends.api_key_enc` (Text), encrypted with the instance vault `st.vault.encrypt(key, "backend")`,
  decrypted per request in `backends_svc.adapter_for` (`:24-27`). Salted: all five backend rows have a key set. Never shown in
  API responses (`routers/admin_config.py:269` returns health/version/external/enabled only; I did not open the key column).
  Goose gets the router key via a file path setting `goose.router_key_file` (the file `~/spark-llm/work.key`, mode 0600), kept out of
  the container by `goose_proxy`. Migration helper `scripts/spark/migrate_to_llamacpp.py` reads `api.key` inside the script.
- The `Yaob` and `llamacpp` adapters do not need external egress (loopback).

---------------------------------------------------------------------------------------------------------------

## 5. Design: universal capability-based model discovery for Work

### 5.1 What to model (a `ModelCapabilities` record per model row, versioned)
Keep `models.capabilities` (string list) for back-compat access control, add a structured, evidence-bearing JSON
`models.caps_v2` (or a new table `model_capabilities`, one row per (model_id, capability)) with, for each capability, a
**value, source, confidence and evidence timestamp**: `source in {declared (backend/provider), configured (ini/json), measured
(probe), admin}`.

Suggested keys (all optional, absent = unknown, never guessed):
| Key | Type | Where the value comes from |
|---|---|---|
| `context.slot` / `context.trained` / `context.max_output` | int | `/props?model=` n_ctx (measured), ini ctx/parallel (configured), provider `/models` |
| `concurrency.slots` | int | ini `parallel` (router), `/slots` (UNVERIFIED shape), provider rate limits |
| `modalities.in` / `.out` | list | router `architecture.input_modalities`, provider list; probe: echo a generated image |
| `streaming` | bool | probe (SSE received) |
| `tools.native` | none / single / parallel | probe (section 5.3) |
| `tools.streaming_args` | bool | probe (chunked `arguments`) |
| `tools.reliability` | float 0-1 over N trials | probe + online telemetry from real runs |
| `structured.json_schema` | none / grammar / prompt-only | probe (`response_format`/`json_schema`) |
| `reasoning.channel` | none / reasoning_content / inline `<think>` / harmony | probe (look for `reasoning_content` delta; check `<think>` in content) |
| `reasoning.control` | none / enable_thinking / effort levels | template inspection (`/props` chat_template) + probe |
| `memory.loaded_mib` (+ peak) | int | measured on first load via MemAvailable delta (as `llmtest.py` does) or `profiles.json` |
| `perf.gen_tps`, `perf.pp_tps`, `perf.ttft_ms` | float | rolling median from real `timings` (already in `done.timings`) + benchmark files |
| `quality.tier` | enum | operator benchmark (profiles.json `quality/26`), never name-derived |
| `licence.restricted` | bool/str | admin; 3DCodeVerse is non-commercial |
| `external`, `privacy_class` | bool | backend row |

### 5.2 Layered sources (cheap to expensive)
1. **Declared** by the backend at Sync: router `/v1/models` (modalities, status, trained ctx), Ollama `/api/show` capabilities,
   OpenRouter `/models` `supported_parameters`, vLLM `max_model_len`.
2. **Configured** by the operator: read `models.ini` slot parameters **directly** (ctx-size, parallel, mmproj present => vision,
   `chat-template-kwargs`, spec-type) instead of the hand-edited `models.json`. This alone fixes the drift in section 2.2, as the
   llamacpp adapter already runs on the Spark and `spark_llm_dir` is configured. Also ingest `profiles.json` (mem_gib, peak, tested
   tok/s) keyed by router id; map `<base>--fast|long|max` ids to their base family for inherited tool/reasoning evidence
   with a lower confidence flag ("inherited from qwen3.8-27b, not measured on this id").
3. **Probed**: a small battery run against the live server, cached.
4. **Observed**: online counters from real Work runs (tool-call parse failures, empty answers, context errors, timeouts) that can
   demote a capability at runtime (see 5.5).

### 5.3 Probe battery (design; each probe is small, <= 1.5K tokens, non-sensitive synthetic prompts)
Run only when the model is **already loaded** (piggyback on a user's first use) or when an admin presses "Probe" (which accepts the
load cost and is subject to memory admission). Never auto-load for probing: that would repeat the "bench OOM" lesson (user memory
`spark-bench-oom-lesson`: always MemAvailable guard + `--max-mem-gib`) and violate Spark workload policy; a probe that must load a
model should be submitted as a Spark Control workload via `spark-run --name probe-<id> --mem-gib N`, not started from Semechka.
Probes:
1. `stream_basic`: say PONG, verify SSE, usage, timings, `finish_reason`.
2. `tool_single`: the `llmtest.py` get_file_size round trip (already known good for the cataloged models).
3. `tool_multi_arg`: nested object + enum + array + integer + boolean argument; compare to JSON-schema validation of the returned
   arguments. This catches 4B/0.8B models that emit syntactically valid but schema-invalid calls.
4. `tool_parallel`: prompt requiring two independent calls; record whether one assistant message has `len(tool_calls) >= 2`.
5. `tool_choice_required` and `tool_choice` named function (some templates ignore it).
6. `tool_stream_args`: confirm `arguments` arrive as deltas; confirm the adapter's reassembly (`llamacpp.py:414-419`) yields valid JSON.
7. `structured`: `response_format: {"type":"json_schema", ...}` (llama.cpp supports JSON-schema-to-grammar; UNVERIFIED on build
   b1-8d60873 via the router) and a prompt-only JSON variant; score by schema validation over 5 trials.
8. `reasoning`: ask a 2-step arithmetic; check where thinking appears (`reasoning_content` vs `<think>` in content vs none) and whether
   `enable_thinking:false`/`reasoning_effort` changes it (the 0.8B "thinks by default" case and the gpt-oss special-case in
   `llamacpp.py:372-379` are why this must be probed rather than named).
9. `context_retention`: the existing TANGERINE check; `needle` at 25/50/90 % of the **slot** window (profiles.json already has this).
10. `vision`: a tiny generated PNG with a known word; only if declared image modality.
11. `perf`: ttft, decode tok/s, prefill tok/s from `timings`.
12. `memory`: MemAvailable delta before/after load (adapter already reads `/proc/meminfo` because it runs on the Spark).

### 5.4 Cache and invalidation
- Table `model_capabilities(model_id, key, value_json, source, confidence, evidence_json, probed_at, expires_at, fingerprint)`.
- `fingerprint` = hash of {router build id (`/props.build_info`), the model's `models.ini` section text, chat-template hash from
  `/props?model=`, `models.json`/`profiles.json` entry, weights file mtime/size}. Any change invalidates measured entries (marks them
  `stale`, still usable with a warning until re-probed, so a router upgrade does not blank the Work model list).
- TTL for observed metrics (7 days rolling); measured capability TTL 30 days or until fingerprint change.
- Probe results are written back as `Model.capabilities` string flags too (`tools`, `tools_parallel`, `structured`, `reasoning`,
  `vision`, `long_context`) so the existing `gateway_svc`, `model_access`, `catalog_svc.clean_profile`/UI keep working. Add the new flags
  to `clean_profile` (`catalog_svc.py:222`) allow-list.
- Admin override stays supreme (`profile.capabilities` already replaces backend list in `catalog_svc.capabilities`); store
  admin-denied flags (e.g. "never use this model for tools") separately so a re-probe cannot re-enable them.

### 5.5 Selection API for Work (replace name lists with capability queries)
Add `model_registry.select(requirements, principal, org, ws) -> ranked [Model]` in `gateway_svc.py`, e.g.
`requirements = {tools: "native>=single | fallback_json", structured: any, min_slot_ctx: 32768, vision: bool, max_mem_gib: 60,
roles: ["orchestrator"], allow_external: bool}` and a per-model `fitness` computed from capabilities, measured latency,
tool reliability and current residency (loaded models score higher; see 7). Replace:
- `goose_svc.verified()`/`allowed_models` gate on `coding_agent_compatible` with `caps.tools.native and caps.reliability >= X and
  caps.context.slot >= Y` while keeping `coding_agent_compatible` as one input (a Goose-task evidence flag).
- `work_svc.helper_only` name substring list with `caps.tools.reliability < threshold or context_retention == false`.
- `routers/work.py:104` constant `"tools": True` with the real tier (`native | json | none`).

---------------------------------------------------------------------------------------------------------------

## 6. Non-tool-calling models: validated JSON / ReAct fallback

What exists (reuse, do not rewrite): `agent_svc.parse_action_ex` (`:751`), `_close_open_brackets` repair, `ext.repair_action`, the
self-correcting error text returned to the model, `<think>` stripping, per-step `meta.parse_error`/`repaired` bookkeeping
(`agent_svc.py:1043-1050`), and the system prompt protocol in `work_prompt.py`. It is already model-agnostic. Gaps for the new
orchestrator (all concrete):
1. **Unify the call layer.** `_call_model_once` only returns text. Introduce `ModelClient.complete(messages, tools=None, response_schema=None,
   tool_mode="auto|native|json|react", stream=True)` returning typed events: `text`, `reasoning`, `tool_calls`, `usage`, `error`. The
   llamacpp adapter already yields `tool_calls`; add the same to `openai_compat` and `ollama` and an `anthropic` adapter. The chat route
   can ignore tools; Work consumes them.
2. **Tiered tool protocol** chosen per model from capabilities, not name:
   - Tier A `native`: pass `tools`; adapter reassembles `tool_calls`; validate each call's arguments with `jsonschema` against the
     tool's schema **before** executing; on mismatch return a tool error message (not an exception) so the model retries.
   - Tier B `constrained`: if `structured.json_schema` is supported, send a response schema for the action envelope
     (`oneOf` over `{tool, args}` per tool + `{final}`): the server guarantees parseable JSON. UNVERIFIED on this router; probe it.
   - Tier C `prompted JSON` (today's protocol): parse + repair + bounded retries (cap 2 repair turns per step, count toward
     `work.max_steps`), few-shot in the system prompt for small models, one tool per turn.
   - Tier D `none`: model is a **helper only** (single-shot Q&A/summaries/classification, no tool loop), i.e. what
     `helper_only_models` expresses today.
3. **Normalise tool names/arguments across tiers** into one internal `ToolCall{id,name,args,raw,tier}`; persist `raw` text for audit.
4. **Telemetry-driven demotion**: per-model rolling parse-failure and schema-failure rate; when `native` failure rate > N % over the last
   M calls, auto-demote that model to Tier B/C for new runs and record the reason in the capability evidence (surfaced to the admin).
5. **Reasoning handling**: Work must pass `thinking` deliberately by role (orchestrator: on when `reasoning.control != none`; routine
   subagent: off; the repo's own comment documents the 0.8B burning its budget on thinking). Keep reasoning text out of the
   action parser (only parse `content`; reasoning is in a separate field) and out of persisted context unless the template needs it
   (Qwen3 templates drop prior `<think>` blocks; gpt-oss expects harmony round-tripping: UNVERIFIED how llama-server renders prior
   reasoning for gpt-oss multi-turn tool use).
6. **Context budgeting**: `chat_svc.fit` keeps system + newest and drops oldest turns without summarisation; tool-heavy runs need
   a real compaction step (orchestrator-owned; out of scope here but depends on correct `slot` window, section 8 item 1).

---------------------------------------------------------------------------------------------------------------

## 7. Role-based model assignment and avoiding model thrash

### 7.1 Facts that constrain it
- Router holds at most 3 models; it evicts LRU **non-streaming** models on a 4th request; cold load 4.5-100 s; models are billed by
  memory, not count.
- Memory budget now: ~54 GB available with no model loaded (other Spark services ~70 GB). Historic idle figure at test time was
  ~115 GB available (llmtest logs, 2026-11-10); the budget depends on what Spark Control jobs are running. Admission must read
  `MemAvailable` at decision time (the adapter does) but the **orchestrator must plan before the first call**.
- Parallelism: most base models run 2 slots; profile `--fast/--long/--max` variants run 1 slot; Semechka's scheduler allows 2 concurrent
  generations per backend regardless of model.
- Other consumers: Hermes agent on the same router, Semechka staging/Roasted, Spark Control jobs. Do not stop or evict others' work.

### 7.2 Proposed role map (from measured data; re-evaluate after probing)
| Role | Needs | Recommended model(s) on this Spark | Why / numbers |
|---|---|---|---|
| Orchestrator / planner | native tools, reliable JSON, long-ish ctx (>=64K), reasoning on | `qwen3.6-35b-a3b--long` (128K x1, 28.7 GiB, 190 tok/s, quality 23/26, vision, Goose-verified base) ; fallback `qwen3.8-27b-agent` (35 GiB, 21/26) | MoE A3B decodes ~3x faster than 27B dense; one slot but cheap so can be shared with subagents by sequencing; same weights as subagent => no extra memory |
| Subagent (general parallel workers) | native tools, 2 slots, small footprint | same `qwen3.6-35b-a3b` base (2 slots x 65,536, 29.6 GiB) ; light tasks: `qwen3-4b-instruct-2507` (32K x2, 7.9 GiB, tools ok, coding false) | reuse the resident orchestrator weights: a second model costs 8-48 GB and a 5-100 s load |
| Research / long-document reading | long ctx, cheap prefill | `qwen3.6-35b-a3b--max` (256K, 31.8 GiB, pp 3,370 tok/s) or `--long` | highest prefill throughput measured |
| Coding / terminal | coding_agent_compatible, strongest code model | `qwen3-coder-next` (48 GiB, 55 tok/s, quality 25/26, Goose-verified); `--long` for big repos | co-resident with orchestrator only if >= ~85 GB free; else run coding on the orchestrator model |
| Review / critic | independent second opinion, high quality | `gemma-4-26b-a4b` (32.7 GiB, 26/26, 73 tok/s, vision) (different family than the Qwen workers => independent errors) | tools ok (measured), not Goose-tested |
| Vision tasks | multimodal | `qwen3.6-35b-a3b` (vision, same weights) ; `gemma-4-26b-a4b` ; `qwen3-vl-32b-thinking` only when needed (16 tok/s) | avoid loading a dedicated VL model if the orchestrator already reads images |
| Helper / classifier / title | tiny, cheap | `qwen3-4b-instruct-2507` ; `qwen3.5-0.8b` only for one-shot trivial (fails multi-turn) | |
| Do not use in Work | memory hogs/slow | `qwen3.8-flash-next*` (93 GB, exclusive), `hermes-4-70b` (97 s prefill for 14K), `dolphin3.0-r1` (no tools), `3dcodeverse-27b` (non-commercial), `gpt-oss-120b` except as a deliberate "Large" escalation (64.6 GB) | |

A key principle: **a role is a requirements query (5.5), not a hard-coded model**; the table above is only the default policy.

### 7.3 Residency plan ("model set") instead of per-call model choice
- Define named **residency sets** an admin/profile can pick, each <= 3 models and <= a memory ceiling, e.g.
  `Work-Standard` = {qwen3.6-35b-a3b (orchestrator+subagents+vision), qwen3-4b-instruct-2507 (helper)} ~ 38 GiB;
  `Work-Code` = {qwen3-coder-next, qwen3-4b} ~ 56 GiB; `Work-Max` = adds gemma-4 reviewer when memory allows.
- The orchestrator asks a **ModelBroker** for a role and receives a model **already resident** whenever the requirements are met;
  it only escalates to a cold/other model when no resident model satisfies the query and admission would pass.
- **Broker rules** (to avoid thrash): (a) never switch the orchestrator model mid-run; (b) batch subagent calls per model (queue by
  `model_id`; run all pending jobs for resident models first - the scheduler already has `model_id` on tickets `scheduler.py:67`);
  (c) minimum dwell time before evicting (do not request a 4th model while any Work run depends on one of the 3); (d) refuse to
  schedule more concurrent models than `models_max - 1` for Work, leaving one slot for interactive chat; (e) `keep-warm` ping not
  needed (router LRU keeps loaded models until pressure); (f) predictable ordering: orchestrator model = most-recently-used; (g) when a
  needed model would require eviction of a model another user is streaming, wait rather than force (router already spares streaming
  models; `ensure_loaded` should treat "load issued but evicted again within 30 s" as thrash and back off exponentially).
- **Admission upgrade**: replace the point-in-time `MemAvailable >= need + 8 GiB` (llamacpp.py:307) by a *reservation ledger*:
  sum of measured `mem_gib` of models the router already holds + the new one + `mem_peak` delta + other-services baseline, with
  profile `mem_peak_gib` used when loading (load peaks are 5-10 GiB above steady state; the qwen3.6-35b 2-slot profile peaked at 84 GB,
  UNVERIFIED cause). The Spark Control service on :8830 is the workload authority: Work should ask it (UNVERIFIED API shape; I did not
  call it) before triggering a load that is not user-initiated, instead of racing `/models/load`.
- **Concurrency fix**: set per-model slot concurrency from `parallel` (ini) in the scheduler (`st.scheduler.slot(... backend_limit=...)`
  currently per backend) and per-run caps (orchestrator fan-out <= sum of slots of resident worker models, default 2-4). Today the
  Salted router backend has no `max_concurrency` so the cap is 2 total.
- **Router config levers to propose to the operator (not applied)**: for Work-heavy periods run worker models with `parallel 2-4`
  and `--long` single-slot variants only for the orchestrator; keep `cache-ram` at 8192 so repeated prefixes (the orchestrator's
  stable system prompt + tool schema) hit the prompt cache (`cache-ram` + slot prompt caching; UNVERIFIED hit rate).

---------------------------------------------------------------------------------------------------------------

## 8. Recommendations for the overhaul (ordered)

1. **Fix the data feeding the existing adapter first (hours, no new architecture).** Make `llamacpp.py` read slot parameters from
   `models.ini` (parse `ctx-size`, `parallel`, presence of `mmproj`, `chat-template-kwargs`) and ingest `profiles.json`;
   treat `models.json` and `models.verified.json` as overlays. Re-run Sync on Salted so the 16 profile ids and corrected `slot_ctx`
   (32,768/65,536 not 8,192/32,768) appear. Change `goose_svc.allowed_models` to use the real window instead of the constant 65,536.
2. **Introduce the capability registry** (`caps_v2` per 5.1/5.4) with source/confidence/evidence; keep the old string list in sync.
3. **Extend the adapter contract** so every adapter can return typed events incl. `tool_calls` and accept `tools`,
   `tool_choice`, `response_format`, `reasoning` controls; implement for `openai_compat` and `ollama`; add an **`anthropic`** adapter
   (Messages API) and an **OpenRouter-aware** subclass reading `supported_parameters`/`pricing`; a `models.provider_price` field
   for cost budgets in the orchestrator. Store keys the same way (`api_key_enc`, vault purpose `backend`) and require
   `privacy.external_egress` plus per-profile opt-in for external models.
4. **Probe service** (section 5.3) as an admin/owner-triggered action and as passive "first-use" probes; results visible in Admin >
   Models; **no automatic loads**; any load for probing goes through Spark Control (`spark-run`) and the memory ledger.
5. **Replace name-based gates** (`work.helper_only_models`, `goose.verified_file` coding flag, `work.default_model` substring,
   `catalog_svc.PROVIDERS` for anything but labels) with capability queries and an explicit Work **role map** stored per Work Profile
   (orchestrator/subagent/research/coding/review preferences as *requirements + ordered preference list*).
6. **Unify Goose and the native engine behind the same ModelClient/ModelBroker** so profiles pick models the same way and the
   "3 models" restriction disappears: native tool calling when proven, JSON fallback otherwise (the native engine already runs any
   model).
7. **Scheduler**: per-(backend, model) concurrency from slots, model-affinity batching, orchestrator fan-out budget, and thrash
   detection (eviction/reload counter with backoff); expose router state (loaded set + free memory + reservations) to the broker via
   the llamacpp `status()` (already returns loaded/loading lists and MemAvailable, `llamacpp.py:264-282`).
8. **Make the context learner durable**: `chat_svc.learned` is in-memory only (`st.ctx_learned`); persist learned `n_ctx` and ratio per
   (model, fingerprint) in the capability table so a restart does not re-trim blindly.
9. **Docs/tests**: `tests/fake_llamacpp.py` and `tests/test_llamacpp.py` exist; add a fake router that emits real-shaped tool-call and
   reasoning streams, malformed tool args, missing capabilities and drift between ini/json, for CI (do not run real CLIs/models in tests;
   see user memory).

---------------------------------------------------------------------------------------------------------------

## 9. Risks / traps

- **Stale or absent measurements are treated as truth**: `slot_ctx` (2-4x low), `loaded_memory_mib` (measured at older ctx),
  `coding_agent_compatible` (only 4 ids, only base ids). Profile ids (`--long`) inherit nothing today, so a user selecting them gets no
  `tools` badge and no admission check (adapter: "nothing is known... nothing can be claimed", `llamacpp.py:313`) and could trigger a
  load that OOM-kills other Spark services (see user memory: bench OOM lesson). Memory source `None` => admission skipped.
- **The measured tool test is a single trivial call.** Do not equate `tool_roundtrip == true` with agent reliability; qwen3-4b
  passes it but is not Goose-compatible; `qwen3.5-0.8b` passes it but fails context retention.
- **Do not name-match capabilities.** `llamacpp.py:375` already special-cases `model.startswith("gpt-oss")` for reasoning control; this
  will break for any renamed alias or a new reasoning family. `models.json.reasoning` is wrong for qwen3.5-0.8b ("thinks by default").
- **Thinking models + low token budgets** return empty answers (repo comments; `helper_max_tokens`). A capability-driven orchestrator
  must set `max_tokens` >= reasoning budget + answer or disable thinking per role.
- **Router LRU eviction is invisible to Semechka** and affects other users (Hermes, Semechka chat). Eviction mid-run silently adds a
  25-100 s reload on the next turn, and for a streaming model the router spares it, but only for the in-flight stream, not between
  agent turns. A multi-turn agent has gaps between turns where its model is evictable.
- **Router restart unloads everything** (README "Restart only when no reply is streaming"). Durable Work runs must treat
  `connection refused / model unloaded / load_failed` as resumable errors, not run failures.
- **Memory spikes**: profile peaks are 5-50 GiB above steady state; Spark has ~70 GB baseline from other services; a "Work-Max" set
  that is feasible when the box is idle will fail when a Spark Control job holds 20+ GB. Admission and the broker must be dynamic.
- **Yaob runtimes are not always up** (8842/8843 down now). A capability cache must distinguish "model unavailable now" from "model
  cannot do X"; a failed probe due to infrastructure must not downgrade capabilities.
- **`models.use_all` bypass**: admins (and `qwen3.6-35b-a3b`, the Goose default, which is `enabled=0` in Salted) can use disabled
  models; a capability-based broker must apply the same `gateway_svc.check` (org/workspace allow-lists + grants + external egress) and
  not select a model merely because it is the best match.
- **Licence**: `3dcodeverse-27b` adapter licence CC BY-NC-SA (non-commercial); keep out of default role maps and any commercial
  deployment. (The user's standing instruction not to raise CGHD licence concerns is about a different dataset; this one is stated in
  `models.json`/`models.ini`, so just mark it `licence.restricted`.)
- **External providers**: sending Work context (files, memory, knowledge) to remote APIs is a privacy change; `privacy.external_egress`
  is the only gate, there is no per-profile/per-project egress policy or redaction, no key rotation UI I could find. UNVERIFIED:
  admin UI for editing a backend key after creation.
- **Dead column `models.allow_tools`**: admin toggle without effect; either wire it (as the admin veto in 5.4) or remove it before it
  misleads.
- **Not verified here** (marked UNVERIFIED above): llama.cpp `response_format`/JSON-schema behaviour on build b1-8d60873;
  `/props?model=` fields for a loaded model (no model was loaded; I was told not to load); router `/slots?model=` shape; real
  eviction timing on this build; the 84 GB peak cause; Spark Control `:8830` API shape; Hermes concurrent load on the router; how
  gpt-oss reasoning is round-tripped across turns; whether the Salted UI exposes backend key editing.

---------------------------------------------------------------------------------------------------------------

## 10. Evidence index (files read)
Semechka (`/home/dembele/Documents/GitHub/semechka-work2`): `backend/semechka/{backends_svc,gateway_svc,catalog_svc,chat_svc,services,
settings_reg,perms,agent_svc,goose_svc,goose_proxy,work_svc,work_engine,work_delegate,work_prompt,scheduler,models}.py`,
`backend/semechka/adapters/{base,__init__,llamacpp,openai_compat,ollama,sarness,yaob_adapter,yaob}.py`,
`backend/semechka/routers/{chat,catalog,work,work_goose,admin_config}.py`, `docs/{LLAMACPP_BACKEND,ADAPTERS,YAOB,CONFIGURATION,WORK_MODE}.md`.
Spark (read-only): `~/spark-llm/{models.ini, models.json, models.verified.json, profiles.json, README.md, llmtest.py, ctx_probe.jsonl,
logs/test_all.log, benchmarks/*.json}`, router `GET /v1/models` and `/props` (key read inside the remote shell, never printed),
`systemctl --user` status/list, `free -m`, `nvidia-smi` per-process, `ss -ltn`, Salted `semechka.db` read-only SELECTs on `backends`,
`models` (alias/real_id/enabled/capabilities/meta numbers), `setting_values` (work/goose/models keys), table row counts. No
conversation content, no key material, no encrypted columns were read.
