# Architecture

```
 Browser (SvelteKit SPA, same origin)
    │  cookie session + CSRF header, SSE for streaming
    ▼
 ┌──────────────────────────── semechka process (FastAPI) ───────────────────────────┐
 │ routers: setup · auth · me · chat · media · catalog · theme · admin_* · misc · sso │
 │ deps: session → Principal (roles, teams, user override)    perms.py (one evaluator)│
 │ settings_reg (typed contract) → settings_svc (scopes, merge, impact, audit, rollback)
 │ services: model access, mode state, technical-visibility filter, quotas             │
 │ crypto.Vault (AES-GCM, HKDF purposes)   audit (hash chain)   telemetry (host/NVIDIA)│
 │ adapters/: sarness · ollama · openai_compat   ── request / stream / cancel ──┐      │
 └───────────────┬───────────────────────────────────────────────────────────────┼─────┘
                 │ SQLAlchemy                                                     ▼
          SQLite (WAL) / Postgres*                          inference servers you operate
          <data>/master.key (0600)                          (llama.cpp, vLLM, Ollama, Sarness Engine)
```
\* Postgres is supported by the schema but unverified (DECISIONS D1).

The four logical subsystems in the brief map as follows: web client (`web/`), control plane (`backend/semechka`), scheduler/node management
(**not built**: single-node direct dispatch only), inference adapter runtime (`backend/semechka/adapters`).

## Request path for a chat message
1. `current()` loads the session, checks expiry/idle, builds a `Principal`; unsafe methods need `X-CSRF-Token`; an Origin mismatch is refused in middleware.
2. `_need_mode()` → `services.mode_state()`: deployment/role/team/user setting `modes.chat.enabled` (a deployment-level off is a hard ceiling), permission `mode.chat`, and at least one model the person may use.
3. `model_access()`: model enabled and available, backend enabled, capability present, a grant for the person's role/team/user with **no** deny, external-egress policy.
4. `_effective_params()`: generation parameters only if `ops.gen.edit_params`; caps from `quota.max_tokens` and per-model limits.
5. `_admit()`: daily message quota and concurrent-generation limit.
6. The adapter streams deltas; Semechka measures TTFT and elapsed time itself and takes tokens/s and token counts from the backend when supplied (labelled `backend` or `measured by Semechka`).
7. The full stats record is stored on the assistant message; **every read** passes through `filter_tech()` so only fields the reader holds a `tech.*` permission for are returned. Fields permitted but not supplied are listed as unavailable, never estimated.
8. Closing the connection cancels the generator; the partial reply is stored with status `stopped` and the concurrency slot is released.

## Data
Tables: users, roles, user_roles, teams, team_members, user_overrides, sessions, invites, email_tokens, setting_values, setting_revisions, backends, models, model_grants,
conversations, messages, usage_events, audit_events, meta. Encrypted columns: `messages.content_enc`, `conversations.title_enc`, `backends.api_key_enc`, `users.totp_secret_enc`,
secret setting values. Audit rows are hash-chained and contain no message text.

## Interface layer (0.3.0)
- **One conversation engine.** Text, vision, picture and video turns are messages in the same tree. Each one is a
  `POST /conversations/{id}/generate` with an `operation`. Text streams over SSE. Picture and video turns create a
  media job (`media_svc`) linked to their assistant message, and the thread returns the job with the message.
  Regenerate and edit create sibling messages for every kind.
- **Model catalogue** (`catalog_svc`, `routers/catalog.py`): ordering, groups, pins and hidden flags live on the server.
  Access rules (`model_grants`) can be limited to modes (chat, code, vision, image, video), and every turn re-checks
  them. The chooser gets only usable models. Provider recognition picks a label and an icon, never a capability.
- **Themes** (`theme_svc`, `web/src/lib/theme`): one token contract in `theme/tokens.json`, copied identically to
  the web client (design-lint fails if they differ). Light, Dark and Graphite are presets. The Custom theme is
  stored as complete token sets, and publishing it refuses any contrast pair below its minimum. The client writes
  the tokens as CSS custom properties. Custom CSS is validated on the server and loaded on chat pages only.
- **Interface flags** (`ui.*` settings, scoped per deployment, role and team) decide what each person's interface
  shows. They are display only; permissions are checked independently on every request.
