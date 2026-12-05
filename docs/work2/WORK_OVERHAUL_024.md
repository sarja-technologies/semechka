# Semechka Work 0.24.0 Overhaul — Architecture & API/Component Reference

This reference documents the implemented architecture, database additions, REST/SSE contracts, and frontend components shipped in the **Semechka 0.24.0 Work Overhaul**.

---

## 1. Design & Security Invariants

1. **Design System Compliance (`DESIGN.md`, `scripts/design-lint.sh`)**:
   - Uses Semechka CSS custom properties from `web/src/lib/theme/tokens.json` (`--bg`, `--bg-2`, `--sidebar-bg`, `--header-bg`, `--composer-bg`, `--user-msg-bg`, `--card-bg`, `--fg`, `--fg-2`, `--fg-muted`, `--border`, `--border-strong`, `--hover`, `--selected`, `--accent`, `--link`, `--success`, `--warn`, `--danger`, `--info`).
   - Prohibits purple/violet/magenta hues, CSS gradients, `backdrop-filter`, decorative sparkles/orbs, and decorative UI emojis.
   - Multi-agent identity (`web/src/lib/work2/agentIcons.ts`, `AgentIcon.svelte`) uses a 6-color non-purple accent palette (Teal, Green, Amber, Ocean Blue, Terracotta, Olive Moss) and deterministic geometric shapes keyed by `icon_key` (`0..5`).
2. **Data Honesty & Isolation**:
   - Reasoning summaries (`reasoning_summary`) are extracted solely from genuine model `reasoning` output when present; never fabricated.
   - Capabilities and task suggestions (`/api/work/v2/capabilities`, `/api/work/v2/suggestions`) reflect genuinely configured backends, tools, skills, MCP servers, projects, and recent user threads.
   - All ciphertext remains Vault-encrypted at rest (`org:<org_id>:content` and `wp:<profile_id>:content`); universal search indexes only in memory behind `Ctx`, `Authz`, and `ProfileScope`.

---

## 2. Additive Database Tables (`backend/semechka/work/models.py`)

Added to `WORK2_TABLES` (included in `migrations.UNVERSIONED_TABLES`, zero `ALTER` on existing tables):

- **`wp_conversation_meta` (`WorkConversationMeta`)**: `conversation_id` (PK, FK `wp_conversations.id` CASCADE), `pinned`, `archived`, `pinned_at`, `tags_json`, `updated_at`. Enables unified pinning and archiving of Work conversations alongside Chat conversations.
- **`wp_artifact_meta` (`WorkArtifactMeta`)**: `artifact_id` (PK, FK `wp_artifacts.id` CASCADE), `run_id`, `agent_id`, `tool_call_id`, `step_n`, `message_id`, `version_n`, `updated_at`.
- **`wp_artifact_versions` (`WorkArtifactVersion`)**: `id` (`wpv_...`), `artifact_id` (FK `wp_artifacts.id` CASCADE), `profile_id`, `version_n`, `title`, `kind`, `mime`, `size`, `sha256`, `blob_path`, `workspace_path`, `note`, `created_by_user_id`, `created_by_agent_id`, `created_at`. Immutable snapshots backing inline editing and version restore.
- **`ARTIFACT_KINDS` (`work/profiles.py`)**: Includes `"report"`, `"document"`, `"chart"`, `"code"`, `"data"`, `"html"`, `"image"`, `"video"`, `"other"`.
- **Fallback Deliverable Persistence (`work/tools/core.py`)**: `_save_generated_deliverable()` saves directly through `profiles.save_artifact()` when the active execution backend lacks `"persistent"` workspace support (e.g., `SparkSandboxBackend`).

---

## 3. Reasoning Effort & Model Capabilities

Modules: `adapters/llamacpp.py`, `adapters/openai_compat.py`, `adapters/ollama.py`, `adapters/sarness.py`, `work/modelcaps.py`, `work/runs.py`, `work/settings.py`.

