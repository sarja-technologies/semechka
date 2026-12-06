# semechka.

**Release 0.25.0 (Personalisation, Navigation & Interface Refinement)** — A configurable, private AI platform for your own infrastructure. By Sarja Technologies. Apache-2.0.

Semechka is a self-hosted web platform (FastAPI backend + SvelteKit SPA) that sits in front of your inference servers (`llama.cpp`, `vLLM` / OpenAI-compatible, `Ollama`, `Yaob`, and `Sarness Engine`). It provides multi-user accounts, deny-wins role/team/user permissions, encrypted-at-rest storage, unified **Chat** and **Work** experiences, media generation, and a durable multi-agent execution engine.

---

## Core Capabilities (0.24.0)

### Unified Chat & Work Experience
- **Single SPA Shell (`web/src/routes/(app)/+layout.svelte`)**: Shared top bar (`AppHeader.svelte`) with a compact **`Chat | Work`** mode pill switcher (`nav.ts`) and contextual conversation menu (Pin/Unpin, Rename, Delete, Right Panel toggle, Spotlight Search trigger).
- **Shared Collapsible Sidebar (`UnifiedSidebar.svelte`)**: Unified left rail displaying `+ New chat` / `+ New work`, **Pinned** conversations and projects, **Projects** folder list, and chronological **Recents** combining Chat and Work threads with live status indicators for active runs and turns.
- **Work Landing & Composer (`WorkComposer.svelte`, `ComposerControls.svelte`, `AttachCapMenu.svelte`)**: Centered composition workspace with contextual task suggestions (`GET /api/work/v2/suggestions`) derived genuinely from the active project brief, sources, artifacts, recent conversations, and enabled capabilities (`GET /api/work/v2/capabilities`)—plus file/library attachments, image generation, web/academic search depth, and configured skills/MCP servers.

### Durable Multi-Agent Execution (`semechka/work/`)
- **Chronological Execution Stream**: `RunBlock.svelte`, `LiveTurn.svelte`, `ActivityGroupRow.svelte`, and `SubagentBatchRow.svelte` render lead and subagent activity inline in chronological order rather than behind nested boxes:
  - Live streamed Markdown prose (`live.text` -> durable `step` events)
  - Collapsible reasoning summaries (`reasoning_summary`) extracted strictly from genuine model `reasoning` output when present (never fabricated)
  - Combined consecutive activity rows (e.g., command runs, file inspections, web research with domain favicon chips) expandable to raw commands, stdout/stderr, file diffs, and tool arguments
  - Batched concurrent subagent lifecycle rows (`agent_started` / `agent_finished`) with deterministic geometric accents (`AgentIcon.svelte`) and right-panel inspection
  - Interactive approval cards (`ApprovalCard.svelte`) for `ask` / `auto` / `full` permission modes
- **Durable Orchestrator (`engine.py`, `runner.py`, `runs.py`)**: Journal-first execution with DB-leased runs (`boot_id`, `lease_epoch`), task dependency DAG (`WkTask`), parallel subagents (`spawn_agent`, `wait_for`, `get_result`, `message_agent`, `cancel_agent`), ordered per-run durable event queue (`_RunEmitQueue`), and typed SSE streaming (`events.sse`) with coalesced ephemeral `delta` frames (`<= 10 fps`) and monotonic `seq` / `id` recovery.

### Research & Source Citations
- **Research Toolset (`work/tools/research.py`)**: `web_search` (via SearXNG on the execution host), `fetch_url` (readability extraction), `read_pdf` (URL or workspace PDF page ranges), `academic_search` (arXiv, Crossref, OpenAlex), and Playwright browser automation (`browser_open`, `browser_goto`, `browser_click`, `browser_type`, `browser_press`, `browser_scroll`, `browser_screenshot`, `browser_extract`, `browser_close`).
- **Provenance & Synthesis**: Retrieved sources are recorded in `wk_sources` and emitted as enriched `source_added` events with domain and safe favicon hints; `record_finding`, `list_sources`, `cross_reference`, and `compile_report` support numbered `[n]` inline citations. Web text is treated strictly as untrusted data and never automatically promoted to memory or tool authority.