- **Governed content access** (`routers/admin_content.py`): permission `admin.content.read` (in no role by default and
  never granted by a wildcard), plus the policy `privacy.admin_content_access`, plus a reason. Each list and each
  open is an audit event the person sees at `GET /api/me/content-access`. Since 0.9 the same gate backs a unified explorer over
  every conversation and media item (`admin_media.py`, `routers/admin_media.py`; see `docs/ADMIN_VISIBILITY.md`).
- **MFA policy** (`auth.mfa_policy`: off, optional, admins, roles or everyone), with one-time recovery codes. A person
  who must use MFA and has not set it up can reach only their account page. An administrator's reset of someone's
  second factor needs a reason and is audited.

## Trinodal AI (0.5.8)
`routers/trinodal.py` is a streaming reverse proxy from `/trinodal/` to the service at the setting `trinodal.url`, with its
own permission classes (`trinodal.view|train|admin`), the standard CSRF and same-origin rules, a server-side service token and
audit events; `trinodal_svc.py` holds the pure decisions (permission class of a request, header allow-lists, token file).
The Sarness adapter marks models of endpoints listed in its `local_endpoints` option as not external and forwards the
`usage.trinodal` run record, which `services.filter_tech` filters by `tech.*` permission. See [TRINODAL.md](TRINODAL.md).

- **Schemra proxy** (`routers/schemra.py`, `schemra_proxy.py`): off by default. `/schemra/…` is an authenticated reverse
  proxy to a Schemra on loopback with HMAC-signed identity headers and a role mapped from `schemra.*` permissions. A
  separate program; only HTTP and one secret file connect them. See SCHEMRA_INTEGRATION.md.

## Work v2 Engine & Runner (`backend/semechka/work/`)
- **Orchestrator & agent loop** (`engine.py`, `runner.py`, `runs.py`): Journal-first execution with DB-leased runs (`boot_id`, `lease_epoch`) and fenced write transactions. A lead agent (`WkAgent`) decomposes work into a task DAG (`WkTask`), spawns specialized subagents (`subagent`, `research`, `coding`, `review`) up to `work2.*` concurrency and budget limits, and routes user interjections through `WkInbox` (`message`, `queue`, `interrupt`, `redirect`).
- **Model capability registry** (`modelcaps.py`, `llm.py`): Resolves model readiness and capabilities across four layers (catalogue `Model`, runtime `/v1/models` & `/props` & `/status`, `models.ini`, and measured probes in `wk_model_probes`). Emits canonical `reasoning_descriptor` (`reasoning_mode`, `reasoning_levels`, `reasoning_default`, `effort_labels`) across `llamacpp`, `openai_compat`, `ollama`, `yaob`, and `sarness` adapters, and honors role-level `model_prefs` in `choose_model()`.
- **Execution backends** (`execution.py`): `WorkhostClient` (Tier A) dispatches workspace file ops, container commands, Playwright browser sessions, and web research over pinned-CA HTTPS with HMAC-SHA256 signing to `semechka-workhost` (Aurora). `SparkSandboxBackend` (Tier B) provides a no-network one-shot fallback gated by `sandbox.reserve_mb` and `sandbox.max_concurrent`.
- **Policy & scope** (`policy.py`, `profiles.py`, `gate.py`): `ProfileScope` enforces `owner_user_id` isolation before decryption; permission modes (`ask`, `auto`, `full`) only narrow platform ceilings (`work2.max_mode`).

## Typed SSE & Durable Event Architecture (`work/events.py`, `work/runner.py`)
- **Ordered persistence**: Tool-emitted durable events flow through a per-run serialized `_RunEmitQueue` (`asyncio.Queue`) so causal ordering is preserved before `EventHub` wakes SSE subscribers.
- **Durable events (`wk_events`)**: Encrypted with `org:<org_id>:content` and assigned strictly increasing integer IDs used as SSE `id:` cursors. Key event types include `run_status`, `plan_updated`, `task_status`, `agent_started`, `agent_status`, `agent_finished`, `step`, `reasoning_summary`, `tool_call`, `tool_result`, `activity`, `source_added`, `artifact_added` / `artifact_created` / `artifact_updated`, `approval_request`, `approval_resolved`, `inbox_delivered`, `budget`, `browser_update`, `notice`, `message`, `answer_section`, `error`, and `cancelled`.
- **Ephemeral live stream (`EventHub.Live`)**: Live `text`, `reasoning`, `args`, `stdout`, and `status` deltas are coalesced to `<= 10 fps` per focused agent (`?focus=`) and never persisted as delta rows. On reconnect or mid-call refresh, `events.sse()` flushes live snapshot frames before superseding durable DB events, deduplicating by UTF-16 unit offsets and sending `event: resync` if backpressure drops exceed `RESYNC_DROPS`.