- **Canonical Reasoning Descriptor (`modelcaps.reasoning_descriptor`)**:
  - `reasoning_mode`: `"none" | "toggle" | "effort"`
  - `reasoning_levels`: genuine supported values (e.g. `["low", "medium", "high"]` or `["minimal", "low", "medium", "high", "xhigh", "max"]` for effort; `["off", "on"]` for toggle; `[]` for none)
  - `reasoning_default`: `"on" | "off" | "low" | ... | None`
  - `effort_labels`: `minimal -> Minimal`, `low -> Light`, `medium -> Medium`, `high -> High`, `xhigh -> Extra High`, `max -> Max`, `off -> Off`, `on -> On`
- **Adapter Behavior**:
  - `llamacpp.py`: Supports `EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")` (clamped to `GPT_OSS_EFFORTS = ("low", "medium", "high")` for `gpt-oss*`) and `chat_template_kwargs.enable_thinking` for template-toggle models.
  - `openai_compat.py`, `ollama.py`, `sarness.py`: Pass `reasoning_effort` or `thinking` / `think` / `chat_template_kwargs` only when the model/backend exposes genuine support.
- **Role-Aware Model Selection (`work/runs.py:choose_model`)**: Honors `model_prefs` for `orchestrator`, `subagent`, `research`, `coding`, and `review` plus `modelcaps.ROLE_DEFAULTS` instead of forcing the lead model onto every subagent.

---

## 4. Typed Execution Events & Ordered Streaming

Modules: `work/events.py`, `work/runner.py`, `work/runs.py`, `routers/work_v2.py`.

- **Ordered Persistence (`_RunEmitQueue` in `runner.py`)**: Serializes tool-emitted durable events via a per-run `asyncio.Queue` writer coroutine so durable rows commit in exact causal order before waking SSE streams.
- **Durable Event Types (`events.TYPES`)**:
  - Lifecycle & planning: `run_status`, `plan_updated`, `task_status`, `task_progress`
  - Agents (enriched with `name`, `role`, `title`, `model_id`, `model_label`, `icon_key`, `ui_status`, `started_at`, `finished_at`, `error`, `summary`): `agent_started`, `agent_status`, `agent_finished`
  - Turns & tools: `step` (text cap `120_000` chars + `reasoning_summary` when `res.reasoning` is non-empty), `reasoning_summary`, `tool_call`, `tool_result`, `activity`
  - Research & deliverables: `source_added` (enriched with `domain`, safe `favicon_url` for public HTTP/HTTPS hosts only, `kind`, `snippet`, `query`, `tool_call_id`, `agent_id`), `artifact_added`, `artifact_created`, `artifact_updated`
  - Control & messaging: `approval_request`, `approval_resolved`, `inbox_delivered`, `budget`, `browser_update`, `notice`, `message`, `message_start`, `workspace_changed`, `answer_section`, `error`, `cancelled`
- **Live Recovery & SSE (`EventHub.Live`, `events.sse`)**:
  - `LIVE_PARTS` tracks `"reasoning"`, `"text"`, `"args"`, `"stdout"`, and `"status"`.
  - `events.sse()` drains live snapshot/delta frames before newly read durable DB events on each wake-up and deduplicates by UTF-16 offset high-water marks.
- **Run Peek & Agent Cancel**:
  - `GET /api/work/v2/runs/{rid}` (`runs.run_view`) includes live `running_agents` while a run is active.
  - `POST /api/work/v2/runs/{rid}/cancel` and `POST /api/work/v2/agents/{aid}/cancel` accept `CancelIn(mode="normal" | "graceful" | "hard")`.

---

## 5. REST Endpoints Summary (0.24.0 Additions & Updates)

### Work v2 Engine & Capabilities (`routers/work_v2.py`)
- `GET /api/work/v2/status` — Work readiness, execution backend status, research capabilities, limits, and orchestrator state
- `GET /api/work/v2/models` — Work-ready models enriched with `reasoning_mode`, `reasoning_levels`, `reasoning_default`, `effort_labels`
- `GET /api/work/v2/models/auto` — Read-only effective model/reasoning resolution across conversation -> project -> profile -> automatic
- `GET /api/work/v2/capabilities?profile_id=` — Authenticated principal's enabled capabilities (`attachments`, `media_library`, `image_generation`, `web_search`, `academic_search`, `browser`, `sandbox_shell`, `persistent_workspace`, `knowledge`, `voice_input`, `mcp_servers`, `skills`)
- `GET /api/work/v2/suggestions?project_id=&profile_id=` — Up to 3 contextual task suggestions derived from project brief/sources/artifacts, recent Work/Chat threads, and enabled capabilities
- `GET /api/work/v2/runs/{rid}/events?since=&focus=&include_reasoning=` — Typed SSE stream