### Artifact Viewer, Inline Editor & Version History
- **Unified Viewer & Editor (`RightPanel.svelte`, `ArtifactViewer.svelte`)**: Floating contextual right panel showing **Outputs**, **Sources**, **Subagents**, and workspace tabs (**Files**, **Terminal**, **Browser**, **Inspector**).
- **Rich Previews**: Renders Markdown, Plain Text, syntax-highlighted Source Code, sandboxed HTML/SVG charts (`CSP_STATIC` / `?interactive=1` with `connect-src 'none'`), CSV/TSV tables, PDF, Office previews (DOCX/XLSX/PPTX), Images, and Video/Audio with HTTP `Range` (`206 Partial Content`) seeking.
- **Live Editing & Versioning**: Supports inline editing (`PATCH /api/work/v2/artifacts/{aid}`), inline rename, workspace file sync when `workspace_path` is set, and immutable version snapshots (`wp_artifact_versions`) with one-click restore (`POST /api/work/v2/artifacts/{aid}/versions/{vid}/restore`).

### Spotlight Universal Search (`Ctrl+Space`)
- **Shortcut & Palette (`Palette.svelte`, `palette.svelte.ts`)**: Opens via `Ctrl+Space` (customizable per user via `PATCH /api/me` `spotlight_shortcut`) or `Ctrl/Cmd+K`.
- **Encrypted-Respecting Search (`search_svc.py`, `routers/search.py`)**: `GET /api/search` searches across `conversations` (Chat & Work), `messages`, `projects`, `knowledge`, `artifacts`, `files` (chat attachments, media library, permitted enterprise workspace files), `models`, `plugins` (skills & MCP servers), and `settings` (with admin settings gated by `admin.settings.view`).
- **Privacy Guarantee**: Authorization, ownership, `OrgMember`, `Authz`, and `ProfileScope` checks execute **before** any ciphertext is decrypted. Decrypted text is indexed solely in a bounded in-memory SQLite FTS5 (`unicode61`) database (`:memory:`) with short TTL (`60s`), LRU eviction, and explicit invalidation (`POST /api/search/refresh`); plaintext never touches disk.

### Honest Model & Reasoning Capabilities (`modelcaps.py`)
- **Layered Capability Verification**: Resolves model capabilities from four layers—catalogue metadata (`Model`), live runtime residency (`/v1/models`, `/props`, `/status`), operator `models.ini`, and measured probe data (`models.verified.json`, `profiles.json`, `wk_model_probes`). Listing and choosing never silently load a model.
- **Canonical Reasoning Descriptor**: `GET /api/work/v2/models` returns `reasoning_mode` (`"none" | "toggle" | "effort"`), `reasoning_levels`, `reasoning_default`, and `effort_labels` (`Light`, `Medium`, `High`, `Extra High`, `Max`, `Off`, `On`).
- **Accurate Effort Controls (`EffortPopover.svelte`)**: Only passes `reasoning_effort` or `enable_thinking` / `thinking` when genuinely supported by the selected model and adapter (`llamacpp`, `openai_compat`, `ollama`, `sarness`). `choose_model()` honors role-specific `model_prefs` (`orchestrator`, `subagent`, `research`, `coding`, `review`) and `ROLE_DEFAULTS`.

---

## Architecture Overview

```
Browser (SvelteKit SPA, same-origin cookie + X-CSRF-Token, SSE)
   │
   ▼
Semechka Control Plane (FastAPI, backend/semechka/)
   ├─ Auth, RBAC & Tenancy: session -> Principal (deny-wins perms.py), Authz, ProfileScope
   ├─ Settings & Audit: settings_reg.py -> settings_svc (scoped merge, rollback) + hash-chained audit_events
   ├─ Encryption: crypto.Vault (AES-256-GCM + HKDF per-purpose keys, <data>/master.key 0600)
   ├─ Search: search_svc.py (in-memory FTS5 index per user/org/admin flag)
   ├─ Chat, Media & Enterprise: chat, media_svc, studio/editor/film, files_svc, knowledge_svc
   ├─ Work v2 Engine (work/): profiles, knowledge, memory, modelcaps, engine, runner, runs, events
   └─ Inference Adapters (adapters/): llamacpp, openai_compat, ollama, yaob, sarness
         │                                       │
         ▼                                       ▼ (optional HTTPS + HMAC-signed API)
Inference Servers                       Execution Host (Aurora semechka-workhost)
(llama.cpp / vLLM / Ollama / Sarness)   or Spark Sandbox (SparkSandboxBackend, Tier B)
```