## Additive `wp_*` and `wk_*` Tables (`work/models.py`)
- Listed in `WORK2_TABLES` -> `migrations.UNVERSIONED_TABLES` (alongside `film_nodes` / `film_productions` and media/studio tables) so schema additions remain backward-compatible and clean downgrades to Schema 1 restore exact table counts without altering core legacy tables.
- **Profiles, knowledge, artifacts & conversations (`wp_*`)**: `wp_profiles`, `wp_projects`, `wp_sources`, `wp_chunks`, `wp_memories`, `wp_decisions`, `wp_findings`, `wp_artifacts`, `wp_conversations`, `wp_messages`, `wp_pack_log`, `0.24.0` additive tables (`wp_conversation_meta`, `wp_artifact_meta`, `wp_artifact_versions`), and `0.25.0` additive tables `wp_project_meta` (project pinning) and `chat_conversation_projects` (Chat conversation membership in Work projects).
- **Orchestrator runtime (`wk_*`)**: `wk_runs`, `wk_plan_versions`, `wk_tasks`, `wk_agents`, `wk_steps`, `wk_tool_calls`, `wk_inbox`, `wk_events`, `wk_sources`, `wk_run_cache`, `wk_exec_sessions`, and `wk_model_probes`.
- **Cryptographic isolation**: `wp_sources`, `wp_chunks`, `wp_memories`, and profile/project instructions seal under `wp:<profile_id>:content`; runs, steps, tool calls, conversations, messages, and events seal under `org:<org_id>:content`.

## In-Memory Encrypted Search (`search_svc.py`, `routers/search.py`)
- `GET /api/search` (and `POST /api/search/refresh`) searches across `conversations`, `messages`, `projects`, `knowledge`, `artifacts`, `files`, `models`, `plugins`, and `settings`.
- Ownership, active `OrgMember`, `Authz` ACLs, `ProfileScope`, and `admin.settings.view` checks run **before** decrypting any ciphertext.
- Decrypted text is indexed strictly in a per-`(user_id, org_key, admin_flag)` in-memory SQLite FTS5 (`unicode61`) database (`:memory:`) with bounded entry/byte caps (`64` entries / `64 MiB`), `60 s` TTL, DB fingerprint checks, and explicit invalidation; plaintext is never written to disk.

## Unified SPA Shell (`web/src/routes/(app)/+layout.svelte`)
- **Shared Chrome & Navigation**: `AppHeader.svelte` provides the persistent top-center `Chat | Work` mode pill switcher (`nav.ts`), conversation context menu, right-panel toggle, and Spotlight trigger; `UnifiedSidebar.svelte` renders a single collapsible left rail across `/chat` and `/work` with **Pinned**, **Projects**, and chronological **Recents** (with live running indicators).
- **Spotlight Palette (`Palette.svelte`, `palette.svelte.ts`)**: Triggered via user-configurable `Ctrl+Space` (`prefs.spotlight_shortcut` in `PATCH /api/me`) or `Ctrl/Cmd+K`, merging `/api/search` hits with client navigation and theme commands.
- **Chronological Work UI (`web/src/lib/components/work2/`, `web/src/lib/work2/`)**: Streams prose, genuine `reasoning_summary` disclosures, grouped activity rows (`activity.ts`, `ActivityGroupRow.svelte`), batched subagent rows (`SubagentBatchRow.svelte`, `AgentIcon.svelte`), `EffortPopover.svelte`, `AttachCapMenu.svelte`, and the contextual `RightPanel.svelte` + `ArtifactViewer.svelte` (with inline edit, rename, version history/restore, and `Range` media playback). See [docs/work2/WORK_OVERHAUL_024.md](work2/WORK_OVERHAUL_024.md).

## Extension points
- Replacement frontend: any static site served by `SEMECHKA_WEB_DIR` on the documented API. See API.md,
  CUSTOM_FRONTEND.md, `sdk/js/semechka.mjs` and `examples/minimal-frontend`.
- Adapters: see ADAPTERS.md.
- Settings: add a `Def` in `settings_reg.py`; it appears in the API, admin Settings page, export/import, search, CONFIGURATION.md (run `scripts/gen_docs.py`).
- Permissions: add to `perms.REGISTRY`; the matrix doc regenerates.