### Conversations, Artifacts & Versions (`routers/work_v2_profiles.py`)
- `GET /api/work/v2/conversations` / `PATCH /api/work/v2/conversations/{cid}` — Supports `title`, `pinned`, `archived`, `project_id`, `permission_mode`, `model_overrides`, `research_prefs`
- `GET /api/work/v2/conversations/{cid}/artifacts` · `GET /api/work/v2/runs/{rid}/artifacts` · `GET /api/work/v2/projects/{prj}/artifacts`
- `POST /api/work/v2/conversations/{cid}/artifacts` — Create output (JSON text or multipart upload) and initial `WorkArtifactVersion`
- `PATCH /api/work/v2/artifacts/{aid}` — Rename and/or save updated content, creating a new `WorkArtifactVersion` and best-effort syncing `workspace_path`
- `GET /api/work/v2/artifacts/{aid}/versions` — List immutable version history
- `POST /api/work/v2/artifacts/{aid}/versions/{vid}/restore` — Restore an earlier version as a new latest snapshot
- `GET /api/work/v2/artifacts/{aid}/preview` & `/content` — HTTP `Range` (`206 Partial Content`) support for video/audio seeking + sandbox CSP headers
- `DELETE /api/work/v2/artifacts/{aid}` — Deletes artifact metadata, version rows, and encrypted blob

### Universal Search & Shortcut Preferences (`routers/search.py`, `routers/me.py`, `search_svc.py`)
- `GET /api/search?q=&types=&limit=` — Encrypted-respecting search across `conversations`, `messages`, `projects`, `knowledge`, `artifacts`, `files`, `models`, `plugins`, `settings`
- `POST /api/search/refresh` — Explicitly invalidates the caller's in-memory search index
- `PATCH /api/me` — Persists `spotlight_shortcut` (default `"Ctrl+Space"`) in user preferences

---

## 6. Frontend Components (`web/src/lib/` & `web/src/routes/(app)/`)

- **Shared Shell**:
  - `routes/(app)/+layout.svelte` — Shared SPA layout hosting `UnifiedSidebar.svelte` and `Palette.svelte`
  - `components/chat/AppHeader.svelte` — Top-center `Chat | Work` pill switcher, conversation title/menu, Right Panel toggle, Spotlight search button
  - `components/UnifiedSidebar.svelte` — Collapsible 260px rail with `+ New chat` / `+ New work`, **Pinned**, **Projects**, and chronological **Recents**
- **Work Landing & Composer**:
  - `routes/(app)/work/+page.svelte`, `components/work2/WorkComposer.svelte`, `ComposerControls.svelte`
  - `components/work2/EffortPopover.svelte` — Model + discrete reasoning effort/toggle selector
  - `components/work2/AttachCapMenu.svelte` — Attachments, library picker, image generation, web search depth, skills & MCP plugins
- **Chronological Execution Stream**:
  - `work2/fold.ts`, `work2/activity.ts`, `work2/conv.svelte.ts`, `work2/store.svelte.ts`
  - `components/work2/WorkConversation.svelte`, `RunBlock.svelte`, `LiveTurn.svelte`, `ActivityGroupRow.svelte`, `SubagentBatchRow.svelte`, `AgentIcon.svelte`, `ArtifactInlineCard.svelte`, `ApprovalCard.svelte`
- **Contextual Right Panel & Spotlight**:
  - `components/work2/RightPanel.svelte` (`Outputs`, `Sources`, `Subagents`, plus `Files`, `Terminal`, `Browser`, `Inspector` tabs)
  - `components/work2/ArtifactViewer.svelte`, `CreateOutputModal.svelte`, `DiffView.svelte`
  - `components/Palette.svelte`, `lib/palette.svelte.ts` — Spotlight search modal (`Ctrl+Space` / `Ctrl+K`) with category filters, snippet highlights, and deep-linking