---

## Storage, Encryption & Security Model

- **Envelope Encryption (`crypto.py`)**: A 32-byte master key (`<data_dir>/master.key`, mode `0600`) derives independent HKDF-SHA256 purpose keys (`AES-256-GCM`, 96-bit random nonces, purpose bound as AAD):
  - Org-owned Chat and Work runs/conversations/messages/events use `org:<org_id>:content` or `"content"`/`"title"` purposes.
  - Profile-owned Work knowledge chunks, sources, memories, and instructions use `wp:<profile_id>:content` so cross-profile ciphertext fails GCM tag verification even at the cryptographic layer.
  - **Honest boundary**: `master.key` resides on the control-plane host; this protects database dumps, backups, and detached disk snapshots, not a compromised running host.
- **Access Control & Governance**:
  - Deterministic **deny-wins** permission evaluation (`perms.py`).
  - `ProfileScope` enforces `owner_user_id` ownership (returning uniform `404` for other users' profiles/projects/conversations/runs).
  - Enterprise workspaces and files enforce `Authz` ACL checks before decryption or indexing.
  - Administrator access to user content (`admin.content.read`) requires explicit policy enablement and a logged reason, generating an audited event visible to the affected user at `GET /api/me/content-access`.
- **Additive Database Schema (`WORK2_TABLES` & `UNVERSIONED_TABLES`)**: All `wp_*`, `wk_*`, `wp_project_meta`, `chat_conversation_projects`, and `film_nodes` / `film_productions` additive tables are registered in `migrations.UNVERSIONED_TABLES` with zero breaking `ALTER`s on legacy tables.

### Personalisation, Navigation & Spotlight Command Centre (0.25.0)
- **Backend-Enforced Account Personalisation**: Users can customise themes (`Light`, `Dark`, `Graphite`, `Custom`, `System`), WCAG-verified accent/bubble/assistant/background/sidebar colours, curated presets & private image backgrounds (`POST /api/me/backgrounds`), density, font size, conversation width, reduced motion, default landing mode (`chat` or `work`), default Chat/Work/subagent models, reasoning, permission mode, research depth, disabled tools, notifications, and keyboard shortcuts—bounded strictly by admin policies (`theme.user_*`, `nav.user_home`, `models.user_defaults`, `work2.user_defaults`, `work2.max_mode`, `work2.max_research_depth`).
- **Universal Command Centre (`Ctrl + Space`)**: Fuzzy search and inline secondary views inside Spotlight let users adjust personalisations, models, modes, shortcuts, and plugins without page reloads, plus working category filters (`Chats`, `Work`, `Projects`, `Knowledge`, `Artifacts`, `Files`, `Models`, `Plugins`, `Settings`).
- **Unified Sidebar & Project Workspace (`/work/p/<pid>`)**: Quiet left rail (`Pinned`, `Projects` with `Show more`, collapsible `Recents` with plain rows, `Move to project` menus, and drag-and-drop), unified Chat + Work project conversations, in-project search, inline artifact preview, and transactional conversation moves preserving runs, messages, sources, and artifacts. See [Release 0.25.0 Reference](docs/work2/RELEASE_025.md).

---

## Execution Backends & Resource Limits

Work v2 separates orchestration (on the Semechka host) from untrusted tool execution (`work/execution.py`):
- **Tier A — Execution Host (`WorkhostClient` / `semechka-workhost`)**: Communicates over pinned-CA HTTPS (`work2.exec_ca_file`) with per-request HMAC-SHA256 signatures (`work2.exec_key_file`). Provides persistent project workspaces, isolated session containers, Playwright browser sessions, and web search/fetch isolation.
- **Tier B — Spark Sandbox (`SparkSandboxBackend`)**: Fallback no-network one-shot container runtime on the inference host (`sandbox.enabled`), restricted to `python3 -c` and a small allow-listed command set (`cat`, `ls`, `head`, `tail`, `wc`, `grep`, `rg`, `find`, `python3`, `python`). Admission checks free host memory against `sandbox.memory_mb + sandbox.reserve_mb` and enforces `sandbox.max_concurrent` so inference VRAM/unified memory is protected.
- **Work Budgets & Concurrency (`work2.*` settings)**: Bounded per-run and per-server via `work2.max_running_agents`, `work2.max_running_agents_per_user`, `work2.max_parallel_agents`, `work2.max_depth`, `work2.max_agents`, `work2.budget_tokens`, `work2.budget_wall_s`, `work2.budget_tool_calls`, `work2.exec_mem_mb`, `work2.exec_cpus`, and `work2.exec_timeout_s`.

---

## Configuration

Every setting is defined in `backend/semechka/settings_reg.py` and exposed in Admin → Settings as well as `PUT /api/admin/settings/{id}` with scope merging, validation, audit history, and rollback.

- Regenerate reference docs from code:
  ```bash
  .venv/bin/python scripts/gen_docs.py
  ```
- See [docs/CONFIGURATION.md](docs/CONFIGURATION.md) and [docs/PERMISSIONS.md](docs/PERMISSIONS.md) for the complete generated setting and permission matrices.

---

## Testing

### Backend (pytest)
```bash
cd backend
PYTHONPATH=$PWD ../.venv/bin/python -m pytest -q tests
```
Overhaul-specific test suites include:
- `tests/test_overhaul_models_effort.py`
- `tests/test_overhaul_events_order.py`
- `tests/test_overhaul_artifacts_profiles.py`
- `tests/test_overhaul_universal_search.py`

### Frontend (Node test runner, type check, contrast & design lint)
```bash
cd web
pnpm check
pnpm test
pnpm contrast
```
From repo root:
```bash
./scripts/design-lint.sh
```

---

## Packaging & Deployment

Build a self-contained release tarball (bundled SPA + wheel + `install.sh` + `SHA256SUMS`):
```bash
./scripts/package.sh
cd dist && sha256sum -c semechka-<version>.tar.gz.sha256
tar xzf semechka-<version>.tar.gz && cd semechka-<version>
./install.sh --check
./install.sh
```
For manual development runs:
```bash
python -m venv .venv && .venv/bin/pip install -e backend
cd web && pnpm install && pnpm build && cd ..
SEMECHKA_WEB_DIR=web/build .venv/bin/semechka serve
```
See [docs/INSTALL.md](docs/INSTALL.md) for upgrades, `--rollback`, `--restore-data`, multi-instance setups, and systemd user units.

---

## Documentation Index
- [Architecture](docs/ARCHITECTURE.md)
- [Release 0.25.0 Reference](docs/work2/RELEASE_025.md)
- [Iconography Guide](docs/ICONOGRAPHY.md)
- [Work 0.24.0 Overhaul Reference](docs/work2/WORK_OVERHAUL_024.md)
- [Work v2 Plan](docs/work2/PLAN.md)
- [Legacy Work Mode (v1 Reference)](docs/WORK_MODE.md)
- [Configuration Reference](docs/CONFIGURATION.md)
- [Permissions Matrix](docs/PERMISSIONS.md)
- [Security & Threat Model](docs/SECURITY.md) · [Threat Model](docs/THREAT_MODEL.md) · [Privacy](docs/PRIVACY.md)
- [Adapters](docs/ADAPTERS.md) · [Design Contract](DESIGN.md) · [API](docs/API.md)
- [Install & Operations](docs/INSTALL.md) · [Known Limitations](docs/KNOWN_LIMITATIONS.md)
- Full OpenAPI route list: start with `SEMECHKA_API_DOCS=1` and open `/api/docs` (disabled by default).
